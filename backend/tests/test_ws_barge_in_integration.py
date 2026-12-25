"""Deterministic WebSocket integration tests for M25 full-duplex barge-in."""

import asyncio
import json
from typing import Any, AsyncIterator, Optional

import pytest

from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome
from app.services.streaming.lifecycle import ActiveStreamRegistry, StreamLifecycleState, TurnCancellationToken
from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
from app.services.streaming.protocol import CODEC_PCM_S16LE_16K, CODEC_PCM_S16LE_24K, build_json_envelope
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.stt.base import StreamingSTTSession, STTSessionConfig
from app.services.streaming.stt.events import (
    STTCapabilities,
    STTFinalTranscriptEvent,
    STTStreamEvent,
)
from app.services.streaming.stt.router import STTProviderRouter
from app.services.streaming.tts.providers.mock import MockStreamingTTSProvider
from app.services.streaming.tts.router import TTSProviderRouter
from app.services.streaming.vad import (
    BargeInConfig,
    EndpointingConfig,
    MockVADEngine,
    VADSpeechStartEvent,
)


class _FakeStore:
    def __init__(self, sids: list[str]) -> None:
        self._sessions = {sid: SessionState(session_id=sid) for sid in sids}

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        return self._sessions.get(session_id)


class _FakeWS:
    def __init__(self) -> None:
        self.sent_text: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []
        self.closed_codes: list[int] = []

    async def receive(self) -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        _ = reason
        self.closed_codes.append(code)


class _FakeClock:
    def __init__(self, now: float = 1.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance_ms(self, ms: float) -> None:
        self.now += ms / 1000.0


class _RecordingSTTSession(StreamingSTTSession):
    def __init__(self, idx: int, on_start: list[str], started_hook: Optional[asyncio.Event] = None) -> None:
        self._idx = idx
        self._on_start = on_start
        self._started_hook = started_hook
        self._closed = False
        self._audio_chunks: list[bytes] = []
        self._final_q: asyncio.Queue[STTStreamEvent] = asyncio.Queue()
        self._caps = STTCapabilities(
            provider_name="mock_stt",
            model_name="mock-stt-v1",
            tier="streaming",
            supports_streaming_input=True,
            supports_partial_transcripts=True,
            supports_final_transcript=True,
            supports_cancellation=True,
            supports_language_detection=False,
            supported_audio_formats=(),
            supported_languages=("en",),
            requires_endpoint_signal=True,
        )

    @property
    def capabilities(self) -> STTCapabilities:
        return self._caps

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def start(self) -> None:
        self._on_start.append(f"stt_start_{self._idx}")
        if self._started_hook is not None:
            self._started_hook.set()

    async def finish_input(self) -> None:
        return None

    async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
        if pcm_bytes:
            self._audio_chunks.append(pcm_bytes)
        if is_eos:
            await self._final_q.put(
                STTFinalTranscriptEvent(
                    text=f"Turn {self._idx} transcript",
                    provider="mock_stt",
                    language="en",
                    duration_seconds=0.5,
                    is_valid=True,
                    stt_ms=5.0,
                )
            )

    async def events(self) -> AsyncIterator[STTStreamEvent]:
        while not self._closed:
            ev = await self._final_q.get()
            yield ev
            return

    async def cancel(self, reason: str = "cancelled") -> None:
        _ = reason
        self._closed = True

    async def close(self) -> None:
        self._closed = True


class _RecordingSTTProvider:
    provider_name = "mock_stt"

    def __init__(self, event_log: list[str]) -> None:
        self._log = event_log
        self.sessions: list[_RecordingSTTSession] = []
        self.capabilities = STTCapabilities(
            provider_name="mock_stt",
            model_name="mock-stt-v1",
            tier="streaming",
            supports_streaming_input=True,
            supports_partial_transcripts=True,
            supports_final_transcript=True,
            supports_cancellation=True,
            supports_language_detection=False,
            supported_audio_formats=(),
            supported_languages=("en",),
            requires_endpoint_signal=True,
        )

    def is_configured(self) -> bool:
        return True

    def create_session(self, config: STTSessionConfig, *, cancel_token: TurnCancellationToken) -> StreamingSTTSession:
        _ = (config, cancel_token)
        s = _RecordingSTTSession(len(self.sessions) + 1, self._log)
        self.sessions.append(s)
        return s


def _ctrl(sid: str, event_type: str, payload: dict[str, Any], seq: int = 1) -> str:
    return build_json_envelope(
        event_type=event_type,
        session_id=sid,
        turn_id=None,
        response_id=None,
        generation_id=0,
        seq=seq,
        ts_ms=50,
        payload=payload,
    )


def _pcm(samples: int = 512) -> bytes:
    return b"\x02\x00" * samples


@pytest.mark.asyncio
async def test_vad_barge_in_fires_before_stt_start_preserves_speech_and_uses_g_plus_2() -> None:
    sid = "sess-ws-barge-e2e"
    order_log: list[str] = []
    store = _FakeStore([sid])
    reg = ActiveStreamRegistry()
    ws = _FakeWS()
    clock = _FakeClock(10.0)
    stt_prov = _RecordingSTTProvider(order_log)
    stt_router = STTProviderRouter(
        providers={"mock_stt": stt_prov},  # type: ignore[dict-item]
        default_provider="mock_stt",
    )
    tts_prov = MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=2)
    tts_router = TTSProviderRouter(
        providers={"mock": tts_prov},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )

    class _FakeOrch:
        async def run_streaming_turn_commit(
            self,
            session_id: str,
            text: str,
            *,
            cancel_token: TurnCancellationToken,
            response_id: Optional[str] = None,
        ) -> StreamingTurnOutcome:
            _ = (session_id, text, cancel_token, response_id)
            return StreamingTurnOutcome(
                committed=True,
                route="order",
                action_performed="track",
                result=OrchestratorResult(
                    session_id=sid,
                    response_text="Order ORD-1001 is shipped.",
                    intent="order",
                    sub_action="track",
                    agent_name="order_agent",
                    status="success",
                ),
            )

    coord = StreamingResponseCoordinator(
        orchestrator=_FakeOrch(),  # type: ignore[arg-type]
        settings=Settings(app_env="test", streaming_tts_enabled=True, tts_provider="mock"),
    )
    vad_engine = MockVADEngine(probabilities=[0.85, 0.85, 0.85, 0.85, 0.85])
    stream = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        stt_router=stt_router,
        tts_router=tts_router,
        response_coordinator=coord,
        vad_engine=vad_engine,
        vad_config=EndpointingConfig(speech_threshold=0.50, neg_threshold=0.35, min_speech_ms=96),
        barge_in_config=BargeInConfig(
            enabled=True,
            speech_threshold=0.65,
            min_speech_ms=160,
            cooldown_ms=250,
        ),
        barge_in_clock=clock,
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(_ctrl(sid, "session.start", {"stt_provider": "mock_stt"}, seq=1))
        await stream.drain_downlink()

        # Start Turn 1 (G = 1).
        tok1 = stream.begin_response_generation(turn_id="turn-001", response_id="resp-001")
        gen1 = tok1.generation_id
        assert gen1 == 1
        stream.state = StreamLifecycleState.SPEAKING

        # Instrument interrupt to record ordering relative to stt_start_1.
        orig_interrupt = stream.interrupt_active_response_nowait

        def _spy_interrupt(**kwargs: Any) -> dict[str, Any]:
            order_log.append("barge_in_interrupt")
            return orig_interrupt(**kwargs)

        stream.interrupt_active_response_nowait = _spy_interrupt  # type: ignore[method-assign]

        # Directly dispatch VADSpeechStartEvent with 5 qualifying windows (160ms).
        ev = VADSpeechStartEvent(
            probability=0.85,
            frame_seq=5,
            vad_onset_ms=160.0,
            preroll_pcm=(_pcm(), _pcm()),
            inference_ms=0.5,
            pending_probabilities=(0.85, 0.85, 0.85, 0.85, 0.85),
        )
        await stream._dispatch_vad_events([ev], route=stream._stt_route, sample_rate=16000)
        assert order_log == ["barge_in_interrupt", "stt_start_1"]
        assert tok1.is_cancelled is True
        # Generation fenced G -> G+1 (2); interrupting STT session is alive with pre-roll preserved!
        assert stream.generation_fence.active_generation_id == gen1 + 1
        assert len(stt_prov.sessions) == 1
        assert stt_prov.sessions[0].is_closed is False
        assert len(stt_prov.sessions[0]._audio_chunks) == 2

        await stream.drain_downlink()
        interrupted = next(m for m in ws.sent_text if m["type"] == "response.interrupted")
        assert interrupted["turn_id"] == "turn-001"  # Gap G2: NOT clobbered by Turn 2!
        assert interrupted["response_id"] == "resp-001"
        assert interrupted["payload"]["cancelled_generation_id"] == 1
        assert interrupted["payload"]["active_generation_id"] == 2
        assert interrupted["payload"]["trigger_source"] == "vad_barge_in"

        # Turn N+1 handoff allocates G+2 (3) per D3!
        from app.services.streaming.stt.events import STTTranscriptHandoff

        stream._dispatch_response_handoff(
            STTTranscriptHandoff(
                session_id=sid,
                turn_id="turn-002",
                generation_id=2,
                provider="mock_stt",
                mode="streaming",
                text="Actually track ORD-1002",
                is_valid=True,
                language="en",
                duration_seconds=0.5,
                stt_ms=5.0,
            )
        )
        assert stream.generation_fence.active_generation_id == 3
        assert stream.active_token is not None and stream.active_token.generation_id == 3
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_barge_in_evaluates_with_stt_route_none_and_idle_is_strict_noop() -> None:
    sid = "sess-no-stt-route"
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=_FakeStore([sid]),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        vad_engine=MockVADEngine(probabilities=[0.9]),
        barge_in_config=BargeInConfig(enabled=True, speech_threshold=0.65, min_speech_ms=160),
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        # Idle VAD barge-in MUST be a strict no-op (no fence advance, no response.interrupted).
        stream.state = StreamLifecycleState.LISTENING
        ev = VADSpeechStartEvent(
            probability=0.90,
            frame_seq=1,
            vad_onset_ms=160.0,
            preroll_pcm=(_pcm(),),
            inference_ms=0.5,
            pending_probabilities=(0.90,) * 5,
        )
        await stream._dispatch_vad_events([ev], route=None, sample_rate=16000)
        await stream.drain_downlink()
        assert stream.generation_fence.active_generation_id == 0
        assert not any(m["type"] == "response.interrupted" for m in ws.sent_text)

        # Active response with stt_route=None STILL cancels!
        tok = stream.begin_response_generation(turn_id="turn-a", response_id="resp-a")
        stream.state = StreamLifecycleState.SPEAKING
        await stream._dispatch_vad_events([ev], route=None, sample_rate=16000)
        await stream.drain_downlink()
        assert tok.is_cancelled is True
        assert any(m["type"] == "response.interrupted" for m in ws.sent_text)
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_d5_explicit_response_cancel_ignores_vad_cooldown_and_is_non_blocking() -> None:
    sid = "sess-d5-cd"
    ws = _FakeWS()
    clock = _FakeClock(50.0)
    cleanup_entered = asyncio.Event()
    cleanup_release = asyncio.Event()
    stream = StreamingSessionManager(
        session_store=_FakeStore([sid]),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        vad_engine=MockVADEngine(probabilities=[0.9]),
        barge_in_config=BargeInConfig(enabled=True, cooldown_ms=5000),
        barge_in_clock=clock,
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        # 1. Trigger VAD barge-in on gen 1 (starts 5000ms cooldown).
        tok1 = stream.begin_response_generation(turn_id="t1", response_id="r1")
        stream.state = StreamLifecycleState.SPEAKING
        ev = VADSpeechStartEvent(
            probability=0.90,
            frame_seq=1,
            vad_onset_ms=160.0,
            preroll_pcm=(_pcm(),),
            inference_ms=0.5,
            pending_probabilities=(0.90,) * 5,
        )
        await stream._dispatch_vad_events([ev], route=None, sample_rate=16000)
        assert tok1.is_cancelled is True

        # 2. Start gen 3 with slow hanging cleanup; explicit response.cancel MUST fire immediately despite 5s VAD cooldown and NOT block!
        tok2 = stream.begin_response_generation(turn_id="t2", response_id="r2")
        stream.state = StreamLifecycleState.SPEAKING

        async def _hang() -> None:
            cleanup_entered.set()
            await cleanup_release.wait()

        tok2.register_cleanup(_hang)
        await asyncio.wait_for(
            stream.handle_text_message(
                _ctrl(sid, "response.cancel", {"target_generation_id": tok2.generation_id, "reason": "user_stop"}, seq=5)
            ),
            timeout=0.5,
        )
        assert tok2.is_cancelled is True
        await stream.drain_downlink()
        ints = [m for m in ws.sent_text if m["type"] == "response.interrupted"]
        assert len(ints) == 2
        assert ints[-1]["payload"]["trigger_source"] == "client_cancel"
        cleanup_release.set()
    finally:
        cleanup_release.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_concurrent_two_session_isolation() -> None:
    s1, s2 = "sess-iso-1", "sess-iso-2"
    store = _FakeStore([s1, s2])
    reg = ActiveStreamRegistry(max_concurrent_sessions=4)
    ws1, ws2 = _FakeWS(), _FakeWS()
    mgr = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        vad_engine=MockVADEngine(probabilities=[0.9]),
        barge_in_config=BargeInConfig(enabled=True, speech_threshold=0.65, min_speech_ms=160),
    )
    st1 = mgr.create_session(session_id=s1, websocket=ws1)
    st2 = mgr.create_session(session_id=s2, websocket=ws2)
    await reg.try_register(s1, st1)
    await reg.try_register(s2, st2)
    st1.start_background_tasks()
    st2.start_background_tasks()
    try:
        tok1 = st1.begin_response_generation(turn_id="t1", response_id="r1")
        tok2 = st2.begin_response_generation(turn_id="t2", response_id="r2")
        st1.state = StreamLifecycleState.SPEAKING
        st2.state = StreamLifecycleState.SPEAKING
        st1.send_audio_chunk(codec=CODEC_PCM_S16LE_24K, payload=b"\x01\x00" * 100, generation_id=tok1.generation_id, cancel_token=tok1)
        st2.send_audio_chunk(codec=CODEC_PCM_S16LE_24K, payload=b"\x02\x00" * 100, generation_id=tok2.generation_id, cancel_token=tok2)

        ev = VADSpeechStartEvent(
            probability=0.90,
            frame_seq=1,
            vad_onset_ms=160.0,
            preroll_pcm=(_pcm(),),
            inference_ms=0.5,
            pending_probabilities=(0.90,) * 5,
        )
        # Barge-in on session 1 MUST NOT affect session 2.
        await st1._dispatch_vad_events([ev], route=None, sample_rate=16000)
        assert tok1.is_cancelled is True
        assert tok2.is_cancelled is False
        assert st2.state == StreamLifecycleState.SPEAKING
        await st1.drain_downlink()
        await st2.drain_downlink()
        assert any(m["type"] == "response.interrupted" for m in ws1.sent_text)
        assert not any(m["type"] == "response.interrupted" for m in ws2.sent_text)
        assert len(ws2.sent_bytes) == 1
    finally:
        await st1.cleanup()
        await st2.cleanup()


@pytest.mark.asyncio
async def test_rest_otp_verify_and_resend_cancel_active_stream_non_blocking() -> None:
    import httpx
    from fastapi import FastAPI

    from app.api.routes.auth import router as auth_router

    sid = "sess-otp-nonblock"
    store = _FakeStore([sid])
    reg = ActiveStreamRegistry()
    ws = _FakeWS()

    class _FakeOTPOrchestrator:
        async def verify_otp_for_session(self, session_id: str, otp: str) -> OrchestratorResult:
            _ = otp
            return OrchestratorResult(
                session_id=session_id,
                response_text="Verified.",
                intent="auth",
                sub_action="verify_otp",
                agent_name="auth_agent",
                status="success",
            )

        async def resend_otp_for_session(self, session_id: str) -> OrchestratorResult:
            return OrchestratorResult(
                session_id=session_id,
                response_text="OTP resent.",
                intent="auth",
                sub_action="resend_otp",
                agent_name="auth_agent",
                status="success",
            )

    class _FakeTTS:
        async def synthesize(self, text: str) -> Any:
            from types import SimpleNamespace

            _ = text
            return SimpleNamespace(
                audio_bytes=b"",
                audio_mime_type="audio/mpeg",
                latency_ms=1.0,
                tts_fallback=True,
            )

    app = FastAPI()
    app.include_router(auth_router, prefix="/api/v1")
    app.state.orchestrator = _FakeOTPOrchestrator()
    app.state.tts_service = _FakeTTS()
    app.state.active_stream_registry = reg

    recorded_wait_flags: list[bool] = []
    orig_cancel_session = reg.cancel_session

    async def _spy_cancel(
        session_id: str,
        *,
        reason: str = "otp_submitted",
        wait_cleanup: bool = False,
    ) -> bool:
        recorded_wait_flags.append(wait_cleanup)
        return await orig_cancel_session(session_id, reason=reason, wait_cleanup=wait_cleanup)

    reg.cancel_session = _spy_cancel  # type: ignore[method-assign]

    stream = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        barge_in_config=BargeInConfig(enabled=True),
    ).create_session(session_id=sid, websocket=ws)
    await reg.try_register(sid, stream)
    stream.start_background_tasks()
    cleanup_entered = asyncio.Event()
    cleanup_release = asyncio.Event()
    try:
        async def _slow_cleanup() -> None:
            cleanup_entered.set()
            await cleanup_release.wait()

        tok1 = stream.begin_response_generation(turn_id="t1", response_id="r1")
        tok1.register_cleanup(_slow_cleanup)
        stream.state = StreamLifecycleState.SPEAKING

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            r1 = await asyncio.wait_for(
                client.post(f"/api/v1/sessions/{sid}/auth/otp/verify", json={"otp": "123456"}),
                timeout=1.0,
            )
            assert r1.status_code == 200
            assert tok1.is_cancelled is True

            tok2 = stream.begin_response_generation(turn_id="t2", response_id="r2")
            tok2.register_cleanup(_slow_cleanup)
            stream.state = StreamLifecycleState.SPEAKING
            r2 = await asyncio.wait_for(
                client.post(f"/api/v1/sessions/{sid}/auth/otp/resend"),
                timeout=1.0,
            )
            assert r2.status_code == 200
            assert tok2.is_cancelled is True

        assert recorded_wait_flags == [False, False]
        await asyncio.wait_for(cleanup_entered.wait(), timeout=1.0)
    finally:
        cleanup_release.set()
        await stream.cleanup()


@pytest.mark.asyncio
async def test_response_cancel_reason_allowlist_and_rate_limiter_vs_vad() -> None:
    """M25-G2-L3 & L1: invalid cancel reason rejected; CancelRateLimiter exhaustion leaves VAD unblocked."""
    sid = "sess-l3-ratelimit"
    store = _FakeStore([sid])
    ws = _FakeWS()
    stream = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        vad_engine=MockVADEngine(probabilities=[0.9]),
        barge_in_config=BargeInConfig(enabled=True, speech_threshold=0.65, min_speech_ms=160, cooldown_ms=0),
        cancel_rate_limit_max=1,
        cancel_rate_limit_window_seconds=60.0,
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    try:
        # Invalid reason rejected with recoverable invalid_payload error.
        await stream.handle_text_message(
            _ctrl(sid, "response.cancel", {"reason": "arbitrary_unvalidated_reason"}, seq=1)
        )
        await stream.handle_text_message(_ctrl(sid, "response.cancel", {"reason": 123}, seq=2))
        await stream.drain_downlink()
        errs = [m for m in ws.sent_text if m["type"] == "session.error"]
        assert len(errs) == 2
        assert all(m["payload"]["code"] == "invalid_payload" for m in errs)

        # Exhaust CancelRateLimiter with 1 valid client response.cancel.
        tok1 = stream.begin_response_generation(turn_id="t1", response_id="r1")
        stream.state = StreamLifecycleState.SPEAKING
        await stream.handle_text_message(
            _ctrl(sid, "response.cancel", {"target_generation_id": tok1.generation_id, "reason": "user_stop"}, seq=3)
        )
        assert tok1.is_cancelled is True

        # Second client cancel is rate-limited.
        tok2 = stream.begin_response_generation(turn_id="t2", response_id="r2")
        stream.state = StreamLifecycleState.SPEAKING
        await stream.handle_text_message(
            _ctrl(sid, "response.cancel", {"target_generation_id": tok2.generation_id, "reason": "user_stop"}, seq=4)
        )
        assert tok2.is_cancelled is False

        # VAD barge-in MUST still fire despite CancelRateLimiter being exhausted.
        ev = VADSpeechStartEvent(
            probability=0.90,
            frame_seq=5,
            vad_onset_ms=160.0,
            preroll_pcm=(_pcm(),),
            inference_ms=0.5,
            pending_probabilities=(0.90,) * 5,
        )
        await stream._dispatch_vad_events([ev], route=None, sample_rate=16000)
        assert tok2.is_cancelled is True
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_m25_g3_l2_reconnect_seeds_response_id_past_prior_history() -> None:
    """M25-G3-L2: Reconnecting WS to active Redis session seeds response_id past prior history."""
    from contextlib import asynccontextmanager

    sid = "sess-g3-l2-reconnect"

    class _CASFakeStore:
        def __init__(self) -> None:
            self._s = SessionState(session_id=sid)
            self._lock = asyncio.Lock()

        @asynccontextmanager
        async def session_lock(self, session_id: str, *, ttl_seconds: int = 15, wait_timeout: float = 2.0):
            _ = (session_id, ttl_seconds, wait_timeout)
            async with self._lock:
                yield

        async def get_session(self, session_id: str) -> Optional[SessionState]:
            return self._s.model_copy(deep=True) if session_id == sid else None

        async def save_session_cas(self, session: SessionState, *, expected_version: int) -> None:
            assert session.state_version == expected_version
            session.state_version = expected_version + 1
            self._s = session.model_copy(deep=True)

    store = _CASFakeStore()
    reg = ActiveStreamRegistry()

    # WS #1 connects on fresh session, allocates resp-001 and resp-002, commits both, disconnects.
    ws1 = _FakeWS()
    s1 = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
    ).create_session(session_id=sid, websocket=ws1)
    s1.start_background_tasks()
    try:
        await s1.handle_text_message(_ctrl(sid, "session.start", {}, seq=1))
        r1 = s1._allocate_response_id()
        r2 = s1._allocate_response_id()
        assert (r1, r2) == ("resp-001", "resp-002")
        state = await store.get_session(sid)
        assert state is not None
        state.append_turn("Hi", "Hello.", response_id=r1, assistant_delivery_status="completed")
        state.append_turn("Order?", "Shipped.", response_id=r2, assistant_delivery_status="completed")
        assert state.turn_count == 2
        await store.save_session_cas(state, expected_version=state.state_version)
    finally:
        await s1.cleanup("disconnect")

    # WS #2 reconnects to the SAME active Redis session and allocates resp-003, resp-004.
    from app.orchestrator.graph import OrchestratorGraph
    from app.services.streaming.lifecycle import ResponseHistoryContext

    ws2 = _FakeWS()
    orch = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=None,  # type: ignore[arg-type]
        settings=Settings(app_env="test"),
    )
    coord = StreamingResponseCoordinator(
        orchestrator=orch,
        settings=Settings(app_env="test", streaming_llm_enabled=False, streaming_tts_enabled=False),
    )
    s2 = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        response_coordinator=coord,
        barge_in_config=BargeInConfig(enabled=True, history_patch_enabled=True),
    ).create_session(session_id=sid, websocket=ws2)
    s2.start_background_tasks()
    try:
        await s2.handle_text_message(_ctrl(sid, "session.start", {}, seq=1))
        r3 = s2._allocate_response_id()
        r4 = s2._allocate_response_id()
        assert (r3, r4) == ("resp-003", "resp-004")

        # Persist resp-003, then patch it on interrupt without touching resp-001/resp-002.
        state2 = await store.get_session(sid)
        assert state2 is not None
        state2.append_turn("Cancel?", "Checking", response_id=r3, assistant_delivery_status="completed")
        await store.save_session_cas(state2, expected_version=state2.state_version)

        tok3 = s2.begin_response_generation(turn_id="t3", response_id=r3)
        tok3.phase2_committed = True
        tok3.history_context = ResponseHistoryContext(
            response_id=r3,
            is_tier1_policy=False,
            emitted_parts=["Checking"],
        )
        res = s2.interrupt_active_response_nowait(reason="barge_in")
        assert res["history_patch_scheduled"] is True
        hpatch_tasks = [t for t in list(s2._tasks) if "ws-hpatch-" in t.get_name()]
        assert len(hpatch_tasks) == 1
        await asyncio.gather(*hpatch_tasks)

        final_state = await store.get_session(sid)
        assert final_state is not None
        asst = [t for t in final_state.conversation_history if t.role == "assistant"]
        assert [(t.response_id, t.delivery_status) for t in asst] == [
            ("resp-001", "completed"),
            ("resp-002", "completed"),
            ("resp-003", "interrupted"),
        ]
    finally:
        await s2.cleanup("disconnect")


@pytest.mark.asyncio
async def test_m25_g3_l5_full_uplink_queue_to_endpointing_barge_in_e2e() -> None:
    """M25-G3-L5: Packed binary frames flow through uplink_queue -> EndpointingStateMachine -> BargeInGate -> Turn 2."""
    from app.services.streaming.protocol import FRAME_UPLINK, pack_binary_frame

    sid = "sess-g3-l5-uplink-e2e"
    order_log: list[str] = []
    store = _FakeStore([sid])
    reg = ActiveStreamRegistry()
    ws = _FakeWS()
    clock = _FakeClock(10.0)
    stt_prov = _RecordingSTTProvider(order_log)
    stt_router = STTProviderRouter(
        providers={"mock_stt": stt_prov},  # type: ignore[dict-item]
        default_provider="mock_stt",
    )
    tts_prov = MockStreamingTTSProvider(chunk_size_bytes=960, chunks_per_clause=2)
    tts_router = TTSProviderRouter(
        providers={"mock": tts_prov},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    turn2_started = asyncio.Event()
    turn2_gens: list[int] = []

    class _RecordingOrch:
        async def run_streaming_turn_commit(
            self,
            session_id: str,
            text: str,
            *,
            cancel_token: TurnCancellationToken,
            response_id: Optional[str] = None,
        ) -> StreamingTurnOutcome:
            _ = (session_id, text, response_id)
            turn2_gens.append(cancel_token.generation_id)
            turn2_started.set()
            return StreamingTurnOutcome(
                committed=True,
                route="order",
                action_performed="track",
                result=OrchestratorResult(
                    session_id=sid,
                    response_text="Turn two order status.",
                    intent="order",
                    sub_action="track",
                    agent_name="order_agent",
                    status="success",
                ),
            )

    coord = StreamingResponseCoordinator(
        orchestrator=_RecordingOrch(),  # type: ignore[arg-type]
        settings=Settings(app_env="test", streaming_tts_enabled=True, tts_provider="mock"),
    )
    # 6 high-prob speech windows (192 ms >= 160 ms barge-in) followed by silence windows (min_silence_ms=160).
    vad_engine = MockVADEngine(probabilities=[0.85] * 6 + [0.10] * 12)
    stream = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        stt_router=stt_router,
        tts_router=tts_router,
        response_coordinator=coord,
        vad_engine=vad_engine,
        vad_config=EndpointingConfig(
            speech_threshold=0.50,
            neg_threshold=0.35,
            min_speech_ms=96,
            min_silence_ms=160,
        ),
        barge_in_config=BargeInConfig(
            enabled=True,
            speech_threshold=0.65,
            min_speech_ms=160,
            cooldown_ms=250,
        ),
        barge_in_clock=clock,
    ).create_session(session_id=sid, websocket=ws, start_uplink_consumer=True)
    stream.start_background_tasks()
    try:
        await stream.handle_text_message(
            _ctrl(sid, "session.start", {"stt_provider": "mock_stt"}, seq=1)
        )
        await stream.drain_downlink()

        # Activate Turn 1 (G = 1).
        tok1 = stream.begin_response_generation(turn_id="turn-001", response_id="resp-001")
        assert tok1.generation_id == 1
        stream.state = StreamLifecycleState.SPEAKING

        # Stream 16 packed binary PCM16 16kHz uplink frames (512 samples = 32 ms each).
        for seq in range(1, 17):
            frame = pack_binary_frame(
                frame_type=FRAME_UPLINK,
                codec=CODEC_PCM_S16LE_16K,
                generation_id=0,
                seq=seq,
                ts_ms=seq * 32,
                payload=_pcm(512),
            )
            await stream.handle_binary_message(frame)

        await asyncio.wait_for(turn2_started.wait(), timeout=2.0)
        await stream.drain_downlink()

        assert tok1.is_cancelled is True
        interrupted_evs = [m for m in ws.sent_text if m["type"] == "response.interrupted"]
        assert len(interrupted_evs) == 1
        intr = interrupted_evs[0]["payload"]
        assert intr["trigger_source"] == "vad_barge_in"
        assert intr["cancelled_generation_id"] == 1
        assert intr["active_generation_id"] == 2
        assert any(m["type"] == "transcript.final" for m in ws.sent_text)
        assert turn2_gens == [3]
        assert len(stt_prov.sessions) == 1
        assert len(stt_prov.sessions[0]._audio_chunks) > 0
    finally:
        await stream.cleanup("disconnect")
