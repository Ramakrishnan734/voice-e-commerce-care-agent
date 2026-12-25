"""Deterministic race, cancellation-ordering, cleanup-cap, and shutdown tests for M25."""

import asyncio
import json
from typing import Any, Optional

import httpx
import pytest

from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome
from app.services.streaming.lifecycle import (
    ActiveStreamRegistry,
    BoundedDownlinkQueue,
    DownlinkItem,
    StreamLifecycleState,
    TurnCancellationToken,
)
from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
from app.services.streaming.llm.events import ProviderDelta
from app.services.streaming.llm.groq_streamer import GroqResponseStreamer
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_24K,
    GenerationFence,
    build_json_envelope,
)
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.stt.events import STTTranscriptHandoff
from app.services.streaming.tts.base import StreamingTTSProvider, StreamingTTSSession, TTSSessionConfig
from app.services.streaming.tts.events import (
    TTSAudioChunkEvent,
    TTSCapabilities,
    TTSSessionEndEvent,
)
from app.services.streaming.tts.providers.elevenlabs import ElevenLabsStreamingTTSProvider
from app.services.streaming.tts.router import TTSProviderRouter
from app.services.streaming.vad import BargeInConfig, MockVADEngine


class _FakeStore:
    def __init__(self, sid: str) -> None:
        self._s = SessionState(session_id=sid)

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        return self._s if session_id == self._s.session_id else None


class _FakeWS:
    def __init__(self, *, send_bytes_started: Optional[asyncio.Event] = None, send_bytes_release: Optional[asyncio.Event] = None) -> None:
        self.sent_text: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []
        self.closed_codes: list[int] = []
        self._sb_started = send_bytes_started
        self._sb_release = send_bytes_release
        self._sb_blocked_once = False

    async def receive(self) -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        if (
            self._sb_started is not None
            and self._sb_release is not None
            and not self._sb_blocked_once
        ):
            self._sb_blocked_once = True
            self._sb_started.set()
            await self._sb_release.wait()
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        _ = reason
        self.closed_codes.append(code)


class _StaticOrchestrator:
    def __init__(self, outcome: StreamingTurnOutcome) -> None:
        self._outcome = outcome

    async def run_streaming_turn_commit(
        self,
        session_id: str,
        text: str,
        *,
        cancel_token: TurnCancellationToken,
        response_id: Optional[str] = None,
    ) -> StreamingTurnOutcome:
        _ = (session_id, text, cancel_token, response_id)
        return self._outcome


def _track_outcome(sid: str = "s1") -> StreamingTurnOutcome:
    return StreamingTurnOutcome(
        committed=True,
        route="order",
        action_performed="track",
        result=OrchestratorResult(
            session_id=sid,
            response_text="Your order ORD-1001 is shipped.",
            intent="order",
            sub_action="track",
            agent_name="order_agent",
            status="success",
            structured_data={"order_id": "ORD-1001", "status": "shipped"},
        ),
    )


def _handoff(sid: str = "s1", turn_id: str = "turn-001") -> STTTranscriptHandoff:
    return STTTranscriptHandoff(
        session_id=sid,
        turn_id=turn_id,
        generation_id=1,
        provider="mock",
        mode="streaming",
        text="Where is ORD-1001?",
        is_valid=True,
        language="en",
        duration_seconds=0.5,
        stt_ms=5.0,
    )


@pytest.mark.asyncio
async def test_purge_stale_with_bytes_accounts_binary_and_json_bytes() -> None:
    fence = GenerationFence(initial=1)
    q = BoundedDownlinkQueue(maxsize=16)
    tok1 = TurnCancellationToken(generation_id=1)
    b1 = b"\x01\x02" * 500  # 1000 bytes
    j1 = json.dumps({"msg": "hello"})  # 16 UTF-8 bytes
    ctrl = json.dumps({"ctrl": "keep"})
    assert q.enqueue(DownlinkItem(1, True, b1, tok1), fence) is True
    assert q.enqueue(DownlinkItem(1, False, j1, tok1), fence) is True
    assert q.enqueue(DownlinkItem(None, False, ctrl, None), fence) is True

    fence.advance()
    removed, purged_bytes = q.purge_stale_with_bytes(fence)
    assert removed == 2
    assert purged_bytes == len(b1) + len(j1.encode("utf-8"))
    assert q.size == 1


@pytest.mark.asyncio
async def test_gap_g4_and_m25_m3_tts_sender_cancelled_before_llm_aclose() -> None:
    order_log: list[str] = []
    tts_started = asyncio.Event()
    send_entered = asyncio.Event()
    llm_close_entered = asyncio.Event()
    llm_close_release = asyncio.Event()
    sender_cancelled = asyncio.Event()

    class _BarrierLLMSlowClose:
        model_name = "mock-llama"

        @property
        def is_configured(self) -> bool:
            return True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            try:
                yield ProviderDelta(text="Hello there customer care. ", finish_reason=None)
                await asyncio.Event().wait()
            finally:
                order_log.append("llm_aclose_enter")
                llm_close_entered.set()
                await llm_close_release.wait()
                order_log.append("llm_aclose_exit")

    class _BarrierTTSSession(StreamingTTSSession):
        def __init__(self, caps: TTSCapabilities, cfg: TTSSessionConfig, tok: TurnCancellationToken) -> None:
            self._caps = caps
            self._closed = False
            self._tok = tok
            self._gate = asyncio.Event()

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_closed(self) -> bool:
            return self._closed

        async def start(self) -> None:
            tts_started.set()

        async def send_text(self, text: str, *, flush: bool = False) -> None:
            _ = (text, flush)
            send_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                order_log.append("tts_sender_cancelled")
                sender_cancelled.set()
                raise

        async def finish_input(self) -> None:
            return None

        async def events(self):
            await self._gate.wait()
            if False:
                yield TTSAudioChunkEvent(audio_bytes=b"", chunk_index=0, codec=CODEC_PCM_S16LE_24K, sample_rate=24000)

        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            self._closed = True
            self._gate.set()

        async def close(self) -> None:
            self._closed = True
            self._gate.set()

    class _BarrierTTSProvider(StreamingTTSProvider):
        def __init__(self) -> None:
            self._caps = TTSCapabilities(
                provider_name="mock",
                model_name="mock-v1",
                supports_streaming_input=True,
                supports_streaming_output=True,
                supports_alignment=False,
                supports_server_cancel=True,
                supported_codecs=(CODEC_PCM_S16LE_24K,),
                supported_sample_rates=(24000,),
                max_chars_per_message=500,
            )

        @property
        def provider_name(self) -> str:
            return "mock"

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_configured(self) -> bool:
            return True

        def create_session(self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken) -> StreamingTTSSession:
            return _BarrierTTSSession(self._caps, config, cancel_token)

        async def close(self) -> None:
            return None

    sid = "sess-g4-m3"
    tts_prov = _BarrierTTSProvider()
    router = TTSProviderRouter(
        providers={"mock": tts_prov},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    settings = Settings(
        app_env="test",
        streaming_llm_enabled=True,
        streaming_tts_enabled=True,
        tts_provider="mock",
        tts_first_clause_min_chars=10,
    )
    coord = StreamingResponseCoordinator(
        orchestrator=_StaticOrchestrator(_track_outcome(sid)),  # type: ignore[arg-type]
        llm_provider=_BarrierLLMSlowClose(),  # type: ignore[arg-type]
        settings=settings,
    )
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(
            build_json_envelope(
                event_type="session.start",
                session_id=sid,
                turn_id=None,
                response_id=None,
                generation_id=0,
                seq=1,
                ts_ms=1,
                payload={},
            )
        )
        tok = stream.begin_response_generation(turn_id="turn-g4", response_id="resp-g4")
        handoff_task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=_handoff(sid, "turn-g4"),
                response_id="resp-g4",
                token=tok,
            )
        )
        await asyncio.wait_for(tts_started.wait(), timeout=2.0)
        await asyncio.wait_for(send_entered.wait(), timeout=2.0)

        # Synchronous barge-in cancels parent -> child tts_token -> attached sender_task BEFORE llm_aclose exits!
        stream.interrupt_active_response_nowait(reason="barge_in", schedule_cleanup=True)
        await asyncio.wait_for(sender_cancelled.wait(), timeout=1.0)
        # Release slow LLM close only after verifying sender cancelled while LLM close was blocked (or even before it entered).
        if llm_close_entered.is_set():
            assert "tts_sender_cancelled" in order_log
        llm_close_release.set()
        await asyncio.gather(handoff_task, return_exceptions=True)
        assert order_log.index("tts_sender_cancelled") < order_log.index("llm_aclose_exit")
        # Ensure tts.audio_end was suppressed on external cancel.
        await stream.drain_downlink()
        assert not any(m["type"] == "tts.audio_end" for m in ws.sent_text)
    finally:
        llm_close_release.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_gap_g3_new_turn_does_not_block_on_slow_cleanup_and_fifo_cap_4() -> None:
    sid = "sess-fifo-cap"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()

    started_events: list[asyncio.Event] = []
    cancelled_indices: list[int] = []
    release = asyncio.Event()

    def _make_hanging_cleanup(idx: int) -> Any:
        ev = asyncio.Event()
        started_events.append(ev)

        async def _cb() -> None:
            ev.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled_indices.append(idx)
                raise

        return _cb

    try:
        # Spawn 6 overlapping detached cleanups; FIFO cap=4 must cancel oldest (0 and 1).
        for idx in range(6):
            tok = stream.begin_response_generation(turn_id=f"t-{idx}", response_id=f"r-{idx}")
            tok.register_cleanup(_make_hanging_cleanup(idx))
            stream.interrupt_active_response_nowait(reason="barge_in", schedule_cleanup=True)
            await asyncio.wait_for(started_events[idx].wait(), timeout=1.0)
            assert len(stream._detached_cleanup_tasks) <= 4

        await asyncio.sleep(0)
        assert 0 in cancelled_indices and 1 in cancelled_indices

        # Gap G3: Turn N+1 starts immediately without waiting on Turn N's cleanup.
        turn_n1_started = asyncio.Event()

        class _FastCoord:
            is_llm_streaming_ready = False
            model_name = None

            async def handle_transcript_handoff(self, **kwargs: Any) -> None:
                _ = kwargs
                turn_n1_started.set()

        stream._response_coordinator = _FastCoord()
        tok_prev = stream.begin_response_generation(turn_id="t-prev", response_id="r-prev")
        tok_prev.register_cleanup(_make_hanging_cleanup(99))
        stream._dispatch_response_handoff(_handoff(sid, "t-next"))
        await asyncio.wait_for(turn_n1_started.wait(), timeout=0.5)
        release.set()
    finally:
        release.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_gap_g5_goodbye_drain_matrix_and_no_resurrection() -> None:
    sid = "sess-goodbye-matrix"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        gb_tok = stream.begin_response_generation(turn_id="t-gb", response_id="r-gb")
        stream.state = StreamLifecycleState.SPEAKING
        stream.begin_goodbye_drain(gb_tok)

        # 1. VAD barge-in and new_turn are STRICT NO-OPs during goodbye drain.
        res_bi = stream.interrupt_active_response_nowait(
            reason="barge_in", trigger_source="vad_barge_in"
        )
        assert res_bi["cancelled_at_stage"] == "draining"
        assert gb_tok.is_cancelled is False
        assert stream.state == StreamLifecycleState.SPEAKING
        assert not stream._close_requested_event.is_set()

        res_nt = stream.interrupt_active_response_nowait(
            reason="new_turn", trigger_source="new_turn"
        )
        assert res_nt["cancelled_at_stage"] == "draining"
        assert gb_tok.is_cancelled is False
        assert stream.state == StreamLifecycleState.SPEAKING

        # 2. Explicit response.cancel immediately requests close (ENDED), never LISTENING.
        await stream.cancel_active_response(
            reason="user_stop", trigger_source="client_cancel", wait_cleanup=False
        )
        assert stream.state == StreamLifecycleState.ENDED
        assert stream._close_requested_event.is_set() is True
        assert gb_tok.is_cancelled is True
        await stream.drain_downlink()
        assert any(m["type"] == "session.ended" for m in ws.sent_text)
    finally:
        await stream.cleanup()

    # 3. otp_submitted during goodbye drain also closes immediately.
    ws2 = _FakeWS()
    stream2 = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws2)
    stream2.start_background_tasks()
    try:
        gb2 = stream2.begin_response_generation(turn_id="t-gb2", response_id="r-gb2")
        stream2.state = StreamLifecycleState.SPEAKING
        stream2.begin_goodbye_drain(gb2)
        await stream2.cancel_active_response(
            reason="otp_submitted", trigger_source="otp_submitted", wait_cleanup=False
        )
        assert stream2.state == StreamLifecycleState.ENDED
        assert stream2._close_requested_event.is_set() is True
    finally:
        await stream2.cleanup()


@pytest.mark.asyncio
async def test_gap_g9_delayed_turn1_finally_cannot_clobber_turn2_state() -> None:
    sid = "sess-g9"
    ws = _FakeWS()
    cleanup_entered = asyncio.Event()
    cleanup_release = asyncio.Event()
    coord_done = asyncio.Event()

    class _InstantCoord:
        async def handle_transcript_handoff(self, **kwargs: Any) -> None:
            _ = kwargs
            coord_done.set()

    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        response_coordinator=_InstantCoord(),
    ).create_session(session_id=sid, websocket=ws)
    try:
        tok1 = stream.begin_response_generation(turn_id="t1", response_id="r1")

        async def _slow_cb() -> None:
            cleanup_entered.set()
            await cleanup_release.wait()

        tok1.register_cleanup(_slow_cb)
        stream.state = StreamLifecycleState.SPEAKING
        t1_task = asyncio.create_task(
            stream._run_response_turn(handoff=_handoff(sid, "t1"), response_id="r1", token=tok1)
        )
        await coord_done.wait()
        await cleanup_entered.wait()

        # Simulate Turn 2 taking ownership while Turn 1 sits inside token.run_cleanups().
        tok2 = stream.begin_response_generation(turn_id="t2", response_id="r2")
        stream.state = StreamLifecycleState.SPEAKING
        stream.set_tts_session_active(True, owner=tok2)

        cleanup_release.set()
        await t1_task

        assert stream.active_token is tok2
        assert stream.state == StreamLifecycleState.SPEAKING
        assert stream.is_tts_session_active is True
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_inflight_send_bytes_completes_at_most_one_chunk_then_interrupted() -> None:
    sb_started = asyncio.Event()
    sb_release = asyncio.Event()
    ws = _FakeWS(send_bytes_started=sb_started, send_bytes_release=sb_release)
    sid = "sess-inflight-bytes"
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        stream.state = StreamLifecycleState.SPEAKING
        for _ in range(4):
            assert (
                stream.send_audio_chunk(
                    codec=CODEC_PCM_S16LE_24K,
                    payload=b"\x01\x00" * 480,
                    generation_id=tok.generation_id,
                    cancel_token=tok,
                )
                is True
            )
        await asyncio.wait_for(sb_started.wait(), timeout=1.0)
        res = stream.interrupt_active_response_nowait(
            reason="barge_in", trigger_source="vad_barge_in", schedule_cleanup=True
        )
        assert res["purged_downlink_items"] == 3
        sb_release.set()
        await stream.drain_downlink()
        assert len(ws.sent_bytes) == 1
        assert ws.sent_text[-1]["type"] == "response.interrupted"
    finally:
        sb_release.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_independent_callback_and_child_cleanup_isolation() -> None:
    executed: list[str] = []
    parent = TurnCancellationToken(generation_id=1)
    child = parent.create_child()

    async def _raise_cb() -> None:
        executed.append("raise")
        raise RuntimeError("boom")

    async def _hang_cb() -> None:
        executed.append("hang")
        await asyncio.Event().wait()

    async def _ok_cb() -> None:
        executed.append("ok")

    async def _child_cb() -> None:
        executed.append("child")

    parent.register_cleanup(_raise_cb)
    parent.register_cleanup(_hang_cb)
    parent.register_cleanup(_ok_cb)
    child.register_cleanup(_child_cb)

    await parent.run_cleanups(per_callback_timeout=0.05)
    assert executed == ["raise", "hang", "ok", "child"]


@pytest.mark.asyncio
async def test_provider_close_drains_cleanup_tasks_for_groq_and_elevenlabs() -> None:
    # 1. GroqResponseStreamer.close() drains self._cleanup_tasks before client.aclose().
    groq_drained = asyncio.Event()
    client_closed = False

    class _DummyClient:
        async def aclose(self) -> None:
            nonlocal client_closed
            assert groq_drained.is_set()
            client_closed = True

    groq = GroqResponseStreamer(
        api_key="gsk-test-dummy-000000000000",
        http_client=_DummyClient(),  # type: ignore[arg-type]
    )
    groq._owns_client = True

    async def _groq_bg() -> None:
        await asyncio.sleep(0.02)
        groq_drained.set()

    gt = asyncio.create_task(_groq_bg())
    groq._cleanup_tasks.add(gt)
    gt.add_done_callback(groq._cleanup_tasks.discard)
    await groq.close()
    assert groq_drained.is_set() and client_closed is True
    assert groq._cleanup_tasks == set()

    # 2. ElevenLabsStreamingTTSProvider.close() drains _cleanup_tasks cleanly.
    el_drained = asyncio.Event()
    el = ElevenLabsStreamingTTSProvider(api_key="el-test-dummy-000000000000")

    async def _el_bg() -> None:
        await asyncio.sleep(0.02)
        el_drained.set()

    et = asyncio.create_task(_el_bg())
    el._cleanup_tasks.add(et)
    et.add_done_callback(el._cleanup_tasks.discard)
    await el.close()
    assert el_drained.is_set()
    assert el._cleanup_tasks == set()


@pytest.mark.asyncio
async def test_rapid_10x_barge_in_and_disconnect_zero_leaked_tasks() -> None:
    sid = "sess-10x-leak"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        vad_engine=MockVADEngine(probabilities=[0.9]),
        barge_in_config=BargeInConfig(enabled=True, cooldown_ms=0),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    executed = 0
    try:
        for idx in range(10):
            tok = stream.begin_response_generation(turn_id=f"t-{idx}", response_id=f"r-{idx}")
            stream.state = StreamLifecycleState.SPEAKING

            async def _noop_cleanup() -> None:
                nonlocal executed
                await asyncio.sleep(0)
                executed += 1

            tok.register_cleanup(_noop_cleanup)
            stream.interrupt_active_response_nowait(
                reason="barge_in", trigger_source="vad_barge_in", schedule_cleanup=True
            )
    finally:
        await stream.cleanup(reason="disconnect")

    assert executed == 10
    assert stream.live_task_count == 0
    assert len(stream._detached_cleanup_tasks) == 0
    assert stream._detached_worker_snapshots == {}
    assert stream.active_token is None


@pytest.mark.asyncio
async def test_barge_in_during_llm_first_token_wait() -> None:
    """§I #1: cancel while waiting for first LLM token emits stage=llm and zero llm.token."""
    llm_entered = asyncio.Event()
    llm_cancelled = asyncio.Event()

    class _FirstTokenWaitLLM:
        model_name = "mock-llama"

        @property
        def is_configured(self) -> bool:
            return True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            llm_entered.set()
            try:
                await asyncio.Event().wait()
                yield ProviderDelta(text="never", finish_reason=None)
            finally:
                llm_cancelled.set()

    sid = "sess-i1-llm-wait"
    settings = Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=False)
    coord = StreamingResponseCoordinator(
        orchestrator=_StaticOrchestrator(_track_outcome(sid)),  # type: ignore[arg-type]
        llm_provider=_FirstTokenWaitLLM(),  # type: ignore[arg-type]
        settings=settings,
    )
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True, allow_during_processing=True),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        stream.state = StreamLifecycleState.PROCESSING
        task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=_handoff(sid, "t1"),
                response_id="r1",
                token=tok,
            )
        )
        tok.attach_task(task)
        await asyncio.wait_for(llm_entered.wait(), timeout=1.0)
        res = stream.interrupt_active_response_nowait(
            reason="barge_in", trigger_source="vad_barge_in"
        )
        assert res["cancelled_at_stage"] == "llm"
        await asyncio.wait_for(llm_cancelled.wait(), timeout=1.0)
        await asyncio.gather(task, return_exceptions=True)
        await stream.drain_downlink()
        assert not any(m["type"] == "llm.token" for m in ws.sent_text)
        assert any(
            m["type"] == "response.interrupted" and m["payload"]["cancelled_at_stage"] == "llm"
            for m in ws.sent_text
        )
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_barge_in_during_tts_first_audio_wait_and_connected_no_text() -> None:
    """§I #2 & #3: cancel while TTS connected/waiting emits stage=tts, zero 0x02, no audio_end."""
    tts_started = asyncio.Event()
    tts_cancelled = asyncio.Event()
    block_send = asyncio.Event()

    class _NoAudioTTSSession(StreamingTTSSession):
        def __init__(self, caps: TTSCapabilities) -> None:
            self._caps = caps
            self._closed = False
            self._gate = asyncio.Event()

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_closed(self) -> bool:
            return self._closed

        async def start(self) -> None:
            tts_started.set()

        async def send_text(self, text: str, *, flush: bool = False) -> None:
            _ = (text, flush)
            await block_send.wait()

        async def finish_input(self) -> None:
            return None

        async def events(self):
            await self._gate.wait()
            if False:
                yield TTSAudioChunkEvent(
                    audio_bytes=b"", chunk_index=0, codec=CODEC_PCM_S16LE_24K, sample_rate=24000
                )

        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            self._closed = True
            tts_cancelled.set()
            self._gate.set()

        async def close(self) -> None:
            self._closed = True
            self._gate.set()

    class _NoAudioTTSProvider(StreamingTTSProvider):
        def __init__(self) -> None:
            self._caps = TTSCapabilities(
                provider_name="mock",
                model_name="mock-v1",
                supports_streaming_input=True,
                supports_streaming_output=True,
                supports_alignment=False,
                supports_server_cancel=True,
                supported_codecs=(CODEC_PCM_S16LE_24K,),
                supported_sample_rates=(24000,),
                max_chars_per_message=500,
            )

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_configured(self) -> bool:
            return True

        def create_session(
            self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
        ) -> StreamingTTSSession:
            _ = (config, cancel_token)
            return _NoAudioTTSSession(self._caps)

        async def close(self) -> None:
            return None

    sid = "sess-i2-i3-tts"
    tts_prov = _NoAudioTTSProvider()
    router = TTSProviderRouter(
        providers={"mock": tts_prov},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    settings = Settings(app_env="test", streaming_llm_enabled=False, streaming_tts_enabled=True)
    coord = StreamingResponseCoordinator(
        orchestrator=_StaticOrchestrator(_track_outcome(sid)),  # type: ignore[arg-type]
        settings=settings,
    )
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True, allow_during_processing=True),
    ).create_session(session_id=sid, websocket=ws)
    stream._tts_route = router.resolve()
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        stream.state = StreamLifecycleState.PROCESSING
        task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=_handoff(sid, "t1"),
                response_id="r1",
                token=tok,
            )
        )
        tok.attach_task(task)
        await asyncio.wait_for(tts_started.wait(), timeout=1.0)
        assert stream.is_tts_session_active is True
        res = stream.interrupt_active_response_nowait(
            reason="barge_in", trigger_source="vad_barge_in"
        )
        assert res["cancelled_at_stage"] == "tts"
        await asyncio.wait_for(tts_cancelled.wait(), timeout=1.0)
        await asyncio.gather(task, return_exceptions=True)
        await stream.drain_downlink()
        assert ws.sent_bytes == []
        assert not any(m["type"] == "tts.audio_end" for m in ws.sent_text)
    finally:
        block_send.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_new_turn_during_tts_handshake_and_late_connect_close() -> None:
    """§I #5 & #6: cancel during ElevenLabs handshake closes late-returned WS cleanly."""
    connect_entered = asyncio.Event()
    connect_release = asyncio.Event()
    ws_closed = asyncio.Event()

    class _LateFakeWS:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.closed = False

        async def send(self, data: str) -> None:
            self.sent.append(data)

        async def close(self) -> None:
            self.closed = True
            ws_closed.set()

        def __aiter__(self):
            return self

        async def __anext__(self) -> str:
            await asyncio.Event().wait()
            raise StopAsyncIteration

    late_ws = _LateFakeWS()

    class _LateCM:
        async def __aenter__(self) -> _LateFakeWS:
            connect_entered.set()
            try:
                await connect_release.wait()
            except asyncio.CancelledError:
                return late_ws
            return late_ws

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            _ = (exc_type, exc, tb)
            await late_ws.close()

    provider = ElevenLabsStreamingTTSProvider(
        api_key="el-test-dummy-000000000000",
        connect_timeout_seconds=1.0,
        ws_connect_factory=lambda *args, **kwargs: _LateCM(),
    )
    tok = TurnCancellationToken(generation_id=1)
    cfg = TTSSessionConfig(
        session_id="sess-el-race",
        turn_id="t1",
        response_id="r1",
        generation_id=1,
        voice_id="EXAVITQu4vr4xnSDxMaL",
        language="en",
        codec=CODEC_PCM_S16LE_24K,
        sample_rate=24000,
    )
    tts_sess = provider.create_session(cfg, cancel_token=tok)
    start_task = asyncio.create_task(tts_sess.start())
    await asyncio.wait_for(connect_entered.wait(), timeout=1.0)
    # Cancel handshake while in flight; __aenter__ still resolves with late_ws.
    tok.cancel("new_turn")
    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task
    await provider.close()
    assert late_ws.closed is True
    assert ws_closed.is_set()
    assert provider._cleanup_tasks == set()


@pytest.mark.asyncio
async def test_barge_in_races_tts_eos_suppresses_audio_end() -> None:
    """§I #7: external cancel arriving before final EOS suppresses tts.audio_end."""
    chunk_sent = asyncio.Event()
    release_end = asyncio.Event()

    class _EOSRaceTTSSession(StreamingTTSSession):
        def __init__(self, caps: TTSCapabilities) -> None:
            self._caps = caps
            self._closed = False

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_closed(self) -> bool:
            return self._closed

        async def start(self) -> None:
            return None

        async def send_text(self, text: str, *, flush: bool = False) -> None:
            _ = (text, flush)

        async def finish_input(self) -> None:
            return None

        async def events(self):
            yield TTSAudioChunkEvent(
                audio_bytes=b"\x01\x00" * 960,
                chunk_index=0,
                codec=CODEC_PCM_S16LE_24K,
                sample_rate=24000,
            )
            chunk_sent.set()
            await release_end.wait()
            yield TTSSessionEndEvent(provider="mock", finish_reason="completed")

        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            self._closed = True

        async def close(self) -> None:
            self._closed = True

    class _EOSRaceTTSProvider(StreamingTTSProvider):
        def __init__(self) -> None:
            self._caps = TTSCapabilities(
                provider_name="mock",
                model_name="mock-v1",
                supports_streaming_input=True,
                supports_streaming_output=True,
                supports_alignment=False,
                supports_server_cancel=True,
                supported_codecs=(CODEC_PCM_S16LE_24K,),
                supported_sample_rates=(24000,),
                max_chars_per_message=500,
            )

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_configured(self) -> bool:
            return True

        def create_session(
            self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
        ) -> StreamingTTSSession:
            _ = (config, cancel_token)
            return _EOSRaceTTSSession(self._caps)

        async def close(self) -> None:
            return None

    sid = "sess-i7-eos"
    router = TTSProviderRouter(
        providers={"mock": _EOSRaceTTSProvider()},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    coord = StreamingResponseCoordinator(
        orchestrator=_StaticOrchestrator(_track_outcome(sid)),  # type: ignore[arg-type]
        settings=Settings(app_env="test", streaming_llm_enabled=False, streaming_tts_enabled=True),
    )
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    stream._tts_route = router.resolve()
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=_handoff(sid, "t1"),
                response_id="r1",
                token=tok,
            )
        )
        tok.attach_task(task)
        await asyncio.wait_for(chunk_sent.wait(), timeout=1.0)
        stream.interrupt_active_response_nowait(reason="barge_in", trigger_source="vad_barge_in")
        release_end.set()
        await asyncio.gather(task, return_exceptions=True)
        await stream.drain_downlink()
        assert any(m["type"] == "response.interrupted" for m in ws.sent_text)
        assert not any(m["type"] == "tts.audio_end" for m in ws.sent_text)
    finally:
        release_end.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_disconnect_races_barge_in_no_orphan_tasks() -> None:
    """§I #9: WS disconnect racing active barge-in leaves zero orphan tasks and zero post-close writes."""
    sid = "sess-i9-disc"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        barge_in_config=BargeInConfig(enabled=True, cooldown_ms=0),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
    stream.state = StreamLifecycleState.SPEAKING

    async def _slow_cleanup() -> None:
        await asyncio.sleep(0.05)

    tok.register_cleanup(_slow_cleanup)
    stream.interrupt_active_response_nowait(reason="barge_in", schedule_cleanup=True)
    await stream.cleanup(reason="client_disconnect")
    sent_count = len(ws.sent_text)
    byte_count = len(ws.sent_bytes)
    assert stream.state == StreamLifecycleState.CLOSED
    assert stream.live_task_count == 0
    assert len(stream._detached_cleanup_tasks) == 0
    # Post-close emission must stay rejected.
    res = stream.interrupt_active_response_nowait(reason="barge_in")
    assert res["cancelled_at_stage"] == "closed"
    assert len(ws.sent_text) == sent_count
    assert len(ws.sent_bytes) == byte_count


@pytest.mark.asyncio
async def test_late_provider_audio_rejected_at_all_three_points(caplog: pytest.LogCaptureFixture) -> None:
    """§I #10: post-fence audio rejected in send_audio_chunk_paced, enqueue, and _downlink_sender_loop."""
    import logging

    sid = "sess-i10-late"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    old_tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
    old_gen = old_tok.generation_id
    # Advance fence before starting sender so we can also inject a stale queued item directly.
    old_tok.cancel("barge_in")
    stream.generation_fence.advance()

    with caplog.at_level(logging.DEBUG, logger="app.services.streaming.session_manager"):
        # Point 1: pre-sequence rejection in send_audio_chunk_paced
        ok1, reason1 = await stream.send_audio_chunk_paced(
            codec=CODEC_PCM_S16LE_24K,
            payload=b"\x01\x00" * 16,
            generation_id=old_gen,
            cancel_token=old_tok,
        )
        assert ok1 is False and reason1 in ("cancelled", "stale_generation")
        assert stream._downlink_audio_seq == 0

        # Point 2: enqueue rejection in BoundedDownlinkQueue.enqueue
        stale_item = DownlinkItem(
            generation_id=old_gen,
            is_binary=True,
            data=b"\x00" * 32,
            cancel_token=old_tok,
        )
        assert stream.downlink_queue.enqueue(stale_item, stream.generation_fence) is False

        # Point 3: _downlink_sender_loop pre-write fence check (item queued before fence bumped)
        stream.downlink_queue._deque.append(stale_item)
        stream.downlink_queue._not_empty.set()
        stream._downlink_idle.clear()
        stream.start_background_tasks()
        await stream.drain_downlink()
        await stream.cleanup()

    assert ws.sent_bytes == []
    assert stream.downlink_queue.stale_dropped_count == 2
    assert any(
        getattr(r, "event", None) == "ws.stale_frame_dropped"
        and getattr(r, "data", {}).get("drop_site") == "downlink_sender_loop"
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_stalled_detached_cleanup_timeout_and_exception_isolation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """§I #13 & #15: stalled cleanup logs timeout; callback exception never resurrects or breaks Turn 2."""
    import logging
    import app.services.streaming.session_manager as sm_mod

    orig_per_tok = sm_mod._DETACHED_PER_TOKEN_TIMEOUT_SECONDS
    orig_worker = sm_mod._DETACHED_WORKER_TIMEOUT_SECONDS
    sm_mod._DETACHED_PER_TOKEN_TIMEOUT_SECONDS = 0.08
    sm_mod._DETACHED_WORKER_TIMEOUT_SECONDS = 0.15
    sid = "sess-i13-i15"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        barge_in_config=BargeInConfig(enabled=True, cooldown_ms=0),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        with caplog.at_level(logging.WARNING):
            tok1 = stream.begin_response_generation(turn_id="t1", response_id="r1")

            async def _boom() -> None:
                raise RuntimeError("cleanup boom")

            async def _hang() -> None:
                await asyncio.Event().wait()

            tok1.register_cleanup(_boom)
            tok1.register_cleanup(_hang)
            stream.interrupt_active_response_nowait(reason="barge_in", schedule_cleanup=True)
            t1_gen = tok1.generation_id

            # Turn 2 begins immediately and stays unaffected.
            tok2 = stream.begin_response_generation(turn_id="t2", response_id="r2")
            assert tok2.generation_id > t1_gen
            assert stream.generation_fence.allows(t1_gen) is False

            # Wait for detached cleanup worker to finish within its bounded timeout.
            workers = list(stream._detached_cleanup_tasks)
            assert len(workers) == 1
            await asyncio.wait_for(asyncio.gather(*workers, return_exceptions=True), timeout=1.0)

            assert stream.active_token is tok2
            assert tok2.is_cancelled is False
            assert stream.generation_fence.allows(tok2.generation_id) is True
            assert stream.generation_fence.allows(t1_gen) is False
    finally:
        sm_mod._DETACHED_PER_TOKEN_TIMEOUT_SECONDS = orig_per_tok
        sm_mod._DETACHED_WORKER_TIMEOUT_SECONDS = orig_worker
        await stream.cleanup()

    assert any(getattr(r, "event", None) == "ws.response_cleanup_timeout" for r in caplog.records)


@pytest.mark.asyncio
async def test_m25_g2_m1_response_token_snapshot_isolates_slow_cb_from_siblings_and_child() -> None:
    """M25-G2-M1: slow callback #1 inside _run_response_token_snapshot never skips sibling or child."""
    sid = "sess-m1-isolate"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
    ).create_session(session_id=sid, websocket=ws)
    events: list[str] = []
    parent = TurnCancellationToken(generation_id=1)
    child = parent.create_child()

    async def _slow_cb1() -> None:
        events.append("slow_start")
        await asyncio.Event().wait()

    async def _ok_cb2() -> None:
        events.append("sibling_ok")

    async def _child_cb() -> None:
        events.append("child_ok")

    parent.register_cleanup(_slow_cb1)
    parent.register_cleanup(_ok_cb2)
    child.register_cleanup(_child_cb)

    await stream._run_response_token_snapshot([parent], timeout_per_token=0.05)
    assert events == ["slow_start", "sibling_ok", "child_ok"]
    await stream.cleanup()


@pytest.mark.asyncio
async def test_m25_g2_m2_client_cancel_reasons_close_goodbye_drain() -> None:
    """M25-G2-M2: client response.cancel with reason=barge_in or new_turn closes goodbye drain."""
    for reason in ("barge_in", "new_turn"):
        sid = f"sess-m2-gd-{reason}"
        ws = _FakeWS()
        stream = StreamingSessionManager(
            session_store=_FakeStore(sid),  # type: ignore[arg-type]
            registry=ActiveStreamRegistry(),
            barge_in_config=BargeInConfig(enabled=True),
        ).create_session(session_id=sid, websocket=ws)
        stream.start_background_tasks()
        try:
            gb_tok = stream.begin_response_generation(turn_id="t-gb", response_id="r-gb")
            stream.begin_goodbye_drain(gb_tok)
            msg = build_json_envelope(
                event_type="response.cancel",
                session_id=sid,
                turn_id=None,
                response_id=None,
                generation_id=gb_tok.generation_id,
                seq=1,
                ts_ms=0,
                payload={"target_generation_id": gb_tok.generation_id, "reason": reason},
            )
            await stream.handle_text_message(msg)
            assert stream.state == StreamLifecycleState.ENDED
            assert stream._close_requested_event.is_set()
            assert stream._close_requested_reason == reason
        finally:
            await stream.cleanup()


@pytest.mark.asyncio
async def test_l1_raw_handoff_cancel_g4_ordering_and_connected_no_text() -> None:
    """M25-G2-L1: raw handoff_task.cancel() stops TTS sender BEFORE awaiting provider_gen.aclose()."""
    order_log: list[str] = []
    send_entered = asyncio.Event()
    llm_close_entered = asyncio.Event()
    llm_close_release = asyncio.Event()
    sender_cancelled = asyncio.Event()

    class _SlowCloseLLM:
        model_name = "mock-llama"

        @property
        def is_configured(self) -> bool:
            return True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            try:
                yield ProviderDelta(text="Hello there customer care. ", finish_reason=None)
                await asyncio.Event().wait()
            finally:
                order_log.append("llm_aclose_enter")
                llm_close_entered.set()
                await llm_close_release.wait()
                order_log.append("llm_aclose_exit")

    class _SlowSendTTSSession(StreamingTTSSession):
        def __init__(self, caps: TTSCapabilities) -> None:
            self._caps = caps
            self._closed = False
            self._gate = asyncio.Event()

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_closed(self) -> bool:
            return self._closed

        async def start(self) -> None:
            return None

        async def send_text(self, text: str, *, flush: bool = False) -> None:
            _ = (text, flush)
            send_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                order_log.append("tts_sender_cancelled")
                sender_cancelled.set()
                raise

        async def finish_input(self) -> None:
            return None

        async def events(self):
            await self._gate.wait()
            if False:
                yield TTSAudioChunkEvent(
                    audio_bytes=b"", chunk_index=0, codec=CODEC_PCM_S16LE_24K, sample_rate=24000
                )

        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            self._closed = True
            self._gate.set()

        async def close(self) -> None:
            self._closed = True
            self._gate.set()

    class _SlowSendTTSProvider(StreamingTTSProvider):
        def __init__(self) -> None:
            self._caps = TTSCapabilities(
                provider_name="mock",
                model_name="mock-v1",
                supports_streaming_input=True,
                supports_streaming_output=True,
                supports_alignment=False,
                supports_server_cancel=True,
                supported_codecs=(CODEC_PCM_S16LE_24K,),
                supported_sample_rates=(24000,),
                max_chars_per_message=500,
            )

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_configured(self) -> bool:
            return True

        def create_session(
            self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
        ) -> StreamingTTSSession:
            _ = (config, cancel_token)
            return _SlowSendTTSSession(self._caps)

        async def close(self) -> None:
            return None

    sid = "sess-l1-raw-g4"
    router = TTSProviderRouter(
        providers={"mock": _SlowSendTTSProvider()},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    coord = StreamingResponseCoordinator(
        orchestrator=_StaticOrchestrator(_track_outcome(sid)),  # type: ignore[arg-type]
        llm_provider=_SlowCloseLLM(),  # type: ignore[arg-type]
        settings=Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=True),
    )
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        response_coordinator=coord,
    ).create_session(session_id=sid, websocket=ws)
    stream._tts_route = router.resolve()
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        handoff_task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=_handoff(sid, "t1"),
                response_id="r1",
                token=tok,
            )
        )
        await asyncio.wait_for(send_entered.wait(), timeout=1.0)
        # Cancel handoff_task directly (NOT interrupt_active_response_nowait) to prove coordinator G4 ordering.
        handoff_task.cancel()
        await asyncio.wait_for(llm_close_entered.wait(), timeout=1.0)
        await asyncio.wait_for(sender_cancelled.wait(), timeout=1.0)
        assert "tts_sender_cancelled" in order_log
        assert "llm_aclose_exit" not in order_log
        llm_close_release.set()
        await asyncio.gather(handoff_task, return_exceptions=True)
        assert order_log.index("tts_sender_cancelled") < order_log.index("llm_aclose_exit")
    finally:
        llm_close_release.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_l1_provider_close_force_cancels_hanging_cleanup_tasks() -> None:
    """M25-G2-L1: GroqResponseStreamer.close() and ElevenLabs close() bound hanging tasks."""
    import httpx

    groq = GroqResponseStreamer(
        api_key="gsk-test-dummy-000000000000",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200))),
    )
    el = ElevenLabsStreamingTTSProvider(api_key="el-test-dummy-000000000000")

    async def _hang() -> None:
        await asyncio.Event().wait()

    gt = asyncio.create_task(_hang())
    groq._cleanup_tasks.add(gt)
    gt.add_done_callback(groq._cleanup_tasks.discard)
    await asyncio.wait_for(groq.close(), timeout=3.0)
    assert gt.done() and groq._cleanup_tasks == set()

    et = asyncio.create_task(_hang())
    el._cleanup_tasks.add(et)
    et.add_done_callback(el._cleanup_tasks.discard)
    await asyncio.wait_for(el.close(), timeout=3.0)
    assert et.done() and el._cleanup_tasks == set()


@pytest.mark.asyncio
async def test_m25_g3_m1_run_cleanups_preserves_unstarted_siblings_and_children_on_cancel() -> None:
    """M25-G3-M1: External cancellation mid-callback preserves unstarted siblings and children."""
    calls: dict[str, int] = {
        "cb_done": 0,
        "cb_blocked": 0,
        "cb_unstarted": 0,
        "c1_blocked": 0,
        "c1_unstarted": 0,
        "c2_unstarted": 0,
    }
    cb_blocked_entered = asyncio.Event()
    c1_blocked_entered = asyncio.Event()
    never = asyncio.Event()

    async def _cb_done() -> None:
        calls["cb_done"] += 1

    async def _cb_blocked() -> None:
        calls["cb_blocked"] += 1
        cb_blocked_entered.set()
        await never.wait()

    async def _cb_unstarted() -> None:
        calls["cb_unstarted"] += 1

    async def _c1_blocked() -> None:
        calls["c1_blocked"] += 1
        c1_blocked_entered.set()
        await never.wait()

    async def _c1_unstarted() -> None:
        calls["c1_unstarted"] += 1

    async def _c2_unstarted() -> None:
        calls["c2_unstarted"] += 1

    parent = TurnCancellationToken(generation_id=1)
    parent.register_cleanup(_cb_done)
    parent.register_cleanup(_cb_blocked)
    parent.register_cleanup(_cb_unstarted)
    child1 = parent.create_child()
    child1.register_cleanup(_c1_blocked)
    child1.register_cleanup(_c1_unstarted)
    child2 = parent.create_child()
    child2.register_cleanup(_c2_unstarted)

    assert parent.has_pending_cleanups is True

    # Pass 1: cancel while parent cb_blocked is awaiting.
    t1 = asyncio.create_task(parent.run_cleanups(per_callback_timeout=5.0))
    await asyncio.wait_for(cb_blocked_entered.wait(), timeout=1.0)
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    assert parent.has_pending_cleanups is True
    assert calls["cb_done"] == 1
    assert calls["cb_blocked"] == 1
    assert calls["cb_unstarted"] == 0
    assert calls["c1_blocked"] == 0
    assert calls["c1_unstarted"] == 0
    assert calls["c2_unstarted"] == 0

    # Pass 2: finishes cb_unstarted, cancels while child1 c1_blocked is awaiting.
    t2 = asyncio.create_task(parent.run_cleanups(per_callback_timeout=5.0))
    await asyncio.wait_for(c1_blocked_entered.wait(), timeout=1.0)
    t2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t2
    assert parent.has_pending_cleanups is True
    assert calls["cb_unstarted"] == 1
    assert calls["c1_blocked"] == 1
    assert calls["c1_unstarted"] == 0
    assert calls["c2_unstarted"] == 0

    # Pass 3: final harvest completes child1 unstarted sibling and child2.
    await parent.run_cleanups(per_callback_timeout=5.0)
    assert parent.has_pending_cleanups is False
    assert calls == {
        "cb_done": 1,
        "cb_blocked": 1,
        "cb_unstarted": 1,
        "c1_blocked": 1,
        "c1_unstarted": 1,
        "c2_unstarted": 1,
    }


@pytest.mark.asyncio
async def test_m25_g3_m1_fifo_cap4_eviction_and_disconnect_preserve_sibling_and_child_cleanups() -> None:
    """M25-G3-M1: Real StreamingSession FIFO cap-4 eviction and disconnect harvest preserve unstarted cleanups."""
    sid_fifo = "sess-g3-m1-fifo"
    stream_fifo = StreamingSessionManager(
        session_store=_FakeStore(sid_fifo),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
    ).create_session(session_id=sid_fifo, websocket=_FakeWS())
    cb1_entered = asyncio.Event()
    cb2_done = asyncio.Event()
    child_done = asyncio.Event()
    release_fillers = asyncio.Event()
    fifo_counts = {"cb1": 0, "cb2": 0, "child": 0}

    async def _cb1() -> None:
        fifo_counts["cb1"] += 1
        cb1_entered.set()
        await release_fillers.wait()

    async def _cb2() -> None:
        fifo_counts["cb2"] += 1
        cb2_done.set()

    async def _child_cb() -> None:
        fifo_counts["child"] += 1
        child_done.set()

    async def _filler_block() -> None:
        await release_fillers.wait()

    try:
        tok0 = TurnCancellationToken(generation_id=1)
        tok0.register_cleanup(_cb1)
        tok0.register_cleanup(_cb2)
        c0 = tok0.create_child()
        c0.register_cleanup(_child_cb)
        stream_fifo._schedule_detached_cleanup(
            response_tokens=[tok0], generation_id=1, response_id="r0"
        )
        await asyncio.wait_for(cb1_entered.wait(), timeout=1.0)

        # Spawn 4 additional blocking workers so the 5th worker evicts worker 0 (cap = 4).
        for idx in range(1, 5):
            ftok = TurnCancellationToken(generation_id=idx + 1)
            ftok.register_cleanup(_filler_block)
            stream_fifo._schedule_detached_cleanup(
                response_tokens=[ftok], generation_id=idx + 1, response_id=f"r{idx}"
            )

        await asyncio.wait_for(cb2_done.wait(), timeout=1.5)
        await asyncio.wait_for(child_done.wait(), timeout=1.5)
        assert fifo_counts == {"cb1": 1, "cb2": 1, "child": 1}
        assert tok0.has_pending_cleanups is False
    finally:
        release_fillers.set()
        await stream_fifo.cleanup("disconnect")

    # Part 2: Disconnect cleanup() mid-cb1 preserves cb2 and child callback exactly once.
    sid_disc = "sess-g3-m1-disc"
    stream_disc = StreamingSessionManager(
        session_store=_FakeStore(sid_disc),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
    ).create_session(session_id=sid_disc, websocket=_FakeWS())
    dcb1_entered = asyncio.Event()
    never = asyncio.Event()
    disc_counts = {"cb1": 0, "cb2": 0, "child": 0}

    async def _dcb1() -> None:
        disc_counts["cb1"] += 1
        dcb1_entered.set()
        await never.wait()

    async def _dcb2() -> None:
        disc_counts["cb2"] += 1

    async def _dchild_cb() -> None:
        disc_counts["child"] += 1

    disc_tok = TurnCancellationToken(generation_id=10)
    disc_tok.register_cleanup(_dcb1)
    disc_tok.register_cleanup(_dcb2)
    dchild = disc_tok.create_child()
    dchild.register_cleanup(_dchild_cb)
    stream_disc._schedule_detached_cleanup(
        response_tokens=[disc_tok], generation_id=10, response_id="r-disc"
    )
    await asyncio.wait_for(dcb1_entered.wait(), timeout=1.0)
    await stream_disc.cleanup("disconnect")
    assert disc_counts == {"cb1": 1, "cb2": 1, "child": 1}
    assert disc_tok.has_pending_cleanups is False
    assert sum(1 for t in stream_disc._tasks if not t.done()) == 0


@pytest.mark.asyncio
async def test_m25_g3_l1_detached_worker_stt_runs_concurrently_and_timeout_preserves_unstarted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M25-G3-L1: STT snapshot runs concurrently with stalled response cleanup; timed-out unstarted response cb re-queues."""
    import app.services.streaming.session_manager as sm_mod

    monkeypatch.setattr(sm_mod, "_DETACHED_PER_TOKEN_TIMEOUT_SECONDS", 0.08)
    monkeypatch.setattr(sm_mod, "_DETACHED_WORKER_TIMEOUT_SECONDS", 0.12)

    sid = "sess-g3-l1"
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
    ).create_session(session_id=sid, websocket=_FakeWS())

    stt_ran = asyncio.Event()
    ok_resp_ran = False
    never = asyncio.Event()

    async def _stall_cb1() -> None:
        await never.wait()

    async def _stall_cb2() -> None:
        await never.wait()

    async def _ok_resp_cb() -> None:
        nonlocal ok_resp_ran
        ok_resp_ran = True

    async def _ok_stt_cb() -> None:
        stt_ran.set()

    resp_tok = TurnCancellationToken(generation_id=1)
    resp_tok.register_cleanup(_stall_cb1)
    resp_tok.register_cleanup(_stall_cb2)
    resp_tok.register_cleanup(_ok_resp_cb)
    stt_tok = TurnCancellationToken(generation_id=1)
    stt_tok.register_cleanup(_ok_stt_cb)

    worker = stream._schedule_detached_cleanup(
        response_tokens=[resp_tok],
        stt_tokens=[stt_tok],
        generation_id=1,
        response_id="r-l1",
    )
    assert worker is not None
    await asyncio.wait_for(worker, timeout=2.0)

    # STT ran concurrently without waiting for stalled response callbacks.
    assert stt_ran.is_set()
    # Response worker timed out before starting ok_resp_cb and re-queued resp_tok.
    assert ok_resp_ran is False
    assert resp_tok.has_pending_cleanups is True
    assert resp_tok in stream._pending_response_cleanup_tokens

    # Subsequent session.cleanup() drains the preserved unstarted callback.
    await stream.cleanup("disconnect")
    assert ok_resp_ran is True
    assert resp_tok.has_pending_cleanups is False


@pytest.mark.asyncio
async def test_m25_g3_l5_tts_connected_zero_text_emitted_cancels_cleanly() -> None:
    """M25-G3-L5 (§I #3): Interrupt while TTS start() is paused emits no text, no audio, and no audio_end."""
    start_entered = asyncio.Event()
    start_release = asyncio.Event()
    tts_cancelled = asyncio.Event()
    sent_texts: list[str] = []

    class _StartBarrierTTSSession(StreamingTTSSession):
        def __init__(self, caps: TTSCapabilities) -> None:
            self._caps = caps
            self._closed = False
            self._gate = asyncio.Event()

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_closed(self) -> bool:
            return self._closed

        async def start(self) -> None:
            start_entered.set()
            await start_release.wait()

        async def send_text(self, text: str, *, flush: bool = False) -> None:
            _ = flush
            sent_texts.append(text)

        async def finish_input(self) -> None:
            return None

        async def events(self):
            await self._gate.wait()
            if False:
                yield TTSAudioChunkEvent(
                    audio_bytes=b"", chunk_index=0, codec=CODEC_PCM_S16LE_24K, sample_rate=24000
                )

        async def cancel(self, reason: str = "cancelled") -> None:
            _ = reason
            self._closed = True
            tts_cancelled.set()
            self._gate.set()

        async def close(self) -> None:
            self._closed = True
            self._gate.set()

    class _StartBarrierTTSProvider(StreamingTTSProvider):
        def __init__(self) -> None:
            self._caps = TTSCapabilities(
                provider_name="mock",
                model_name="mock-v1",
                supports_streaming_input=True,
                supports_streaming_output=True,
                supports_alignment=False,
                supports_server_cancel=True,
                supported_codecs=(CODEC_PCM_S16LE_24K,),
                supported_sample_rates=(24000,),
                max_chars_per_message=500,
            )

        @property
        def capabilities(self) -> TTSCapabilities:
            return self._caps

        @property
        def is_configured(self) -> bool:
            return True

        def create_session(
            self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken
        ) -> StreamingTTSSession:
            _ = (config, cancel_token)
            return _StartBarrierTTSSession(self._caps)

        async def close(self) -> None:
            return None

    sid = "sess-g3-l5-tts-zero"
    router = TTSProviderRouter(
        providers={"mock": _StartBarrierTTSProvider()},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    coord = StreamingResponseCoordinator(
        orchestrator=_StaticOrchestrator(_track_outcome(sid)),  # type: ignore[arg-type]
        settings=Settings(app_env="test", streaming_llm_enabled=False, streaming_tts_enabled=True),
    )
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    stream._tts_route = router.resolve()
    stream.start_background_tasks()
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        handoff_task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=_handoff(sid, "t1"),
                response_id="r1",
                token=tok,
            )
        )
        await asyncio.wait_for(start_entered.wait(), timeout=1.0)
        res = stream.interrupt_active_response_nowait(reason="barge_in")
        assert res["cancelled_at_stage"] == "tts"
        start_release.set()
        await asyncio.gather(handoff_task, return_exceptions=True)
        await stream.drain_downlink()
        assert sent_texts == []
        assert tts_cancelled.is_set()
        assert ws.sent_bytes == []
        assert not any(m["type"] == "tts.audio_end" for m in ws.sent_text)
    finally:
        start_release.set()
        await stream.cleanup("disconnect")
