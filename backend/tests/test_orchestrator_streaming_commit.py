"""Gate 2D real-Redis/Postgres tests for split-lock OrchestratorGraph.run_streaming_turn_commit()."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

import pytest

from app.agents import AuthAgent, OrderAgent
from app.contracts.agent_contracts import (
    AgentInput,
    AgentOutput,
    BaseSubAgent,
    ExtractedEntities,
)
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories import CustomerRepository, OrderRepository
from app.services.otp import MockOTPDeliveryService
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore, SessionLockTimeoutError
from app.services.streaming.lifecycle import TurnCancellationToken


class _StubClassifier(IntentClassifier):
    def __init__(
        self,
        classification: IntentClassification,
        *,
        started_event: Optional[asyncio.Event] = None,
        gate_event: Optional[asyncio.Event] = None,
    ) -> None:
        self._classification = classification
        self._started_event = started_event
        self._gate_event = gate_event
        self.seen_snapshots: list[SessionState] = []

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        self.seen_snapshots.append(session_state.model_copy(deep=True))
        if self._started_event is not None:
            self._started_event.set()
        if self._gate_event is not None:
            await self._gate_event.wait()
        return self._classification


class _SlowSideEffectOrderAgent(BaseSubAgent):
    agent_name = "order_agent"

    def __init__(self, *, entered: asyncio.Event, proceed: asyncio.Event) -> None:
        self.entered = entered
        self.proceed = proceed
        self.side_effects = 0

    async def execute(self, request: AgentInput) -> AgentOutput:
        self.entered.set()
        await self.proceed.wait()
        self.side_effects += 1
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="track",
            status="success",
            customer_response="Order ORD-1001 is shipped.",
            structured_data={"order_id": "ORD-1001", "status": "shipped"},
        )


def _settings(**overrides) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key="test_secret_key_for_m23_cas_tests_32chars",
        streaming_session_lock_ttl_seconds=15,
        streaming_session_lock_wait_seconds=0.3,
        otp_max_sends_per_window=100,
        **overrides,
    )


@pytest.mark.asyncio
async def test_phase1_unlocked_concurrent_otp_verify_wins_over_stale_turn() -> None:
    cfg = _settings()
    redis_client = create_redis_client(cfg.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    otp_delivery = MockOTPDeliveryService()
    engine, session_factory = create_engine_and_session_factory(cfg.database_url)
    sid = f"m23-otp-race-{uuid4().hex}"

    started = asyncio.Event()
    gate = asyncio.Event()
    try:
        await seed_database(cfg.database_url)
        customer_repo = CustomerRepository(session_factory)
        auth_agent = AuthAgent(
            repository=customer_repo,
            otp_delivery=otp_delivery,
            otp_secret_key=cfg.effective_otp_secret_key(),
        )
        # First create an otp_pending session via normal auth_agent
        await store.create_session(session_id=sid)
        req_clf = IntentClassification(
            intent="auth",
            sub_action="request_otp",
            confidence=0.95,
            entities=ExtractedEntities(mobile_number="9876543210"),
        )
        setup_orch = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(req_clf),
            settings=cfg,
            agents={"auth": auth_agent, "order": OrderAgent(OrderRepository(session_factory))},
            otp_delivery=otp_delivery,
        )
        await setup_orch.run_turn(sid, "My number is 9876543210")
        dev_otp = otp_delivery.get_dev_otp(sid)
        assert dev_otp is not None

        # Start slow Phase 1 streaming turn (unlocked)
        slow_orch = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1001"),
                ),
                started_event=started,
                gate_event=gate,
            ),
            settings=cfg,
            agents={"auth": auth_agent, "order": OrderAgent(OrderRepository(session_factory))},
            otp_delivery=otp_delivery,
        )
        tok = TurnCancellationToken(generation_id=1)
        ws_task = asyncio.create_task(
            slow_orch.run_streaming_turn_commit(sid, "Track ORD-1001", cancel_token=tok)
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)

        # Concurrent typed OTP verify acquires lock immediately (NO 409 lock timeout!)
        verify_res = await slow_orch.verify_otp_for_session(sid, dev_otp)
        assert verify_res.status == "success"

        # Let stale Phase 1 resume -> MUST abort with version_conflict_auth_transition
        gate.set()
        outcome = await asyncio.wait_for(ws_task, timeout=2.0)
        assert outcome.committed is False
        assert outcome.superseded_reason == "version_conflict_auth_transition"

        persisted = await store.get_session(sid)
        assert persisted is not None
        assert persisted.auth.is_authenticated is True
        assert persisted.auth.auth_stage == "verified"
    finally:
        await store.delete_session(sid)
        otp_delivery.clear_dev_otp(sid)
        await close_redis_client(redis_client)
        await engine.dispose()


@pytest.mark.asyncio
async def test_stale_turn_conflict_and_benign_history_rebase() -> None:
    cfg = _settings()
    redis_client = create_redis_client(cfg.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"m23-cas-{uuid4().hex}"
    entered = asyncio.Event()
    proceed = asyncio.Event()

    try:
        await store.create_session(session_id=sid)
        agent = _SlowSideEffectOrderAgent(entered=asyncio.Event(), proceed=asyncio.Event())
        agent.proceed.set()
        clf = _StubClassifier(
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            ),
            started_event=entered,
            gate_event=proceed,
        )
        orch = OrchestratorGraph(
            session_store=store,
            classifier=clf,
            settings=cfg,
            agents={"order": agent},
        )

        # Case A: Benign version bump (turn_count & auth unchanged) rebases cleanly
        t1 = asyncio.create_task(
            orch.run_streaming_turn_commit(sid, "Track ORD-1001", cancel_token=TurnCancellationToken(1))
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        cur = await store.get_session(sid)
        assert cur is not None
        await store.save_session(cur)  # version 0 -> 1, turn_count stays 0
        proceed.set()
        out_rebased = await asyncio.wait_for(t1, timeout=2.0)
        assert out_rebased.committed is True
        assert out_rebased.state_version == 2

        # Case B: Newer committed turn (turn_count increased) rejects stale turn
        entered.clear()
        proceed.clear()
        t2 = asyncio.create_task(
            orch.run_streaming_turn_commit(sid, "Track ORD-1001", cancel_token=TurnCancellationToken(2))
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        cur2 = await store.get_session(sid)
        assert cur2 is not None
        cur2.append_turn("newer", "reply")
        await store.save_session(cur2)
        proceed.set()
        out_stale = await asyncio.wait_for(t2, timeout=2.0)
        assert out_stale.committed is False
        assert out_stale.superseded_reason == "version_conflict_stale_turn"
    finally:
        await store.delete_session(sid)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_expired_auth_downgrade_order_and_benign_rebase() -> None:
    cfg = _settings()
    redis_client = create_redis_client(cfg.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"m23-exp-{uuid4().hex}"
    entered = asyncio.Event()
    proceed = asyncio.Event()

    try:
        s = await store.create_session(session_id=sid)
        s.auth.is_authenticated = True
        s.auth.auth_stage = "verified"
        s.auth.auth_method = "otp_verified"
        s.auth.customer_id = 1
        s.auth.auth_expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        await store.save_session(s)

        agent = _SlowSideEffectOrderAgent(entered=asyncio.Event(), proceed=asyncio.Event())
        agent.proceed.set()
        orch = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1001"),
                ),
                started_event=entered,
                gate_event=proceed,
            ),
            settings=cfg,
            agents={"order": agent},
        )
        clf_ref = orch._classifier
        task = asyncio.create_task(
            orch.run_streaming_turn_commit(sid, "Track ORD-1001", cancel_token=TurnCancellationToken(1))
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        # Classifier saw downgraded copy (is_authenticated=False)
        assert clf_ref.seen_snapshots[0].auth.is_authenticated is False  # type: ignore[attr-defined]

        # Benign bump on raw Redis state (still holds stale is_authenticated=True)
        raw = await store.get_session(sid)
        assert raw is not None and raw.auth.is_authenticated is True
        await store.save_session(raw)

        proceed.set()
        out = await asyncio.wait_for(task, timeout=2.0)
        assert out.committed is True
        assert out.is_authenticated is False

        persisted = await store.get_session(sid)
        assert persisted is not None
        assert persisted.auth.is_authenticated is False
        assert persisted.auth.auth_stage == "unauthenticated"
    finally:
        await store.delete_session(sid)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_phase2_shield_prevents_split_brain_and_phase1_cancel_has_no_writes() -> None:
    cfg = _settings()
    redis_client = create_redis_client(cfg.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    sid = f"m23-shield-{uuid4().hex}"

    try:
        await store.create_session(session_id=sid)

        # Phase 1 cancel writes nothing
        p1_started = asyncio.Event()
        p1_gate = asyncio.Event()
        p1_orch = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(
                IntentClassification(intent="order", sub_action="track", confidence=0.9),
                started_event=p1_started,
                gate_event=p1_gate,
            ),
            settings=cfg,
        )
        tok1 = TurnCancellationToken(1)
        t1 = asyncio.create_task(p1_orch.run_streaming_turn_commit(sid, "hi", cancel_token=tok1))
        await asyncio.wait_for(p1_started.wait(), timeout=2.0)
        tok1.cancel("user_stop")
        out1 = await asyncio.wait_for(t1, timeout=2.0)
        assert out1.committed is False and out1.superseded_reason == "cancelled"
        s_after_p1 = await store.get_session(sid)
        assert s_after_p1 is not None and s_after_p1.state_version == 0 and s_after_p1.turn_count == 0

        # Phase 2 shielded commit completes atomically even when cancelled mid-agent
        ag_entered = asyncio.Event()
        ag_proceed = asyncio.Event()
        slow_agent = _SlowSideEffectOrderAgent(entered=ag_entered, proceed=ag_proceed)
        p2_orch = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(
                IntentClassification(
                    intent="order",
                    sub_action="track",
                    confidence=0.95,
                    entities=ExtractedEntities(order_id="ORD-1001"),
                )
            ),
            settings=cfg,
            agents={"order": slow_agent},
        )
        tok2 = TurnCancellationToken(2)
        t2 = asyncio.create_task(
            p2_orch.run_streaming_turn_commit(sid, "Track ORD-1001", cancel_token=tok2)
        )
        await asyncio.wait_for(ag_entered.wait(), timeout=2.0)
        tok2.cancel("response_cancel")
        t2.cancel()  # Even external task cancel cannot abort shielded critical commit
        ag_proceed.set()
        out2 = await asyncio.wait_for(t2, timeout=2.0)
        assert out2.committed is True
        assert slow_agent.side_effects == 1
        persisted = await store.get_session(sid)
        assert persisted is not None and persisted.turn_count == 1
    finally:
        await store.delete_session(sid)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_spoken_otp_scrubbing_clear_dev_otp_goodbye_and_lock_timeout() -> None:
    cfg = _settings()
    redis_client = create_redis_client(cfg.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    otp_delivery = MockOTPDeliveryService()
    engine, session_factory = create_engine_and_session_factory(cfg.database_url)
    sid = f"m23-parity-{uuid4().hex}"

    try:
        await seed_database(cfg.database_url)
        auth_agent = AuthAgent(
            repository=CustomerRepository(session_factory),
            otp_delivery=otp_delivery,
            otp_secret_key=cfg.effective_otp_secret_key(),
        )
        # 1. Request OTP
        orch_req = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(
                IntentClassification(
                    intent="auth",
                    sub_action="request_otp",
                    confidence=0.95,
                    entities=ExtractedEntities(mobile_number="9876543210"),
                )
            ),
            settings=cfg,
            agents={"auth": auth_agent},
            otp_delivery=otp_delivery,
        )
        await store.create_session(session_id=sid)
        req_out = await orch_req.run_streaming_turn_commit(
            sid, "My number is 9876543210", cancel_token=TurnCancellationToken(1)
        )
        assert req_out.committed is True
        assert otp_delivery.get_dev_otp(sid) is not None

        # 2. Spoken OTP refused and scrubbed in Redis history
        orch_otp = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(
                IntentClassification(intent="order", sub_action="track", confidence=0.95)
            ),
            settings=cfg,
            agents={"auth": auth_agent},
            otp_delivery=otp_delivery,
        )
        otp_out = await orch_otp.run_streaming_turn_commit(
            sid, "My OTP is 123456", cancel_token=TurnCancellationToken(2)
        )
        assert otp_out.committed is True
        assert otp_out.route == "otp_pending_guard"
        s_otp = await store.get_session(sid)
        assert s_otp is not None
        hist_text = " ".join(m.content for m in s_otp.conversation_history)
        assert "123456" not in hist_text
        assert "[Spoken input ignored while verification code is pending]" in hist_text

        # 3. Lock timeout surfaces explicitly
        async with store.session_lock(sid, ttl_seconds=5, wait_timeout=1.0):
            with pytest.raises(SessionLockTimeoutError):
                await orch_otp.run_streaming_turn_commit(
                    sid, "Track ORD-1001", cancel_token=TurnCancellationToken(3)
                )

        # 4. Goodbye deletes Redis session AND clears dev OTP
        orch_bye = OrchestratorGraph(
            session_store=store,
            classifier=_StubClassifier(IntentClassification(intent="goodbye", confidence=0.99)),
            settings=cfg,
            agents={"auth": auth_agent},
            otp_delivery=otp_delivery,
        )
        bye_out = await orch_bye.run_streaming_turn_commit(
            sid, "bye thank you", cancel_token=TurnCancellationToken(4)
        )
        assert bye_out.committed is True
        assert bye_out.result is not None and bye_out.result.session_ended is True
        assert bye_out.state_version is None
        assert await store.get_session(sid) is None
        assert otp_delivery.get_dev_otp(sid) is None
    finally:
        await store.delete_session(sid)
        otp_delivery.clear_dev_otp(sid)
        await close_redis_client(redis_client)
        await engine.dispose()
