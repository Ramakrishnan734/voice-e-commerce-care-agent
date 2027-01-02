"""Single-writer Redis session store owned by the LangGraph orchestrator."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import time
from typing import Optional
from uuid import uuid4

from redis.asyncio import Redis

from app.contracts.session_contracts import SessionState
from app.core.async_safety import drain_tasks_shielded, run_shielded_cleanup
from app.services.streaming.protocol import SessionSnapshotMeta, validate_optimistic_commit

logger = logging.getLogger(__name__)

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

_ATOMIC_INCR_EXPIRE_LUA = """
local count = redis.call("INCR", KEYS[1])
if count == 1 or redis.call("TTL", KEYS[1]) == -1 then
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
end
return count
"""

_SAVE_SESSION_CAS_LUA = """
local cur = redis.call("GET", KEYS[1])
if not cur then
    return -1
end
local ok, decoded = pcall(cjson.decode, cur)
if not ok or type(decoded) ~= "table" then
    return -2
end
if decoded["status"] ~= "active" then
    return -3
end
local cur_ver = tonumber(decoded["state_version"] or 0)
if cur_ver ~= tonumber(ARGV[1]) then
    return 0
end
redis.call("SET", KEYS[1], ARGV[2], "EX", tonumber(ARGV[3]))
return 1
"""


def _require_positive_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1.")


class SessionNotFoundError(Exception):
    """Raised when a requested session_id does not exist or has expired in Redis."""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"Session not found: {session_id}")
        self.session_id = session_id


class SessionStoreError(Exception):
    """Raised when Redis session persistence fails."""


class SessionVersionConflictError(SessionStoreError):
    """Raised when an atomic CAS or optimistic session commit fails validation."""

    def __init__(self, session_id: str, expected_version: int, reason: str) -> None:
        super().__init__(
            f"Session version conflict for {session_id} (expected={expected_version}, reason={reason})"
        )
        self.session_id = session_id
        self.expected_version = expected_version
        self.reason = reason


class SessionLockTimeoutError(Exception):
    """Raised when a per-session concurrency lock cannot be acquired in time."""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"Session busy (lock timeout): {session_id}")
        self.session_id = session_id


class RedisSessionStore:
    """Manages ephemeral per-call `SessionState` JSON records in Redis."""

    def __init__(
        self,
        redis_client: Redis,
        ttl_seconds: int = 1800,
        key_prefix: str = "session:",
    ) -> None:
        _require_positive_int("ttl_seconds", ttl_seconds)
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix

    def key_for(self, session_id: str) -> str:
        """Return the Redis key for a given session_id."""
        return f"{self._key_prefix}{session_id}"

    async def create_session(self, session_id: Optional[str] = None) -> SessionState:
        """Initialize a new active session in Redis with sliding TTL."""
        sid = session_id or str(uuid4())
        state = SessionState(session_id=sid)
        try:
            await self._redis.set(
                self.key_for(sid),
                state.model_dump_json(),
                ex=self._ttl_seconds,
            )
        except Exception as exc:
            raise SessionStoreError(f"Failed to create session {sid}: {exc}") from exc

        logger.info(
            "Session created",
            extra={
                "event": "session.created",
                "data": {"session_id": sid, "ttl_seconds": self._ttl_seconds},
            },
        )
        return state

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        """Fetch and deserialize `SessionState` from Redis, or return None if missing."""
        try:
            raw = await self._redis.get(self.key_for(session_id))
        except Exception as exc:
            raise SessionStoreError(f"Failed to read session {session_id}: {exc}") from exc

        if raw is None:
            return None
        return SessionState.model_validate_json(raw)

    async def save_session(self, state: SessionState) -> SessionState:
        """Persist updated `SessionState`, bump `state_version`, and refresh sliding TTL."""
        now = datetime.now(timezone.utc)
        next_version = state.state_version + 1
        candidate = state.model_copy(update={"updated_at": now, "state_version": next_version})
        try:
            await self._redis.set(
                self.key_for(state.session_id),
                candidate.model_dump_json(),
                ex=self._ttl_seconds,
            )
        except Exception as exc:
            raise SessionStoreError(
                f"Failed to save session {state.session_id}: {exc}"
            ) from exc
        state.updated_at = now
        state.state_version = next_version
        return state

    async def save_session_cas(
        self,
        state: SessionState,
        *,
        expected_version: int,
    ) -> SessionState:
        """Atomically persist `state` only if Redis holds `state_version == expected_version`."""
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be an integer >= 0")

        now = datetime.now(timezone.utc)
        next_version = expected_version + 1
        candidate = state.model_copy(update={"updated_at": now, "state_version": next_version})
        key = self.key_for(state.session_id)
        try:
            result = int(
                await self._redis.eval(
                    _SAVE_SESSION_CAS_LUA,
                    1,
                    key,
                    str(expected_version),
                    candidate.model_dump_json(),
                    str(self._ttl_seconds),
                )
            )
        except Exception as exc:
            raise SessionStoreError(
                f"Failed CAS save for session {state.session_id}: {exc}"
            ) from exc

        if result == 1:
            state.updated_at = now
            state.state_version = next_version
            return state
        if result == -1:
            raise SessionNotFoundError(state.session_id)
        if result == -3:
            raise SessionVersionConflictError(
                state.session_id, expected_version, reason="session_ended"
            )
        if result == 0:
            raise SessionVersionConflictError(
                state.session_id, expected_version, reason="version_mismatch"
            )
        raise SessionStoreError(f"Corrupted session JSON in Redis for {state.session_id}")

    async def commit_session_optimistic(
        self,
        session_id: str,
        *,
        base_snapshot: SessionSnapshotMeta,
        mutator: Callable[[SessionState], SessionState],
        lock_ttl_seconds: int = 10,
        lock_wait_timeout: float = 2.0,
    ) -> tuple[SessionState, str]:
        """Short-locked Phase 2 commit using optimistic validation and atomic Lua CAS."""
        async with self.session_lock(
            session_id,
            ttl_seconds=lock_ttl_seconds,
            wait_timeout=lock_wait_timeout,
        ):
            latest = await self.get_session(session_id)
            if latest is None:
                raise SessionNotFoundError(session_id)

            can_commit, reason, expected_cas_version = validate_optimistic_commit(
                base=base_snapshot,
                latest=latest.to_snapshot_meta(),
            )
            if not can_commit or expected_cas_version is None:
                raise SessionVersionConflictError(
                    session_id, base_snapshot.state_version, reason=reason
                )

            updated = mutator(latest)
            committed = await self.save_session_cas(
                updated, expected_version=expected_cas_version
            )
            return committed, reason

    async def delete_session(self, session_id: str) -> bool:
        """Immediately delete a session from Redis when a call ends."""
        try:
            deleted = await self._redis.delete(self.key_for(session_id))
        except Exception as exc:
            raise SessionStoreError(f"Failed to delete session {session_id}: {exc}") from exc

        if deleted > 0:
            logger.info(
                "Session ended",
                extra={"event": "session.ended", "data": {"session_id": session_id}},
            )
            return True
        return False

    async def exists(self, session_id: str) -> bool:
        """Return True if the session key currently exists in Redis."""
        return bool(await self._redis.exists(self.key_for(session_id)))

    async def get_ttl(self, session_id: str) -> int:
        """Return remaining TTL in seconds (-2 if missing, -1 if no expiry)."""
        return int(await self._redis.ttl(self.key_for(session_id)))

    def lock_key_for(self, session_id: str) -> str:
        """Return the Redis mutex key serializing concurrent requests on one session."""
        return f"lock:{self._key_prefix}{session_id}"

    async def acquire_session_lock(
        self,
        session_id: str,
        *,
        ttl_seconds: int = 15,
        wait_timeout: float = 3.0,
        poll_interval: float = 0.05,
    ) -> str:
        """Acquire a per-session Redis mutex (`SET NX EX`) and return its ownership token."""
        _require_positive_int("ttl_seconds", ttl_seconds)
        token = uuid4().hex
        key = self.lock_key_for(session_id)
        deadline = time.monotonic() + wait_timeout

        while True:
            set_task = asyncio.create_task(
                self._redis.set(key, token, nx=True, ex=ttl_seconds)
            )
            try:
                acquired = await asyncio.shield(set_task)
            except asyncio.CancelledError:
                need_release = True
                if not set_task.done():
                    set_task.cancel()
                    try:
                        await drain_tasks_shielded([set_task], timeout=0.5)
                    except asyncio.CancelledError:
                        pass
                if set_task.done() and not set_task.cancelled():
                    try:
                        exc = set_task.exception()
                    except Exception:
                        exc = None
                    if exc is None and not set_task.result():
                        need_release = False
                # Best-effort ownership-checked release if SET committed on Redis before/during cancel.
                if need_release:
                    try:
                        await run_shielded_cleanup(
                            self.release_session_lock(session_id, token),
                            timeout=1.5,
                            suppress_exceptions=True,
                        )
                    except asyncio.CancelledError:
                        pass
                raise
            except Exception as exc:
                raise SessionStoreError(f"Failed to acquire lock for {session_id}: {exc}") from exc

            if acquired:
                return token
            if time.monotonic() >= deadline:
                raise SessionLockTimeoutError(session_id)
            await asyncio.sleep(poll_interval)

    async def release_session_lock(self, session_id: str, token: str) -> None:
        """Release a per-session Redis mutex only if `token` still owns it."""
        key = self.lock_key_for(session_id)
        try:
            await self._redis.eval(_RELEASE_LOCK_LUA, 1, key, token)
        except Exception as exc:
            logger.warning(
                "Failed to release session lock cleanly",
                extra={"event": "session.lock_release_error", "data": {"error": str(exc)}},
            )

    @asynccontextmanager
    async def session_lock(
        self,
        session_id: str,
        *,
        ttl_seconds: int = 15,
        wait_timeout: float = 3.0,
    ) -> AsyncIterator[None]:
        """Serialize access to a single session to prevent concurrent OTP/state race conditions."""
        token = await self.acquire_session_lock(
            session_id,
            ttl_seconds=ttl_seconds,
            wait_timeout=wait_timeout,
        )
        try:
            yield
        finally:
            await run_shielded_cleanup(
                self.release_session_lock(session_id, token),
                timeout=2.0,
                suppress_exceptions=True,
            )

    @staticmethod
    def _otp_send_rl_key(mobile_hmac: str) -> str:
        return f"otp:rl:send:{mobile_hmac}"

    @staticmethod
    def _otp_fail_rl_key(mobile_hmac: str) -> str:
        return f"otp:rl:fail:{mobile_hmac}"

    async def check_and_increment_otp_send(
        self,
        mobile_hmac: str,
        *,
        max_sends: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
        """Atomically enforce cross-session OTP send throttling per HMAC-hashed mobile."""
        _require_positive_int("max_sends", max_sends)
        _require_positive_int("window_seconds", window_seconds)
        key = self._otp_send_rl_key(mobile_hmac)
        try:
            count = int(
                await self._redis.eval(_ATOMIC_INCR_EXPIRE_LUA, 1, key, str(window_seconds))
            )
            return count <= max_sends, count
        except Exception as exc:
            raise SessionStoreError(f"Failed OTP send rate-limit check: {exc}") from exc

    async def is_otp_failure_locked(self, mobile_hmac: str, *, max_failures: int) -> bool:
        """Return True if cross-session failed OTP verifications reached `max_failures`."""
        _require_positive_int("max_failures", max_failures)
        key = self._otp_fail_rl_key(mobile_hmac)
        try:
            raw = await self._redis.get(key)
            return raw is not None and int(raw) >= max_failures
        except Exception as exc:
            raise SessionStoreError(f"Failed OTP lockout check: {exc}") from exc

    async def record_otp_failure(
        self,
        mobile_hmac: str,
        *,
        max_failures: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
        """Increment cross-session failed OTP counter and return `(is_now_locked, count)`."""
        _require_positive_int("max_failures", max_failures)
        _require_positive_int("window_seconds", window_seconds)
        key = self._otp_fail_rl_key(mobile_hmac)
        try:
            count = int(
                await self._redis.eval(_ATOMIC_INCR_EXPIRE_LUA, 1, key, str(window_seconds))
            )
            return count >= max_failures, count
        except Exception as exc:
            raise SessionStoreError(f"Failed to record OTP failure: {exc}") from exc

    async def clear_otp_failures(self, mobile_hmac: str) -> None:
        """Clear cross-session failed OTP counter after a successful OTP verification."""
        key = self._otp_fail_rl_key(mobile_hmac)
        try:
            await self._redis.delete(key)
        except Exception as exc:
            raise SessionStoreError(f"Failed to clear OTP failure counter: {exc}") from exc
