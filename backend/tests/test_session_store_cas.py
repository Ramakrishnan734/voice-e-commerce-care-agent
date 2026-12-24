"""Real-Redis integration tests for SessionState versioning and atomic Lua CAS."""

import asyncio
import json
from uuid import uuid4

import pytest

from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import (
    RedisSessionStore,
    SessionNotFoundError,
    SessionVersionConflictError,
)


@pytest.mark.asyncio
async def test_state_version_increments_and_legacy_json_defaults_to_zero() -> None:
    settings = Settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"cas-ver-{uuid4().hex}"

    try:
        created = await store.create_session(session_id=sid)
        assert created.state_version == 0

        await store.save_session(created)
        assert created.state_version == 1

        loaded = await store.get_session(sid)
        assert loaded is not None and loaded.state_version == 1

        await store.save_session_cas(loaded, expected_version=1)
        assert loaded.state_version == 2

        # Legacy Redis payload missing `state_version` deserializes as 0 and upgrades via CAS
        legacy_payload = json.loads(loaded.model_dump_json())
        legacy_payload.pop("state_version", None)
        await redis_client.set(store.key_for(sid), json.dumps(legacy_payload), ex=60)

        legacy = await store.get_session(sid)
        assert legacy is not None and legacy.state_version == 0
        await store.save_session_cas(legacy, expected_version=0)
        assert legacy.state_version == 1
    finally:
        await store.delete_session(sid)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_save_session_cas_rejects_stale_deleted_and_ended_without_mutation() -> None:
    settings = Settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"cas-stale-{uuid4().hex}"

    try:
        s1 = await store.create_session(session_id=sid)
        s2 = await store.get_session(sid)
        assert s2 is not None

        # s1 commits first: version 0 -> 1
        s1.record_order_id("ORD-1001")
        await store.save_session_cas(s1, expected_version=0)
        assert s1.state_version == 1

        # s2 tries stale commit with expected_version=0 -> conflict, no overwrite, no in-memory bump
        s2.record_order_id("ORD-9999")
        with pytest.raises(SessionVersionConflictError) as exc:
            await store.save_session_cas(s2, expected_version=0)
        assert exc.value.reason == "version_mismatch"
        assert s2.state_version == 0

        persisted = await store.get_session(sid)
        assert persisted is not None
        assert persisted.state_version == 1
        assert persisted.context.last_order_id == "ORD-1001"

        # Ended session blocks CAS
        ended_payload = json.loads(persisted.model_dump_json())
        ended_payload["status"] = "ended"
        await redis_client.set(store.key_for(sid), json.dumps(ended_payload), ex=60)
        with pytest.raises(SessionVersionConflictError) as exc_end:
            await store.save_session_cas(persisted, expected_version=1)
        assert exc_end.value.reason == "session_ended"

        # Deleted session raises SessionNotFoundError
        await store.delete_session(sid)
        with pytest.raises(SessionNotFoundError):
            await store.save_session_cas(persisted, expected_version=1)
    finally:
        await store.delete_session(sid)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_concurrent_cas_writers_allow_exactly_one_winner() -> None:
    settings = Settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"cas-race-{uuid4().hex}"

    try:
        await store.create_session(session_id=sid)

        async def attempt(idx: int) -> bool:
            snap = await store.get_session(sid)
            assert snap is not None
            snap.record_order_id(f"ORD-{2000 + idx}")
            try:
                await store.save_session_cas(snap, expected_version=0)
                return True
            except SessionVersionConflictError:
                return False

        results = await asyncio.gather(*(attempt(i) for i in range(6)))
        assert results.count(True) == 1
        assert results.count(False) == 5

        final_state = await store.get_session(sid)
        assert final_state is not None and final_state.state_version == 1
    finally:
        await store.delete_session(sid)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_commit_session_optimistic_auth_conflict_stale_turn_and_benign_rebase() -> None:
    settings = Settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"cas-opt-{uuid4().hex}"

    try:
        initial = await store.create_session(session_id=sid)
        base_meta = initial.to_snapshot_meta()

        # 1. Clean commit succeeds ("ok")
        def add_order(s: SessionState) -> SessionState:
            s.record_order_id("ORD-1002")
            s.append_turn("track", "shipped")
            return s

        committed, reason = await store.commit_session_optimistic(
            sid, base_snapshot=base_meta, mutator=add_order
        )
        assert reason == "ok"
        assert committed.state_version == 1
        assert committed.turn_count == 1

        # 2. Benign history-patch-only bump (same auth & turn_count) -> rebases cleanly
        base_after_t1 = committed.to_snapshot_meta()
        patched = await store.get_session(sid)
        assert patched is not None
        patched.conversation_history[-1].content = "shipped [interrupted]"
        await store.save_session(patched)
        assert patched.state_version == 2
        assert patched.turn_count == 1

        rebased, reason_rebase = await store.commit_session_optimistic(
            sid,
            base_snapshot=base_after_t1,
            mutator=lambda s: (s.record_order_id("ORD-1003"), s)[1],
        )
        assert reason_rebase == "rebased_benign_update"
        assert rebased.state_version == 3
        assert rebased.conversation_history[-1].content == "shipped [interrupted]"
        assert rebased.context.last_order_id == "ORD-1003"

        # 3. Concurrent turn_count advance -> version_conflict_stale_turn
        base_before_t2 = rebased.to_snapshot_meta()
        other_turn = await store.get_session(sid)
        assert other_turn is not None
        other_turn.append_turn("new", "reply")
        await store.save_session(other_turn)

        with pytest.raises(SessionVersionConflictError) as exc_turn:
            await store.commit_session_optimistic(
                sid, base_snapshot=base_before_t2, mutator=lambda s: s
            )
        assert exc_turn.value.reason == "version_conflict_stale_turn"

        # 4. Concurrent OTP auth transition -> version_conflict_auth_transition (OTP wins)
        base_before_otp = other_turn.to_snapshot_meta()
        otp_state = await store.get_session(sid)
        assert otp_state is not None
        otp_state.auth.is_authenticated = True
        otp_state.auth.auth_stage = "verified"
        otp_state.auth.auth_method = "otp_verified"
        await store.save_session(otp_state)

        with pytest.raises(SessionVersionConflictError) as exc_auth:
            await store.commit_session_optimistic(
                sid, base_snapshot=base_before_otp, mutator=lambda s: s
            )
        assert exc_auth.value.reason == "version_conflict_auth_transition"

        # 5. Deleted session -> SessionNotFoundError
        await store.delete_session(sid)
        with pytest.raises(SessionNotFoundError):
            await store.commit_session_optimistic(
                sid, base_snapshot=base_before_otp, mutator=lambda s: s
            )
    finally:
        await store.delete_session(sid)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_session_lock_releases_under_anyio_cancel_scope() -> None:
    import anyio

    settings = Settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"cas-lock-cancel-{uuid4().hex}"

    try:
        with anyio.CancelScope() as scope:
            async with store.session_lock(sid, ttl_seconds=10, wait_timeout=1.0):
                scope.cancel()
                await anyio.sleep(0)

        # Lock MUST be released immediately (not stranded until 10s TTL)
        token = await store.acquire_session_lock(sid, ttl_seconds=5, wait_timeout=0.2)
        await store.release_session_lock(sid, token)
    finally:
        await close_redis_client(redis_client)
