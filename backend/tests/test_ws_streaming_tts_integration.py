"""Offline integration tests for M24 streaming TTS, Case A/B fallback, L6/L7, and lifecycle."""

import asyncio
import json
import time
from typing import Any, Optional

import pytest

from app.core.config import Settings
from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome
from app.services.session_store import SessionState
from app.services.streaming.lifecycle import ActiveStreamRegistry, StreamLifecycleState
from app.services.streaming.llm import StreamingResponseCoordinator
from app.services.streaming.llm.events import ProviderDelta, StreamingLLMError
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_24K,
    FLAG_EOS,
    FLAG_FIRST_AUDIO_CHUNK,
    PROTOCOL_VERSION,
    WS_CLOSE_NORMAL,
    unpack_binary_frame,
)
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.stt.events import STTTranscriptHandoff
from app.services.streaming.tts import (
    MockStreamingTTSProvider,
    TTSAlignmentEvent,
    TTSErrorEvent,
    TTSProviderRouter,
    create_tts_provider_router,
)


def _ctrl(session_id: str, event_type: str, payload: dict[str, Any], seq: int = 1) -> str:
    return json.dumps(
        {
            "v": PROTOCOL_VERSION,
            "type": event_type,
            "session_id": session_id,
            "turn_id": None,
            "response_id": None,
            "generation_id": 0,
            "seq": seq,
            "ts_ms": 100,
            "payload": payload,
        }
    )


def _settings(**overrides: Any) -> Settings:
    data: dict[str, Any] = {
        "app_env": "test",
        "streaming_llm_enabled": True,
        "streaming_tts_enabled": True,
        "tts_provider": "mock",
        "tts_output_codec": "pcm_s16le_24k",
        "tts_first_clause_min_chars": 16,
        "tts_subsequent_clause_min_chars": 24,
        "tts_min_sentence_chars": 10,
        "tts_buffer_max_delay_ms": 100,
        "tts_backpressure_timeout_seconds": 0.5,
        "tts_goodbye_drain_timeout_seconds": 0.35,
        "tts_downlink_chunk_ms": 20,
    }
    data.update(overrides)
    return Settings(**data)


class _FakeSessionStore:
    def __init__(self, state: SessionState) -> None:
        self._state = state

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        return self._state if self._state.session_id == session_id else None


class _FakeWS:
    def __init__(self) -> None:
        self.sent_text: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []
        self.closed_codes: list[int] = []

    async def receive(self) -> dict[str, Any]:
        await asyncio.sleep(3600)
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        _ = reason
        self.closed_codes.append(code)


class _FakeOrchestrator:
    def __init__(self, outcome: StreamingTurnOutcome, *, delay_seconds: float = 0.0) -> None:
        self._outcome = outcome
        self._delay_seconds = delay_seconds

    async def run_streaming_turn_commit(
        self, session_id: str, text: str, *, cancel_token: Any = None
    ) -> StreamingTurnOutcome:
        _ = (session_id, text, cancel_token)
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        return self._outcome


class _SequenceLLMStreamer:
    def __init__(
        self,
        deltas: list[tuple[str, float]],
        *,
        raise_after: Optional[tuple[int, Exception]] = None,
    ) -> None:
        self._deltas = deltas
        self._raise_after = raise_after
        self.closed = False

    @property
    def is_configured(self) -> bool:
        return True

    @property
    def model_name(self) -> str:
        return "mock-seq-llm"

    async def stream_response(self, request: Any, *, cancel_token: Any):
        _ = (request, cancel_token)
        for idx, (text, delay) in enumerate(self._deltas):
            if delay > 0:
                await asyncio.sleep(delay)
            if self._raise_after is not None and idx == self._raise_after[0]:
                raise self._raise_after[1]
            yield ProviderDelta(text=text, finish_reason=None)
        yield ProviderDelta(text="", finish_reason="stop")

    async def close(self) -> None:
        self.closed = True


def _order_track_outcome(
    *,
    response_text: str = "Order ORD-1001 is shipped and arrives tomorrow.",
    route: str = "order_agent",
    intent: str = "order",
    sub_action: str = "track",
    status: str = "success",
    session_ended: bool = False,
) -> StreamingTurnOutcome:
    return StreamingTurnOutcome(
        committed=True,
        result=OrchestratorResult(
            session_id="sess-tts-1",
            intent=intent,
            sub_action=sub_action,
            agent_name="order_agent",
            status=status,
            response_text=response_text,
            session_ended=session_ended,
            structured_data={"order_id": "ORD-1001", "status": "shipped"},
        ),
        route=route,
        action_performed=sub_action,
        is_authenticated=False,
        state_version=2,
    )


def _handoff(text: str = "where is my order", *, is_valid: bool = True, turn_id: str = "turn-001") -> STTTranscriptHandoff:
    return STTTranscriptHandoff(
        session_id="sess-tts-1",
        turn_id=turn_id,
        generation_id=1,
        provider="mock",
        mode="streaming",
        text=text,
        is_valid=is_valid,
        language="en",
        duration_seconds=1.2,
        stt_ms=100.0,
    )


def _make_stack(
    *,
    cfg: Settings,
    outcome: StreamingTurnOutcome,
    llm_provider: Any = None,
    tts_provider: Optional[MockStreamingTTSProvider] = None,
    include_coordinator: bool = True,
    downlink_queue_size: int = 128,
):
    sid = "sess-tts-1"
    store = _FakeSessionStore(SessionState(session_id=sid))
    reg = ActiveStreamRegistry()
    ws = _FakeWS()
    tts_router: Optional[TTSProviderRouter] = None
    if tts_provider is not None:
        tts_router = create_tts_provider_router(cfg, mock_provider=tts_provider)
    coord = (
        StreamingResponseCoordinator(
            orchestrator=_FakeOrchestrator(outcome),  # type: ignore[arg-type]
            llm_provider=llm_provider,
            settings=cfg,
        )
        if include_coordinator
        else None
    )
    mgr = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        tts_router=tts_router,
        response_coordinator=coord,
        downlink_queue_size=downlink_queue_size,
        tts_backpressure_timeout_seconds=cfg.tts_backpressure_timeout_seconds,
    )
    stream = mgr.create_session(session_id=sid, websocket=ws, start_uplink_consumer=False)
    return sid, reg, ws, stream, coord


async def _wait_for_active_response(stream, timeout: float = 2.0) -> None:
    deadline = time.perf_counter() + timeout
    while stream.active_token is not None and time.perf_counter() < deadline:
        await asyncio.sleep(0.01)
    await stream.drain_downlink(timeout=0.5)


@pytest.mark.asyncio
async def test_default_disabled_m23_parity_and_honest_coordinator_gate() -> None:
    cfg = _settings(streaming_tts_enabled=False, streaming_llm_enabled=True)
    llm = _SequenceLLMStreamer([("Order ORD-1001 is shipped.", 0.0)])
    sid, _reg, ws, stream, _coord = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=llm,
        tts_provider=MockStreamingTTSProvider(),
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}))
        await stream.drain_downlink()
        ready = next(m for m in ws.sent_text if m["type"] == "session.ready")
        assert ready["payload"]["tts_streaming"] is False
        assert ready["payload"]["tts_provider"] == "none"

        stream._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream)
        assert ws.sent_bytes == []
        assert not any(m["type"].startswith("tts.") for m in ws.sent_text)
        assert any(m["type"] == "llm.response_end" for m in ws.sent_text)
    finally:
        await stream.cleanup()

    # Even with router configured, absent coordinator MUST report tts_streaming=False (M24-H1)
    cfg_on = _settings(streaming_tts_enabled=True, streaming_llm_enabled=False)
    sid2, _reg2, ws2, stream2, _ = _make_stack(
        cfg=cfg_on,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=MockStreamingTTSProvider(),
        include_coordinator=False,
    )
    stream2.start_background_tasks()
    try:
        await stream2.handle_text_message(_ctrl(sid2, "session.start", {}))
        await stream2.drain_downlink()
        ready2 = next(m for m in ws2.sent_text if m["type"] == "session.ready")
        assert ready2["payload"]["tts_streaming"] is False
        assert ready2["payload"]["tts_provider"] == "none"
    finally:
        await stream2.cleanup()


@pytest.mark.asyncio
async def test_tts_only_mode_tier1_unclear_audio_and_goodbye_shared_deadline() -> None:
    cfg = _settings(streaming_llm_enabled=False, streaming_tts_enabled=True)
    mock_tts = MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=2)
    sid, _reg, ws, stream, _coord = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=mock_tts,
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {"response_mode": "deterministic"}))
        await stream.drain_downlink()
        ready = next(m for m in ws.sent_text if m["type"] == "session.ready")
        assert ready["payload"]["llm_streaming"] is False
        assert ready["payload"]["tts_streaming"] is True
        assert ready["payload"]["tts_provider"] == "mock"
        assert ready["payload"]["tts_codec"] == "pcm_s16le_24k"

        # Tier 1 turn
        stream._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream)
        assert stream.state == StreamLifecycleState.LISTENING
        assert any(m["type"] == "tts.audio_start" for m in ws.sent_text)
        end_ev = next(m for m in ws.sent_text if m["type"] == "tts.audio_end")
        assert end_ev["payload"]["tts_fallback"] is False
        assert end_ev["payload"]["finish_reason"] == "completed"
        frames = [unpack_binary_frame(b) for b in ws.sent_bytes]
        assert frames[0].flags & FLAG_FIRST_AUDIO_CHUNK
        assert frames[-1].flags & FLAG_EOS and frames[-1].payload == b""

        # unclear_audio turn
        ws.sent_text.clear()
        ws.sent_bytes.clear()
        stream._dispatch_response_handoff(_handoff(is_valid=False, turn_id="turn-002"))
        await _wait_for_active_response(stream)
        assert any(m["type"] == "tts.audio_start" for m in ws.sent_text)
        assert any(m["type"] == "tts.audio_end" and not m["payload"]["tts_fallback"] for m in ws.sent_text)
    finally:
        await stream.cleanup()

    # Goodbye turn shares one bounded TTS_GOODBYE_DRAIN_TIMEOUT_SECONDS deadline (M24-H7)
    slow_tts = MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=4, chunk_delay_seconds=0.25)
    cfg_gb = _settings(streaming_llm_enabled=False, streaming_tts_enabled=True, tts_goodbye_drain_timeout_seconds=0.25)
    sid_gb, _reg_gb, ws_gb, stream_gb, _ = _make_stack(
        cfg=cfg_gb,
        outcome=_order_track_outcome(response_text="Goodbye, have a nice day!", route="goodbye", status="ended", session_ended=True),
        llm_provider=None,
        tts_provider=slow_tts,
    )
    stream_gb.start_background_tasks()
    try:
        await stream_gb.handle_text_message(_ctrl(sid_gb, "session.start", {}))
        await stream_gb.drain_downlink()
        t0 = time.perf_counter()
        stream_gb._dispatch_response_handoff(_handoff("bye"))
        await _wait_for_active_response(stream_gb, timeout=2.0)
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.2  # bounded by shared goodbye deadline
        assert stream_gb._close_requested_event.is_set()
        assert any(m["type"] == "session.ended" for m in ws_gb.sent_text)
    finally:
        await stream_gb.cleanup()


@pytest.mark.asyncio
async def test_tier2_streaming_tts_alignment_oversized_drop_and_stall_timer() -> None:
    cfg = _settings(tts_emit_alignment=True, tts_buffer_max_delay_ms=100)
    # Normal alignment emission
    mock_tts = MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=1, emit_alignment=True)
    llm = _SequenceLLMStreamer(
        [
            ("Your order ORD-1001 ", 0.0),
            ("is shipped,", 0.0),
            # Delay > 100ms to fire non-resetting stall timer on pending clause WITHOUT killing SSE
            (" and arriving soon.", 0.18),
        ]
    )
    sid, _reg, ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=llm,
        tts_provider=mock_tts,
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}))
        await stream.drain_downlink()
        stream._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream, timeout=3.0)

        llm_end = next(m for m in ws.sent_text if m["type"] == "llm.response_end")
        assert llm_end["payload"]["fallback_used"] is False
        assert "arriving soon" in llm_end["payload"]["full_text"]
        assert any(m["type"] == "tts.alignment" for m in ws.sent_text)
        assert any(m["type"] == "tts.audio_end" and not m["payload"]["tts_fallback"] for m in ws.sent_text)
    finally:
        await stream.cleanup()

    # Oversized alignment (> 32 KiB) dropped gracefully without failing audio (M24-L3)
    huge_align = TTSAlignmentEvent(
        chars=("a",) * 20000,
        start_times_ms=(0,) * 20000,
        durations_ms=(1,) * 20000,
    )
    mock_huge = MockStreamingTTSProvider(
        chunk_size_bytes=960,
        chunks_per_clause=1,
        emit_alignment=True,
        alignment_override=huge_align,
    )
    sid2, _reg2, ws2, stream2, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=_SequenceLLMStreamer([("Your order is shipped.", 0.0)]),
        tts_provider=mock_huge,
    )
    stream2.start_background_tasks()
    try:
        await stream2.handle_text_message(_ctrl(sid2, "session.start", {"response_mode": "llm_stream"}))
        await stream2.drain_downlink()
        stream2._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream2)
        assert not any(m["type"] == "tts.alignment" for m in ws2.sent_text)
        assert any(m["type"] == "tts.audio_end" and not m["payload"]["tts_fallback"] for m in ws2.sent_text)
    finally:
        await stream2.cleanup()


@pytest.mark.asyncio
async def test_case_a_poisoned_session_replaced_and_case_b_purges_queued_audio() -> None:
    # Case A: >=1 clause sent to TTS before tts.audio_start, then LLM sanitizer trips!
    hold_audio = asyncio.Event()
    sent_clause = asyncio.Event()
    mock_case_a = MockStreamingTTSProvider(
        chunk_size_bytes=960,
        chunks_per_clause=1,
        hold_before_first_audio_event=hold_audio,
        on_send_text_event=sent_clause,
    )
    llm_case_a = _SequenceLLMStreamer(
        [
            ("Your order ORD-1001 is shipped, ", 0.0),
            # Wait until first clause hits TTS provider before tripping mutation guard
            ("I have cancelled your order now.", 0.05),
        ]
    )
    cfg = _settings(tts_first_clause_min_chars=12)
    sid, _reg, ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(response_text="Order ORD-1001 is shipped."),
        llm_provider=llm_case_a,
        tts_provider=mock_case_a,
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}))
        await stream.drain_downlink()
        stream._dispatch_response_handoff(_handoff())
        await asyncio.wait_for(sent_clause.wait(), timeout=1.0)
        # Allow second LLM delta (0.05s) to trip sanitizer while session #0 is still pre-audio.
        await asyncio.sleep(0.1)
        hold_audio.set()
        await _wait_for_active_response(stream)

        assert len(mock_case_a.sessions_created) == 2  # poisoned session #0 closed, fresh session #1 used
        assert mock_case_a.sessions_created[0].cancelled is True
        assert mock_case_a.sessions_created[1].received_clauses == ["Order ORD-1001 is shipped."]
        llm_end = next(m for m in ws.sent_text if m["type"] == "llm.response_end")
        assert llm_end["payload"]["fallback_used"] is True
        tts_end = next(m for m in ws.sent_text if m["type"] == "tts.audio_end")
        assert tts_end["payload"]["tts_fallback"] is False
    finally:
        await stream.cleanup()

    # Case B: tts.audio_start already emitted, then LLM errors -> child tts_token purges audio,
    # parent emits llm.response_end + tts.audio_end(tts_fallback=True), NO response.interrupted!
    mock_case_b = MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=2)
    llm_case_b = _SequenceLLMStreamer(
        [
            ("Your order ORD-1001 is shipped, ", 0.0),
            ("boom", 0.12),
        ],
        raise_after=(1, StreamingLLMError("llm_stream_timeout", "timeout", retryable=True)),
    )
    sid_b, _reg_b, ws_b, stream_b, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=llm_case_b,
        tts_provider=mock_case_b,
    )
    stream_b.start_background_tasks()
    try:
        await stream_b.handle_text_message(_ctrl(sid_b, "session.start", {"response_mode": "llm_stream"}))
        await stream_b.drain_downlink()
        stream_b._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream_b)

        assert not any(m["type"] == "response.interrupted" for m in ws_b.sent_text)
        llm_end_b = next(m for m in ws_b.sent_text if m["type"] == "llm.response_end")
        assert llm_end_b["payload"]["fallback_used"] is True
        tts_end_b = next(m for m in ws_b.sent_text if m["type"] == "tts.audio_end")
        assert tts_end_b["payload"]["tts_fallback"] is True
        assert tts_end_b["payload"]["fallback_reason"] == "llm_fallback_after_audio_start"
        assert tts_end_b["payload"]["finish_reason"] in ("truncated", "fallback")
    finally:
        await stream_b.cleanup()


@pytest.mark.asyncio
async def test_empty_audio_start_failure_deadlock_immunity_and_post_chunk0_recovery() -> None:
    cfg = _settings()
    # Empty provider audio -> omits tts.audio_start and FLAG_EOS, emits tts_fallback=True
    sid, _reg, ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=MockStreamingTTSProvider(empty_audio=True),
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {}))
        await stream.drain_downlink()
        stream._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream)
        assert not any(m["type"] == "tts.audio_start" for m in ws.sent_text)
        assert ws.sent_bytes == []
        tts_end = next(m for m in ws.sent_text if m["type"] == "tts.audio_end")
        assert tts_end["payload"]["tts_fallback"] is True
        assert tts_end["payload"]["fallback_reason"] == "tts_empty_audio"
    finally:
        await stream.cleanup()

    # Early TTS error while LLM produces >16 clauses -> zero deadlock (M24-H8)
    many_deltas = [(f"Sentence number {i} is here. ", 0.0) for i in range(25)]
    sid_d, _reg_d, ws_d, stream_d, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=_SequenceLLMStreamer(many_deltas),
        tts_provider=MockStreamingTTSProvider(
            error_on_start=TTSErrorEvent("tts_auth_error", "bad key", False, 401)
        ),
    )
    stream_d.start_background_tasks()
    try:
        await stream_d.handle_text_message(_ctrl(sid_d, "session.start", {"response_mode": "llm_stream"}))
        await stream_d.drain_downlink()
        stream_d._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream_d, timeout=2.0)
        assert any(m["type"] == "llm.response_end" and not m["payload"]["fallback_used"] for m in ws_d.sent_text)
        tts_end_d = next(m for m in ws_d.sent_text if m["type"] == "tts.audio_end")
        assert tts_end_d["payload"]["tts_fallback"] is True
        assert tts_end_d["payload"]["fallback_reason"] == "tts_auth_error"
    finally:
        await stream_d.cleanup()

    # Post-chunk-0 TTS error recovers SPEAKING -> LISTENING cleanly (M24-M1)
    sid_r, _reg_r, ws_r, stream_r, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=MockStreamingTTSProvider(
            chunk_size_bytes=960,
            chunks_per_clause=3,
            error_after_chunks=(1, TTSErrorEvent("tts_upstream_error", "boom", True, 500)),
        ),
    )
    stream_r.start_background_tasks()
    try:
        await stream_r.handle_text_message(_ctrl(sid_r, "session.start", {}))
        await stream_r.drain_downlink()
        stream_r._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream_r)
        assert stream_r.state == StreamLifecycleState.LISTENING
        tts_end_r = next(m for m in ws_r.sent_text if m["type"] == "tts.audio_end")
        assert tts_end_r["payload"]["tts_fallback"] is True
        assert tts_end_r["payload"]["finish_reason"] == "truncated"
    finally:
        await stream_r.cleanup()

    # tts.audio_start enqueue rejection -> zero orphaned 0x02 / FLAG_EOS / tts.audio_end
    sid_rej, _reg_rej, ws_rej, stream_rej, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=2),
    )
    orig_send = stream_rej.send_control_event

    def _reject_audio_start(event_type, *args, **kwargs):
        if event_type == "tts.audio_start":
            return False
        return orig_send(event_type, *args, **kwargs)

    stream_rej.send_control_event = _reject_audio_start  # type: ignore[method-assign]
    stream_rej.start_background_tasks()
    try:
        await stream_rej.handle_text_message(_ctrl(sid_rej, "session.start", {}))
        await stream_rej.drain_downlink()
        stream_rej._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream_rej)
        assert ws_rej.sent_bytes == []
        assert not any(m["type"] == "tts.audio_end" for m in ws_rej.sent_text)
    finally:
        await stream_rej.cleanup()


@pytest.mark.asyncio
async def test_fast_response_interrupted_l6_l7_and_atomic_session_config() -> None:
    cfg = _settings()
    slow_cancel_tts = MockStreamingTTSProvider(
        chunk_size_bytes=960,
        chunks_per_clause=4,
        chunk_delay_seconds=0.1,
        cancel_delay_seconds=0.4,
    )
    sid, reg, ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=slow_cancel_tts,
    )
    await reg.try_register(sid, stream)
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {}))
        await stream.drain_downlink()

        # Malicious tts_voice_id rejected atomically without altering existing config (M24-H2)
        await stream.handle_text_message(
            _ctrl(
                sid,
                "session.config",
                {"response_mode": "deterministic", "tts_voice_id": "../evil?x=1"},
                seq=2,
            )
        )
        await stream.drain_downlink()
        assert any(
            m["type"] == "session.error" and m["payload"]["code"] == "invalid_tts_voice_id"
            for m in ws.sent_text
        )
        assert stream.response_mode == "llm_stream"

        # Start slow TTS turn, then trigger cancel via registry (same hook as REST OTP verify)
        stream._dispatch_response_handoff(_handoff())
        await asyncio.sleep(0.05)
        res = await reg.cancel_session(sid, reason="otp_verified")
        assert res is True
        await stream.drain_downlink()
        interrupted = next(m for m in ws.sent_text if m["type"] == "response.interrupted")
        assert interrupted["payload"]["cancel_propagation_ms"] < 25.0
        assert interrupted["payload"]["cancelled_at_stage"] in ("tts", "playback")

        # L7: overlapping new_turn advances generation_fence ONCE
        ws.sent_text.clear()
        stream._dispatch_response_handoff(_handoff(turn_id="turn-002"))
        gen_t2 = stream.generation_fence.active_generation_id
        stream._dispatch_response_handoff(_handoff(turn_id="turn-003"))
        gen_t3 = stream.generation_fence.active_generation_id
        assert gen_t3 == gen_t2 + 1
        await stream.drain_downlink()
        int_l7 = next(m for m in ws.sent_text if m["type"] == "response.interrupted")
        assert int_l7["payload"]["cancelled_generation_id"] == gen_t2
        assert int_l7["payload"]["active_generation_id"] == gen_t3
        assert stream.active_token is not None and stream.active_token.generation_id == gen_t3

        # L6: rapid triple-turn overlap cleans up every detached session even on session.end
        stream._dispatch_response_handoff(_handoff(turn_id="turn-004"))
        assert await stream.handle_text_message(_ctrl(sid, "session.end", {"reason": "hangup"}, seq=9)) == WS_CLOSE_NORMAL
        await stream.cleanup(reason="session_end_test")
        assert all(s.cancelled or s.closed for s in slow_cancel_tts.sessions_created)
        assert stream.live_task_count == 0
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_router_rejects_unsupported_codec_and_unknown_provider_no_silent_fallback() -> None:
    cfg = _settings()
    limited_tts = MockStreamingTTSProvider(supported_codecs=(CODEC_PCM_S16LE_24K,))
    router = TTSProviderRouter(
        providers={"mock": limited_tts},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    sid, _reg, ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=limited_tts,
    )
    stream._tts_router = router
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {}))
        await stream.handle_text_message(_ctrl(sid, "session.config", {"tts_codec": "pcm_s16le_8k"}, seq=2))
        await stream.handle_text_message(_ctrl(sid, "session.config", {"tts_provider": "nonexistent"}, seq=3))
        await stream.drain_downlink()
        codes = [m["payload"]["code"] for m in ws.sent_text if m["type"] == "session.error"]
        assert "unsupported_tts_codec" in codes
        assert "invalid_tts_provider" in codes
        assert stream.active_tts_route is not None
        assert stream.active_tts_route.codec == CODEC_PCM_S16LE_24K
        assert stream.active_tts_route.codec != CODEC_PCM_S16LE_8K
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_m3_terminal_eos_backpressure_marks_tts_audio_end_truncated() -> None:
    from app.services.streaming.protocol import FLAG_EOS

    cfg = _settings(streaming_llm_enabled=False, streaming_tts_enabled=True)
    mock_tts = MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=2)
    sid, _reg, ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=mock_tts,
    )
    orig_send = stream.send_audio_chunk_paced

    async def _fail_terminal_eos(**kwargs: Any) -> tuple[bool, str]:
        if kwargs.get("payload") == b"" and (kwargs.get("flags", 0) & FLAG_EOS):
            return False, "backpressure_timeout"
        return await orig_send(**kwargs)

    stream.send_audio_chunk_paced = _fail_terminal_eos  # type: ignore[method-assign]
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {}))
        await stream.drain_downlink()
        stream._dispatch_response_handoff(_handoff())
        await _wait_for_active_response(stream)
        await stream.drain_downlink()

        audio_end = next(m for m in ws.sent_text if m["type"] == "tts.audio_end")
        assert audio_end["payload"]["tts_fallback"] is True
        assert audio_end["payload"]["finish_reason"] == "truncated"
        assert audio_end["payload"]["fallback_reason"] == "tts_downlink_backpressure"
        assert audio_end["payload"]["chunks_sent"] > 0
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_m4_delayed_turn1_cleanup_does_not_clobber_turn2_tts_active_owner() -> None:
    from app.services.streaming.lifecycle import StreamLifecycleState, TurnCancellationToken

    cfg = _settings(streaming_llm_enabled=False, streaming_tts_enabled=True)
    sid, reg, ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=MockStreamingTTSProvider(),
    )
    await reg.try_register(sid, stream)
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {}))
        await stream.drain_downlink()

        tok1 = TurnCancellationToken(generation_id=stream.generation_fence.advance())
        tok2 = TurnCancellationToken(generation_id=stream.generation_fence.advance())
        stream.active_token = tok2
        stream.state = StreamLifecycleState.PROCESSING

        stream.set_tts_session_active(True, owner=tok1)
        stream.set_tts_session_active(True, owner=tok2)
        # Delayed finally from Turn 1 must NOT wipe Turn 2's active TTS ownership.
        stream.set_tts_session_active(False, owner=tok1)
        assert stream.is_tts_session_active is True

        cancelled = await reg.cancel_session(sid, reason="barge_in")
        assert cancelled is True
        await stream.drain_downlink()
        interrupted = next(m for m in ws.sent_text if m["type"] == "response.interrupted")
        assert interrupted["payload"]["cancelled_at_stage"] == "tts"

        # Clearing with the real owner resets cleanly.
        stream.set_tts_session_active(True, owner=tok2)
        stream.set_tts_session_active(False, owner=tok2)
        assert stream.is_tts_session_active is False
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_g3_m2_tier2_tts_tasks_tracked_and_unwound_on_cleanup() -> None:
    from app.services.streaming.tts.base import StreamingTTSProvider, StreamingTTSSession, TTSSessionConfig

    send_entered = asyncio.Event()

    class _SlowSendSession(StreamingTTSSession):
        def __init__(self, caps, cfg, token) -> None:
            self._caps = caps
            self._closed = False
            self._token = token
            self._gate = asyncio.Event()

        @property
        def capabilities(self):
            return self._caps

        @property
        def is_closed(self) -> bool:
            return self._closed

        async def start(self) -> None:
            return None

        async def send_text(self, text: str, *, flush: bool = False) -> None:
            send_entered.set()
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                await asyncio.sleep(0.08)
                raise

        async def finish_input(self) -> None:
            return None

        async def events(self):
            try:
                await self._gate.wait()
            except asyncio.CancelledError:
                raise
            if False:
                yield  # pragma: no cover

        async def cancel(self, reason: str = "cancelled") -> None:
            self._closed = True
            self._gate.set()

        async def close(self) -> None:
            self._closed = True
            self._gate.set()

    class _SlowSendProvider(StreamingTTSProvider):
        def __init__(self) -> None:
            self._inner = MockStreamingTTSProvider()

        @property
        def capabilities(self):
            return self._inner.capabilities

        @property
        def is_configured(self) -> bool:
            return True

        def create_session(self, config: TTSSessionConfig, *, cancel_token=None):
            return _SlowSendSession(self.capabilities, config, cancel_token)

        async def close(self) -> None:
            return None

    cfg = _settings(streaming_llm_enabled=True, streaming_tts_enabled=True)
    llm = _SequenceLLMStreamer(
        [("Order ORD-1001 is shipped. ", 0.0), ("Still streaming details. ", 0.5)]
    )
    sid, _reg, _ws, stream, _coord = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=llm,
        tts_provider=_SlowSendProvider(),
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}))
        await stream.drain_downlink()
        stream._dispatch_response_handoff(_handoff())
        await asyncio.wait_for(send_entered.wait(), timeout=1.0)
        assert stream.live_task_count >= 1
        await stream.cleanup(reason="g3_m2_test")
        assert stream.live_task_count == 0
        surviving = [
            t.get_name()
            for t in asyncio.all_tasks()
            if not t.done() and (f"tts-recv-{sid}" in t.get_name() or f"tts-send-{sid}" in t.get_name())
        ]
        assert surviving == []
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_g3_l3a_expired_deadline_skips_tts_start_without_runtime_warning() -> None:
    import time
    import warnings

    class _CountingTTS(MockStreamingTTSProvider):
        def __init__(self) -> None:
            super().__init__()
            self.start_calls = 0

        def create_session(self, config, *, cancel_token=None):
            sess = super().create_session(config, cancel_token=cancel_token)
            orig_start = sess.start

            async def _counted_start() -> None:
                self.start_calls += 1
                await orig_start()

            sess.start = _counted_start  # type: ignore[method-assign]
            return sess

    tts = _CountingTTS()
    cfg = _settings(streaming_llm_enabled=False, streaming_tts_enabled=True)
    sid, _reg, _ws, stream, coord = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=tts,
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {}))
        await stream.drain_downlink()
        tok = stream.begin_response_generation(turn_id="turn-exp", response_id="resp-exp")
        assert stream.active_tts_route is not None
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RuntimeWarning)
            st = await coord._synthesize_deterministic_tts(
                session=stream,
                route=stream.active_tts_route,
                text="Goodbye now.",
                parent_token=tok,
                turn_id="turn-exp",
                response_id="resp-exp",
                started_at=time.perf_counter(),
                deadline=time.perf_counter() - 0.1,
            )
        assert st.tts_fallback_reason == "tts_stream_timeout"
        assert tts.start_calls == 0
        assert not [w for w in caught if "was never awaited" in str(w.message)]
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_g3_l3c_cancel_and_session_end_clear_tts_active_owner() -> None:
    cfg = _settings(streaming_llm_enabled=False, streaming_tts_enabled=True)
    sid, _reg, _ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=MockStreamingTTSProvider(),
    )
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {}))
        await stream.drain_downlink()
        tok = stream.begin_response_generation(turn_id="turn-o", response_id="resp-o")
        stream.set_tts_session_active(True, owner=tok)
        await stream.cancel_active_response(reason="user_stop")
        assert stream.is_tts_session_active is False
        assert stream._tts_active_owner is None

        stream.set_tts_session_active(True, owner=tok)
        stream.request_close(emit_ended=True)
        assert stream.is_tts_session_active is False
        assert stream._tts_active_owner is None
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_g4_m2_cleanup_hard_bounded_on_stubborn_task() -> None:
    import time

    entered = asyncio.Event()
    release = asyncio.Event()

    async def _stubborn() -> None:
        entered.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    cfg = _settings(streaming_llm_enabled=False, streaming_tts_enabled=True)
    _sid, _reg, _ws, stream, _ = _make_stack(
        cfg=cfg,
        outcome=_order_track_outcome(),
        llm_provider=None,
        tts_provider=MockStreamingTTSProvider(),
    )
    stubborn_task = stream.spawn_tracked_task(_stubborn(), name="stubborn-test")
    await entered.wait()
    t0 = time.perf_counter()
    await asyncio.wait_for(stream.cleanup(reason="g4_m2_bound"), timeout=2.0)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.8
    # Unfinished stubborn task remains visible instead of being falsely dropped
    assert stream.live_task_count >= 1
    release.set()
    await asyncio.wait_for(stubborn_task, timeout=1.0)
    assert stream.live_task_count == 0
