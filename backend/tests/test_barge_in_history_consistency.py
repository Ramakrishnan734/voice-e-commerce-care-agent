"""Deterministic tests for M25 conversation-history consistency, pre-CAS stamping, and CAS patch."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pytest

from app.contracts.agent_contracts import AgentOutput, ConversationTurn, ExtractedEntities
from app.contracts.session_contracts import OTPChallengeState, SessionAuthState, SessionState
from app.core.config import Settings
from app.orchestrator.graph import OrchestratorGraph
from app.orchestrator.intent_classifier import IntentClassification
from app.orchestrator.nodes import (
    INTERRUPTED_BEFORE_AUDIO_TEXT,
    INTERRUPTED_BEFORE_SPEECH_TEXT,
    SPOKEN_OTP_REJECTED_PROMPT,
    format_interrupted_assistant_text,
)
from app.services.session_store import (
    SessionLockTimeoutError,
    SessionNotFoundError,
    SessionVersionConflictError,
)
from app.services.streaming.lifecycle import ActiveStreamRegistry, TurnCancellationToken
from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
from app.services.streaming.llm.events import ProviderDelta
from app.services.streaming.protocol import validate_optimistic_commit
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.stt.events import STTTranscriptHandoff
from app.services.streaming.vad import BargeInConfig


class _InMemoryCASStore:
    def __init__(self, initial: Optional[SessionState] = None) -> None:
        self._data: dict[str, SessionState] = {}
        if initial is not None:
            self._data[initial.session_id] = initial.model_copy(deep=True)
        self._locks: dict[str, asyncio.Lock] = {}
        self.fail_lock_timeout: bool = False
        self.fail_cas_conflict: bool = False
        self.delete_before_save_cas: bool = False
        self.lock_acquired_count: int = 0
        self.cas_saves: int = 0

    def _lock(self, sid: str) -> asyncio.Lock:
        return self._locks.setdefault(sid, asyncio.Lock())

    @asynccontextmanager
    async def session_lock(
        self,
        session_id: str,
        *,
        ttl_seconds: int = 15,
        wait_timeout: float = 2.0,
    ):
        _ = ttl_seconds
        if self.fail_lock_timeout:
            raise SessionLockTimeoutError(f"lock busy for {session_id}")
        lk = self._lock(session_id)
        try:
            await asyncio.wait_for(lk.acquire(), timeout=wait_timeout)
        except asyncio.TimeoutError as exc:
            raise SessionLockTimeoutError(session_id) from exc
        self.lock_acquired_count += 1
        try:
            yield
        finally:
            lk.release()

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        rec = self._data.get(session_id)
        return rec.model_copy(deep=True) if rec is not None else None

    async def save_session(self, session: SessionState) -> None:
        session.state_version += 1
        self._data[session.session_id] = session.model_copy(deep=True)

    async def save_session_cas(self, session: SessionState, *, expected_version: int) -> None:
        if self.delete_before_save_cas:
            self._data.pop(session.session_id, None)
            self.delete_before_save_cas = False
        if self.fail_cas_conflict:
            self.fail_cas_conflict = False
            raise SessionVersionConflictError("version_conflict_stale_turn", expected_version, expected_version + 1)
        cur = self._data.get(session.session_id)
        if cur is None:
            raise SessionNotFoundError(session.session_id)
        if cur.status == "ended":
            raise SessionVersionConflictError("session_ended", expected_version, cur.state_version)
        if cur.state_version != expected_version:
            raise SessionVersionConflictError("version_conflict_stale_turn", expected_version, cur.state_version)
        session.state_version = expected_version + 1
        self._data[session.session_id] = session.model_copy(deep=True)
        self.cas_saves += 1

    async def delete_session(self, session_id: str) -> None:
        self._data.pop(session_id, None)


class _StubClassifier:
    def __init__(self, cls: IntentClassification) -> None:
        self._cls = cls

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        _ = (transcript, session_state)
        return self._cls


class _BarrierAgent:
    def __init__(
        self,
        output: AgentOutput,
        *,
        entered: Optional[asyncio.Event] = None,
        proceed: Optional[asyncio.Event] = None,
    ) -> None:
        self._output = output
        self._entered = entered
        self._proceed = proceed
        self.executed_count = 0

    async def execute(self, request: Any) -> AgentOutput:
        _ = request
        self.executed_count += 1
        if self._entered is not None:
            self._entered.set()
        if self._proceed is not None:
            await self._proceed.wait()
        return self._output


class _FakeWS:
    def __init__(self) -> None:
        self.sent_text: list[str] = []
        self.sent_bytes: list[bytes] = []

    async def receive(self) -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        _ = (code, reason)


class _BarrierLLMStreamer:
    def __init__(
        self,
        tokens: list[str],
        *,
        first_emitted: asyncio.Event,
        release_rest: asyncio.Event,
    ) -> None:
        self._tokens = tokens
        self._first_emitted = first_emitted
        self._release_rest = release_rest
        self.model_name = "mock-llama"

    @property
    def is_configured(self) -> bool:
        return True

    async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
        _ = request
        for idx, tok in enumerate(self._tokens):
            if cancel_token.is_cancelled:
                return
            yield ProviderDelta(text=tok, finish_reason=None)
            if idx == 0:
                self._first_emitted.set()
                await self._release_rest.wait()
        yield ProviderDelta(text="", finish_reason="stop")


def test_legacy_conversation_turn_deserialization() -> None:
    turn = ConversationTurn.model_validate({"role": "assistant", "content": "Order shipped."})
    assert turn.delivery_status == "completed"
    assert turn.response_id is None


def test_format_interrupted_assistant_text_d1_rules() -> None:
    # OTP pending guard preserves SPOKEN_OTP_REJECTED_PROMPT + suffix.
    assert (
        format_interrupted_assistant_text(
            is_tier1_policy=True,
            is_otp_pending_guard=True,
            base_text="anything",
        )
        == f"{SPOKEN_OTP_REJECTED_PROMPT} [interrupted]"
    )
    # Tier 1 preserves full deterministic mutation summary (never truncated).
    assert (
        format_interrupted_assistant_text(
            is_tier1_policy=True,
            base_text="Order ORD-1001 has been cancelled. Refund initiated.",
        )
        == "Order ORD-1001 has been cancelled. Refund initiated. [interrupted]"
    )
    # Tier 1 empty fallback.
    assert (
        format_interrupted_assistant_text(is_tier1_policy=True, base_text="")
        == INTERRUPTED_BEFORE_SPEECH_TEXT
    )
    # Tier 2 sanitizes emitted prefix and never leaks raw phone numbers.
    t2 = format_interrupted_assistant_text(
        is_tier1_policy=False,
        emitted_prefix="Your order for 9876543210 is",
    )
    assert t2.endswith(" [interrupted]")
    assert "9876543210" not in t2
    # Tier 2 before audio / before speech.
    assert (
        format_interrupted_assistant_text(is_tier1_policy=False, before_audio=True)
        == INTERRUPTED_BEFORE_AUDIO_TEXT
    )
    assert (
        format_interrupted_assistant_text(is_tier1_policy=False, before_audio=False)
        == INTERRUPTED_BEFORE_SPEECH_TEXT
    )
    # Idempotent suffixing.
    assert (
        format_interrupted_assistant_text(
            is_tier1_policy=True,
            base_text="Done [interrupted]",
        )
        == "Done [interrupted]"
    )


@pytest.mark.asyncio
async def test_phase1_cancel_writes_nothing_and_pre_cas_phase2_stamps_atomically() -> None:
    sid = "sess-hist-phase2"
    store = _InMemoryCASStore(
        SessionState(
            session_id=sid,
            auth=SessionAuthState(
                is_authenticated=True,
                auth_stage="verified",
                auth_method="otp_verified",
                customer_id=101,
                customer_name="Ada",
                auth_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            ),
        )
    )
    settings = Settings(app_env="test")

    # 1. Phase 1 abort writes zero turns.
    tok_p1 = TurnCancellationToken(generation_id=1)
    tok_p1.cancel("barge_in")
    graph_p1 = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(IntentClassification(intent="order", sub_action="cancel", confidence=0.95)),  # type: ignore[arg-type]
        settings=settings,
    )
    out_p1 = await graph_p1.run_streaming_turn_commit(
        sid, "Cancel ORD-1001", cancel_token=tok_p1, response_id="resp-001"
    )
    assert out_p1.committed is False
    snap_p1 = await store.get_session(sid)
    assert snap_p1 is not None and snap_p1.turn_count == 0 and snap_p1.conversation_history == []

    # 2. Shielded Phase 2 cancel during order.cancel preserves DB mutation & stamps cancelled_before_output atomically.
    entered = asyncio.Event()
    proceed = asyncio.Event()
    cancel_agent = _BarrierAgent(
        AgentOutput(
            agent_name="order_agent",
            action_performed="cancel",
            status="success",
            customer_response="Order ORD-1001 has been cancelled successfully.",
            structured_data={"order_id": "ORD-1001", "status": "cancelled"},
        ),
        entered=entered,
        proceed=proceed,
    )
    graph_p2 = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(
            IntentClassification(
                intent="order",
                sub_action="cancel",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            )
        ),  # type: ignore[arg-type]
        settings=settings,
        agents={"order": cancel_agent},  # type: ignore[dict-item]
    )
    tok_p2 = TurnCancellationToken(generation_id=2)
    commit_task = asyncio.create_task(
        graph_p2.run_streaming_turn_commit(
            sid, "Cancel ORD-1001", cancel_token=tok_p2, response_id="resp-002"
        )
    )
    await entered.wait()
    tok_p2.cancel("barge_in")
    proceed.set()
    out_p2 = await commit_task

    assert out_p2.committed is True
    assert out_p2.history_pre_stamped is True
    assert cancel_agent.executed_count == 1
    assert store.cas_saves == 1
    saved = await store.get_session(sid)
    assert saved is not None
    assert saved.turn_count == 1
    assert saved.conversation_history[-1].role == "assistant"
    assert saved.conversation_history[-1].response_id == "resp-002"
    assert saved.conversation_history[-1].delivery_status == "cancelled_before_output"
    assert (
        saved.conversation_history[-1].content
        == "Order ORD-1001 has been cancelled successfully. [interrupted]"
    )


@pytest.mark.asyncio
async def test_otp_pending_guard_pre_cas_preserves_keypad_prompt() -> None:
    sid = "sess-hist-otp-guard"
    now = datetime.now(timezone.utc)
    store = _InMemoryCASStore(
        SessionState(
            session_id=sid,
            auth=SessionAuthState(
                auth_stage="otp_pending",
                otp_challenge=OTPChallengeState(
                    otp_hash="hash",
                    otp_salt="salt",
                    expires_at=now + timedelta(minutes=3),
                    sent_at=now,
                ),
            ),
        )
    )
    entered_persist = asyncio.Event()
    proceed_persist = asyncio.Event()
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(IntentClassification(intent="order", sub_action="track", confidence=0.95)),  # type: ignore[arg-type]
        settings=Settings(app_env="test"),
    )
    orig_guard = graph._nodes.otp_pending_guard_node

    async def _wrapped_guard(state: Any) -> dict:
        res = await orig_guard(state)
        entered_persist.set()
        await proceed_persist.wait()
        return res

    graph._nodes.otp_pending_guard_node = _wrapped_guard  # type: ignore[method-assign]
    tok = TurnCancellationToken(generation_id=1)
    task = asyncio.create_task(
        graph.run_streaming_turn_commit(sid, "123456", cancel_token=tok, response_id="resp-otp")
    )
    await entered_persist.wait()
    tok.cancel("barge_in")
    proceed_persist.set()
    outcome = await task
    assert outcome.committed is True and outcome.history_pre_stamped is True
    saved = await store.get_session(sid)
    assert saved is not None
    assert saved.conversation_history[-1].content == f"{SPOKEN_OTP_REJECTED_PROMPT} [interrupted]"
    assert saved.conversation_history[-1].delivery_status == "cancelled_before_output"


@pytest.mark.asyncio
async def test_cas_history_patch_guards_idempotency_auth_preservation_and_benign_rebase() -> None:
    sid = "sess-hist-patch"
    expired_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    initial = SessionState(
        session_id=sid,
        auth=SessionAuthState(
            is_authenticated=True,
            auth_stage="verified",
            auth_method="otp_verified",
            customer_id=42,
            auth_expires_at=expired_time,  # expired — patch MUST NOT downgrade auth!
        ),
    )
    initial.append_turn("Where is ORD-1001?", "Full order summary.", response_id="resp-010")
    initial.append_turn("Legacy turn", "Legacy reply.", response_id=None)
    store = _InMemoryCASStore(initial)
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(IntentClassification(intent="order", sub_action="track", confidence=0.9)),  # type: ignore[arg-type]
        settings=Settings(app_env="test"),
    )

    # Capture Turn N+1 base snapshot before history patch runs.
    base_meta = initial.to_snapshot_meta()

    # 1. response_id=None MUST NEVER match the legacy turn!
    res_none = await graph.patch_interrupted_response_history(
        session_id=sid,
        response_id=None,
        delivery_status="interrupted",
        patched_content="SHOULD NOT WRITE",
    )
    assert res_none == "skipped_missing"

    # 2. Valid response_id patches in place under session_lock, preserves turn_count and auth.
    res_ok = await graph.patch_interrupted_response_history(
        session_id=sid,
        response_id="resp-010",
        delivery_status="interrupted",
        patched_content="Your order is [interrupted]",
    )
    assert res_ok == "patched"
    assert store.lock_acquired_count == 1
    after = await store.get_session(sid)
    assert after is not None
    assert after.turn_count == initial.turn_count
    assert after.auth.is_authenticated is True  # downgrade_expired_auth NOT called!
    assert after.auth.auth_stage == "verified"
    assert after.conversation_history[1].content == "Your order is [interrupted]"
    assert after.conversation_history[1].delivery_status == "interrupted"
    # Legacy turn untouched
    assert after.conversation_history[3].content == "Legacy reply."
    assert after.conversation_history[3].delivery_status == "completed"

    # 3. Concurrent Turn N+1 still sees benign rebase (turn_count & auth unchanged!).
    can_commit, rebase_reason, expected_ver = validate_optimistic_commit(
        base=base_meta,
        latest=after.to_snapshot_meta(),
    )
    assert can_commit is True
    assert rebase_reason == "rebased_benign_update"
    assert expected_ver == after.state_version

    # 4. First-terminal-patch precedence (idempotency).
    res_dup = await graph.patch_interrupted_response_history(
        session_id=sid,
        response_id="resp-010",
        delivery_status="cancelled_before_output",
        patched_content="SECOND WRITE",
    )
    assert res_dup == "skipped_already_patched"
    after_dup = await store.get_session(sid)
    assert after_dup is not None
    assert after_dup.conversation_history[1].content == "Your order is [interrupted]"

    # 5. Edge errors: lock timeout, CAS conflict, delete_session race (zero resurrection).
    initial2 = SessionState(session_id="sess-edge")
    initial2.append_turn("Hi", "Hello there.", response_id="resp-e1")
    store2 = _InMemoryCASStore(initial2)
    graph2 = OrchestratorGraph(
        session_store=store2,  # type: ignore[arg-type]
        classifier=_StubClassifier(IntentClassification(intent="order", sub_action="track", confidence=0.9)),  # type: ignore[arg-type]
        settings=Settings(app_env="test"),
    )
    store2.fail_lock_timeout = True
    assert (
        await graph2.patch_interrupted_response_history(
            session_id="sess-edge",
            response_id="resp-e1",
            delivery_status="interrupted",
            patched_content="x [interrupted]",
        )
        == "timeout"
    )
    store2.fail_lock_timeout = False
    store2.fail_cas_conflict = True
    assert (
        await graph2.patch_interrupted_response_history(
            session_id="sess-edge",
            response_id="resp-e1",
            delivery_status="interrupted",
            patched_content="x [interrupted]",
        )
        == "cas_conflict"
    )
    store2.delete_before_save_cas = True
    assert (
        await graph2.patch_interrupted_response_history(
            session_id="sess-edge",
            response_id="resp-e1",
            delivery_status="interrupted",
            patched_content="x [interrupted]",
        )
        == "skipped_ended"
    )
    assert await store2.get_session("sess-edge") is None  # zero resurrection!


@pytest.mark.asyncio
async def test_tier2_emitted_prefix_patch_window_c_and_history_patch_disabled() -> None:
    sid = "sess-hist-t2"
    store = _InMemoryCASStore(SessionState(session_id=sid))
    settings = Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=False)
    order_agent = _BarrierAgent(
        AgentOutput(
            agent_name="order_agent",
            action_performed="track",
            status="success",
            customer_response="Order ORD-1001 is shipped.",
            structured_data={"order_id": "ORD-1001", "status": "shipped"},
        )
    )
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            )
        ),  # type: ignore[arg-type]
        settings=settings,
        agents={"order": order_agent},  # type: ignore[dict-item]
    )
    first_emitted = asyncio.Event()
    release_rest = asyncio.Event()
    llm = _BarrierLLMStreamer(
        ["Order ORD-1001 ", "is currently in transit."],
        first_emitted=first_emitted,
        release_rest=release_rest,
    )
    coord = StreamingResponseCoordinator(
        orchestrator=graph,
        llm_provider=llm,  # type: ignore[arg-type]
        settings=settings,
    )
    reg = ActiveStreamRegistry()
    ws = _FakeWS()
    mgr = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True, history_patch_enabled=True),
    )
    stream = mgr.create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="turn-001", response_id="resp-100")
        handoff = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-001",
            generation_id=tok.generation_id,
            provider="mock",
            mode="streaming",
            text="Where is ORD-1001?",
            is_valid=True,
            language="en",
            duration_seconds=0.5,
            stt_ms=10.0,
        )
        task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream, handoff=handoff, response_id="resp-100", token=tok
            )
        )
        await first_emitted.wait()
        res = stream.interrupt_active_response_nowait(
            reason="barge_in", trigger_source="vad_barge_in", schedule_cleanup=True
        )
        assert res["history_patch_scheduled"] is True
        release_rest.set()
        await task
        # Wait deterministically for the spawned hpatch task.
        hpatch_tasks = [t for t in list(stream._tasks) if "ws-hpatch-" in t.get_name()]
        if hpatch_tasks:
            await asyncio.gather(*hpatch_tasks)
        saved = await store.get_session(sid)
        assert saved is not None
        assert saved.conversation_history[-1].delivery_status == "interrupted"
        assert saved.conversation_history[-1].content == "Order ORD-1001 [interrupted]"
        assert saved.turn_count == 1
    finally:
        await stream.cleanup()

    # BARGE_IN_HISTORY_PATCH_ENABLED=false skips scheduling.
    stream_off = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True, history_patch_enabled=False),
    ).create_session(session_id=sid, websocket=ws)
    try:
        tok2 = stream_off.begin_response_generation(turn_id="turn-002", response_id="resp-101")
        tok2.phase2_committed = True
        from app.services.streaming.lifecycle import ResponseHistoryContext

        tok2.history_context = ResponseHistoryContext(
            response_id="resp-101", is_tier1_policy=False, emitted_parts=["Hi "]
        )
        res_off = stream_off.interrupt_active_response_nowait(reason="barge_in")
        assert res_off["history_patch_scheduled"] is False
    finally:
        await stream_off.cleanup()


@pytest.mark.asyncio
async def test_window_c_post_cas_reconciliation_schedules_patch_when_not_pre_stamped() -> None:
    sid = "sess-window-c"
    store = _InMemoryCASStore(SessionState(session_id=sid))
    store._data[sid].append_turn("Where is ORD-1001?", "Order ORD-1001 is shipped.", response_id="resp-wc")

    from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome

    commit_entered = asyncio.Event()
    commit_release = asyncio.Event()
    patched_calls: list[tuple[str, str, str]] = []

    class _PostCASFakeOrchestrator:
        async def run_streaming_turn_commit(
            self,
            session_id: str,
            transcript: str,
            *,
            cancel_token: TurnCancellationToken,
            response_id: Optional[str] = None,
        ) -> StreamingTurnOutcome:
            _ = (session_id, transcript, cancel_token, response_id)
            commit_entered.set()
            await commit_release.wait()
            return StreamingTurnOutcome(
                committed=True,
                route="order",
                action_performed="track",
                history_pre_stamped=False,
                result=OrchestratorResult(
                    session_id=sid,
                    response_text="Order ORD-1001 is shipped.",
                    intent="order",
                    sub_action="track",
                    agent_name="order_agent",
                    status="success",
                ),
            )

        async def patch_interrupted_response_history(
            self,
            *,
            session_id: str,
            response_id: Optional[str],
            delivery_status: str,
            patched_content: str,
            lock_wait_timeout: float = 0.3,
        ) -> str:
            _ = (session_id, lock_wait_timeout)
            patched_calls.append((str(response_id), delivery_status, patched_content))
            return "patched"

    coord = StreamingResponseCoordinator(
        orchestrator=_PostCASFakeOrchestrator(),  # type: ignore[arg-type]
        settings=Settings(app_env="test"),
    )
    reg = ActiveStreamRegistry()
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True, history_patch_enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="turn-wc", response_id="resp-wc")
        task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=STTTranscriptHandoff(
                    session_id=sid,
                    turn_id="turn-wc",
                    generation_id=tok.generation_id,
                    provider="mock",
                    mode="streaming",
                    text="Where is ORD-1001?",
                    is_valid=True,
                    language="en",
                    duration_seconds=0.5,
                    stt_ms=5.0,
                ),
                response_id="resp-wc",
                token=tok,
            )
        )
        await commit_entered.wait()
        # Cancel during Phase 2 -> phase2_committed is still False so interrupt sets history_patch_scheduled=False.
        res = stream.interrupt_active_response_nowait(reason="barge_in", schedule_cleanup=True)
        assert res["history_patch_scheduled"] is False
        commit_release.set()
        await task
        hpatch_tasks = [t for t in list(stream._tasks) if "ws-hpatch-" in t.get_name()]
        assert len(hpatch_tasks) == 1
        await asyncio.gather(*hpatch_tasks)
        assert patched_calls == [("resp-wc", "cancelled_before_output", INTERRUPTED_BEFORE_SPEECH_TEXT)]
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_scenario_6_before_audio_tier1_and_tier2_history_status() -> None:
    from app.services.streaming.lifecycle import ResponseHistoryContext

    sid = "sess-scen6"
    store = _InMemoryCASStore(SessionState(session_id=sid))
    store._data[sid].append_turn("Tell me status", "Streaming placeholder", response_id="resp-t2-ba")
    store._data[sid].append_turn("Cancel ORD-1", "Order ORD-1 cancelled.", response_id="resp-t1-ba")

    patched_calls: list[tuple[str, str, str]] = []

    class _CaptureCoord:
        async def patch_interrupted_history(
            self,
            *,
            session_id: str,
            response_id: Optional[str],
            delivery_status: str,
            patched_content: str,
            lock_wait_timeout: float = 0.3,
        ) -> str:
            _ = (session_id, lock_wait_timeout)
            patched_calls.append((str(response_id), delivery_status, patched_content))
            return "patched"

    stream = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        response_coordinator=_CaptureCoord(),
        barge_in_config=BargeInConfig(enabled=True, history_patch_enabled=True),
    ).create_session(session_id=sid, websocket=_FakeWS())
    stream.start_background_tasks()
    try:
        # Tier 2: clauses sent to TTS, 0 audio chunks emitted, 0 visible emitted tokens.
        tok_t2 = stream.begin_response_generation(turn_id="t-1", response_id="resp-t2-ba")
        tok_t2.phase2_committed = True
        tok_t2.history_context = ResponseHistoryContext(
            response_id="resp-t2-ba",
            is_tier1_policy=False,
            deterministic_text="Order ORD-1 is shipped.",
            tts_clauses_sent=1,
            audio_chunks_sent=0,
            emitted_parts=[],
        )
        res_t2 = stream.interrupt_active_response_nowait(reason="barge_in")
        assert res_t2["history_patch_scheduled"] is True

        # Tier 1: clauses sent to TTS, 0 audio chunks emitted, llm_completed=True.
        tok_t1 = stream.begin_response_generation(turn_id="t-2", response_id="resp-t1-ba")
        tok_t1.phase2_committed = True
        tok_t1.history_context = ResponseHistoryContext(
            response_id="resp-t1-ba",
            is_tier1_policy=True,
            deterministic_text="Order ORD-1 cancelled.",
            llm_completed=True,
            tts_clauses_sent=1,
            audio_chunks_sent=0,
            emitted_parts=[],
        )
        res_t1 = stream.interrupt_active_response_nowait(reason="barge_in")
        assert res_t1["history_patch_scheduled"] is True

        hpatch_tasks = [t for t in list(stream._tasks) if "ws-hpatch-" in t.get_name()]
        assert len(hpatch_tasks) == 2
        await asyncio.gather(*hpatch_tasks)

        assert patched_calls == [
            ("resp-t2-ba", "cancelled_before_output", INTERRUPTED_BEFORE_AUDIO_TEXT),
            ("resp-t1-ba", "cancelled_before_output", "Order ORD-1 cancelled. [interrupted]"),
        ]
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_m25_g3_l5_real_orchestrator_graph_window_c_pause_and_cas_patch() -> None:
    """M25-G3-L5: Real OrchestratorGraph paused inside save_session_cas() after line 368 reconciles via ws-hpatch CAS."""
    sid = "sess-g3-l5-window-c"
    cas_entered = asyncio.Event()
    cas_release = asyncio.Event()

    class _PausingCASStore(_InMemoryCASStore):
        def __init__(self, initial: SessionState) -> None:
            super().__init__(initial)
            self._paused_once = False

        async def save_session_cas(self, session: SessionState, *, expected_version: int) -> None:
            if not self._paused_once:
                self._paused_once = True
                cas_entered.set()
                await cas_release.wait()
            await super().save_session_cas(session, expected_version=expected_version)

    store = _PausingCASStore(
        SessionState(
            session_id=sid,
            auth=SessionAuthState(
                is_authenticated=True,
                auth_stage="verified",
                auth_method="otp_verified",
                customer_id=101,
                customer_name="Ada",
                auth_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            ),
        )
    )
    track_agent = _BarrierAgent(
        AgentOutput(
            agent_name="order_agent",
            action_performed="track",
            status="success",
            customer_response="Order ORD-1001 is out for delivery.",
            structured_data={"order_id": "ORD-1001", "status": "out_for_delivery"},
        )
    )
    settings = Settings(app_env="test", streaming_llm_enabled=False, streaming_tts_enabled=False)
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            )
        ),  # type: ignore[arg-type]
        settings=settings,
        agents={"order": track_agent},  # type: ignore[dict-item]
    )
    coord = StreamingResponseCoordinator(orchestrator=graph, settings=settings)
    stream = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True, history_patch_enabled=True),
    ).create_session(session_id=sid, websocket=_FakeWS())
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="turn-001", response_id="resp-001")
        handoff_task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=STTTranscriptHandoff(
                    session_id=sid,
                    turn_id="turn-001",
                    generation_id=tok.generation_id,
                    provider="mock",
                    mode="streaming",
                    text="Where is order ORD-1001?",
                    language="en",
                    duration_seconds=0.5,
                    is_valid=True,
                    stt_ms=5.0,
                ),
                response_id="resp-001",
                token=tok,
            )
        )
        # Strictly after graph.py:368 evaluated cancel_token.is_cancelled as False.
        await asyncio.wait_for(cas_entered.wait(), timeout=2.0)
        res = stream.interrupt_active_response_nowait(reason="barge_in")
        assert res["history_patch_scheduled"] is False

        cas_release.set()
        await asyncio.wait_for(handoff_task, timeout=2.0)
        hpatch_tasks = [t for t in list(stream._tasks) if "ws-hpatch-" in t.get_name()]
        assert len(hpatch_tasks) == 1
        await asyncio.gather(*hpatch_tasks)

        final_state = await store.get_session(sid)
        assert final_state is not None
        assert final_state.turn_count == 1
        assert final_state.state_version == 2
        asst = [t for t in final_state.conversation_history if t.role == "assistant"]
        assert len(asst) == 1
        assert asst[0].response_id == "resp-001"
        assert asst[0].delivery_status == "cancelled_before_output"
        assert asst[0].content == INTERRUPTED_BEFORE_SPEECH_TEXT
    finally:
        cas_release.set()
        await stream.cleanup("disconnect")
