"""Offline tests for SarvamBulbulStreamingTTSProvider, TTSProviderRouter voice defaults, and session voice carry-over."""

import asyncio
import base64
import json
from typing import Any

import pytest
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosedOK, InvalidStatus
from websockets.frames import Close
from websockets.http11 import Response

from app.core.config import Settings
from app.services.streaming.lifecycle import ActiveStreamRegistry, TurnCancellationToken
from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
)
from app.services.streaming.session_manager import StreamingSession
from app.services.streaming.tts.audio_framer import PCM16AudioFramer
from app.services.streaming.tts.base import TTSSessionConfig
from app.services.streaming.tts.events import (
    TTSAudioChunkEvent,
    TTSCapabilityError,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSSessionStartedEvent,
    TTSVoiceValidationError,
)
from app.services.streaming.tts.providers.mock import MockStreamingTTSProvider
from app.services.streaming.tts.providers.sarvam import (
    SarvamBulbulStreamingTTSProvider,
    chunk_sarvam_text,
    normalize_sarvam_tts_language,
)
from app.services.streaming.tts.router import TTSProviderRouter, create_tts_provider_router


class _FakeWS:
    def __init__(self, incoming: list[Any], *, hang_after_exhaust: bool = False, close_delay: float = 0.0) -> None:
        self._incoming = list(incoming)
        self._hang_after_exhaust = hang_after_exhaust
        self._close_delay = close_delay
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self.received_url = ""
        self.received_headers: dict[str, str] = {}
        self.received_max_size: int | None = None

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def recv(self) -> Any:
        if self._incoming:
            item = self._incoming.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        if self._hang_after_exhaust:
            await asyncio.sleep(30.0)
        raise ConnectionClosedOK(Close(1000, "done"), Close(1000, "done"))

    async def close(self) -> None:
        if self._close_delay > 0.0:
            await asyncio.sleep(self._close_delay)
        self.closed = True


def _make_ws_factory(fake_ws: _FakeWS, captured: dict[str, Any]):
    class _CM:
        async def __aenter__(self) -> _FakeWS:
            return fake_ws

        async def __aexit__(self, _exc_type, _exc, _tb) -> None:
            await fake_ws.close()

    def _connect(url: str, *, additional_headers: dict[str, str], max_size: int):
        captured["url"] = url
        captured["headers"] = dict(additional_headers)
        captured["max_size"] = max_size
        return _CM()

    return _connect


def _cfg(*, codec: int = CODEC_PCM_S16LE_24K, language: str = "en-IN", voice_id: str = "simran_en_customer") -> TTSSessionConfig:
    return TTSSessionConfig(
        session_id="sess-sarvam",
        turn_id="turn-1",
        response_id="resp-1",
        generation_id=1,
        voice_id=voice_id,
        codec=codec,
        sample_rate=24000,
        language=language,
    )


def test_language_normalization_and_chunking_and_ws_url_validation() -> None:
    assert normalize_sarvam_tts_language(None) == "en-IN"
    assert normalize_sarvam_tts_language("auto") == "en-IN"
    assert normalize_sarvam_tts_language("en") == "en-IN"
    assert normalize_sarvam_tts_language("ta") == "ta-IN"
    assert normalize_sarvam_tts_language("hi") == "hi-IN"
    assert normalize_sarvam_tts_language("or-IN") == "od-IN"
    assert normalize_sarvam_tts_language("ta-in") == "ta-IN"
    with pytest.raises(TTSCapabilityError, match="Unsupported Sarvam TTS language"):
        normalize_sarvam_tts_language("fr-FR")

    long_text = " ".join(["word"] * 700)
    chunks = chunk_sarvam_text(long_text, max_chars=2500)
    assert len(chunks) >= 2
    assert all(0 < len(c) <= 2500 for c in chunks)
    assert chunk_sarvam_text("   ") == []

    # Constructor validates ws_url strictly.
    for bad_ws in (
        "ws://api.sarvam.ai/text-to-speech/ws",
        "wss://api.sarvam.ai/text-to-speech/ws?api_key=leak",
        "wss://user:pass@api.sarvam.ai/text-to-speech/ws",
        "wss://api.sarvam.ai/text-to-speech/ws#frag",
    ):
        with pytest.raises(ValueError):
            SarvamBulbulStreamingTTSProvider(api_key="srv-test-key", ws_url=bad_ws)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("codec", "expected_fmt", "expected_rate"),
    [
        (CODEC_PCM_S16LE_24K, "linear16", 24000),
        (CODEC_PCM_S16LE_16K, "linear16", 16000),
        (CODEC_PCM_S16LE_8K, "linear16", 8000),
        (CODEC_MP3, "mp3", 22050),
    ],
)
async def test_sarvam_tts_streams_codecs_headers_and_skips_empty_flush(
    codec: int,
    expected_fmt: str,
    expected_rate: int,
) -> None:
    audio_b64 = base64.b64encode(b"\x01\x00\x02\x00").decode("ascii")
    fake_ws = _FakeWS(
        [
            json.dumps({"type": "audio", "data": {"audio": audio_b64}}),
            json.dumps({"type": "event", "data": {"event_type": "final"}}),
        ]
    )
    captured: dict[str, Any] = {}
    provider = SarvamBulbulStreamingTTSProvider(
        api_key="srv-secret-key",
        model="bulbul:v4-flash",
        ws_connect_factory=_make_ws_factory(fake_ws, captured),
    )
    assert provider.capabilities.sample_rate_for_codec(CODEC_MP3) == 22050
    assert provider.capabilities.supports_alignment is False
    assert provider.capabilities.supports_server_cancel is False

    token = TurnCancellationToken(generation_id=1)
    session = provider.create_session(_cfg(codec=codec, language="ta"), cancel_token=token)
    await session.start()
    assert captured["headers"] == {"Api-Subscription-Key": "srv-secret-key"}
    assert "model=bulbul%3Av4-flash" in captured["url"]
    assert "send_completion_event=true" in captured["url"]
    assert captured["max_size"] == 262_144
    assert fake_ws.sent[0] == {
        "type": "config",
        "data": {
            "target_language_code": "ta-IN",
            "speaker": "simran_en_customer",
            "output_audio_codec": expected_fmt,
            "speech_sample_rate": expected_rate,
        },
    }

    # Whitespace-only flush must NOT emit a premature flush frame.
    await session.send_text("   ", flush=True)
    assert len(fake_ws.sent) == 1

    await session.send_text("Vanakkam", flush=True)
    assert fake_ws.sent[1] == {"type": "text", "data": {"text": "Vanakkam"}}
    assert fake_ws.sent[2] == {"type": "flush"}

    events = [ev async for ev in session.events()]
    assert isinstance(events[0], TTSSessionStartedEvent)
    assert isinstance(events[1], TTSAudioChunkEvent)
    assert events[1].sample_rate == expected_rate
    assert isinstance(events[2], TTSSessionEndEvent)
    await session.close()
    await provider.close()


@pytest.mark.asyncio
async def test_sarvam_tts_protocol_errors_invalid_status_odd_pcm_and_premature_close() -> None:
    # InvalidStatus 402 -> tts_quota_exhausted (non-retryable)
    def _reject_402(*_a, **_kw):
        raise InvalidStatus(Response(402, "Payment Required", []))

    p402 = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_reject_402)
    s402 = p402.create_session(_cfg())
    await s402.start()
    ev402 = [ev async for ev in s402.events()]
    assert isinstance(ev402[0], TTSErrorEvent)
    assert ev402[0].code == "tts_quota_exhausted"
    assert ev402[0].retryable is False

    # Unexpected binary frame -> tts_protocol_error
    ws_bin = _FakeWS([b"\x00\x01"])
    p_bin = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_make_ws_factory(ws_bin, {}))
    s_bin = p_bin.create_session(_cfg())
    await s_bin.start()
    ev_bin = [ev async for ev in s_bin.events()]
    assert isinstance(ev_bin[-1], TTSErrorEvent) and ev_bin[-1].code == "tts_protocol_error"

    # Invalid base64 -> tts_protocol_error
    ws_b64 = _FakeWS([json.dumps({"type": "audio", "data": {"audio": "!!!not-base64!!!"}})])
    p_b64 = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_make_ws_factory(ws_b64, {}))
    s_b64 = p_b64.create_session(_cfg())
    await s_b64.start()
    ev_b64 = [ev async for ev in s_b64.events()]
    assert isinstance(ev_b64[-1], TTSErrorEvent) and ev_b64[-1].code == "tts_protocol_error"

    # In-band error code 408 -> tts_stream_timeout
    ws_err = _FakeWS([json.dumps({"type": "error", "data": {"code": 408, "message": "timeout srv-key"}})])
    p_err = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_make_ws_factory(ws_err, {}))
    s_err = p_err.create_session(_cfg())
    await s_err.start()
    ev_err = [ev async for ev in s_err.events()]
    assert isinstance(ev_err[-1], TTSErrorEvent)
    assert ev_err[-1].code == "tts_stream_timeout"
    assert "srv-key" not in ev_err[-1].message

    # Premature close before final event -> tts_upstream_error
    ws_premature = _FakeWS([])
    p_pre = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_make_ws_factory(ws_premature, {}))
    s_pre = p_pre.create_session(_cfg())
    await s_pre.start()
    ev_pre = [ev async for ev in s_pre.events()]
    assert isinstance(ev_pre[-1], TTSErrorEvent) and ev_pre[-1].code == "tts_upstream_error"

    # Odd-length PCM16 chunk passes through to PCM16AudioFramer without crashing.
    odd_b64 = base64.b64encode(b"\x01\x00\x02").decode("ascii")
    even_b64 = base64.b64encode(b"\x00\x03\x00").decode("ascii")
    ws_odd = _FakeWS(
        [
            json.dumps({"type": "audio", "data": {"audio": odd_b64}}),
            json.dumps({"type": "audio", "data": {"audio": even_b64}}),
            json.dumps({"type": "event", "data": {"event_type": "final"}}),
        ]
    )
    p_odd = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_make_ws_factory(ws_odd, {}))
    s_odd = p_odd.create_session(_cfg(codec=CODEC_PCM_S16LE_24K))
    await s_odd.start()
    framer = PCM16AudioFramer(codec=CODEC_PCM_S16LE_24K, sample_rate=24000, chunk_ms=40)
    framed_total = 0
    async for ev in s_odd.events():
        if isinstance(ev, TTSAudioChunkEvent):
            for chunk in framer.feed(ev.audio_bytes):
                framed_total += len(chunk.payload)
    for chunk in framer.flush_final():
        framed_total += len(chunk.payload)
    assert framed_total == 6


@pytest.mark.asyncio
async def test_sarvam_tts_bounded_close_on_barge_in() -> None:
    ws_hang = _FakeWS([], hang_after_exhaust=True, close_delay=2.5)
    provider = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_make_ws_factory(ws_hang, {}),
    )
    token = TurnCancellationToken(generation_id=1)
    session = provider.create_session(_cfg(), cancel_token=token)
    await session.start()
    started = asyncio.get_running_loop().time()
    token.cancel("barge_in")
    await token.run_cleanups()
    elapsed = asyncio.get_running_loop().time() - started
    assert elapsed < 1.5
    await provider.close()


@pytest.mark.asyncio
async def test_tts_router_per_provider_voices_and_session_voice_carryover() -> None:
    # Factory rejects invalid default voice id and production mock.
    prod = Settings(app_env="production", streaming_tts_enabled=True)
    with pytest.raises(ValueError, match="Mock TTS provider"):
        create_tts_provider_router(prod, mock_provider=MockStreamingTTSProvider())
    with pytest.raises(TTSVoiceValidationError):
        TTSProviderRouter(
            providers={"mock": MockStreamingTTSProvider()},
            default_provider="mock",
            default_codec_name="pcm_s16le_24k",
            default_voice_id="default_voice",
            default_voice_ids_by_provider={"mock": "bad voice!"},
        )

    mock_tts = MockStreamingTTSProvider()
    sarvam_tts = SarvamBulbulStreamingTTSProvider(api_key="srv-key", default_speaker="simran_en_customer")
    router = TTSProviderRouter(
        providers={"mock": mock_tts, "sarvam": sarvam_tts},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="mock_default_voice",
        default_voice_ids_by_provider={"mock": "mock_default_voice", "sarvam": "simran_en_customer"},
    )
    assert router.resolve(requested_provider="sarvam").voice_id == "simran_en_customer"
    assert router.resolve(requested_provider="sarvam", requested_codec="mp3").sample_rate == 22050

    class _NoopWS:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def receive(self) -> dict[str, Any]:
            return {"type": "websocket.disconnect"}

        async def send_text(self, data: str) -> None:
            self.sent.append(data)

        async def send_bytes(self, _data: bytes) -> None:
            pass

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            pass

    class _Store:
        async def get_session(self, _sid: str) -> Any:
            return type("_S", (), {"status": "active", "state_version": 1, "turn_count": 0, "conversation_history": []})()

    session = StreamingSession(
        session_id="sess-tts-switch",
        websocket=_NoopWS(),
        session_store=_Store(),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        start_uplink_consumer=False,
    )
    await session._handle_session_start({"tts_provider": "mock", "tts_voice_id": "custom_mock_voice"})
    assert session.active_tts_route is not None
    assert session.active_tts_route.voice_id == "custom_mock_voice"

    # Same-provider config update carries over voice_id.
    await session._handle_session_config({"tts_codec": "pcm_s16le_16k"})
    assert session.active_tts_route.voice_id == "custom_mock_voice"

    # Switching provider must NOT carry over previous provider's voice_id.
    await session._handle_session_config({"tts_provider": "sarvam"})
    assert session.active_tts_route.provider_name == "sarvam"
    assert session.active_tts_route.voice_id == "simran_en_customer"


@pytest.mark.asyncio
async def test_coordinator_tts_circuit_open_degrades_gracefully() -> None:
    from contextlib import asynccontextmanager
    from app.contracts.agent_contracts import AgentOutput, ExtractedEntities
    from app.contracts.session_contracts import SessionState
    from app.orchestrator.graph import OrchestratorGraph
    from app.orchestrator.intent_classifier import IntentClassification
    from app.services.streaming.llm.coordinator import StreamingResponseCoordinator
    from app.services.streaming.llm.mock_streamer import MockResponseStreamer
    from app.services.streaming.providers.errors import NormalizedProviderError
    from app.services.streaming.providers.resilience import ProviderCircuitRegistry
    from app.services.streaming.stt.events import STTTranscriptHandoff

    class _CASStore:
        def __init__(self, state: SessionState) -> None:
            self._data = {state.session_id: state.model_copy(deep=True)}
            self._lock = asyncio.Lock()

        @asynccontextmanager
        async def session_lock(self, _sid: str, **_kw: Any):
            async with self._lock:
                yield

        async def get_session(self, sid: str) -> SessionState | None:
            rec = self._data.get(sid)
            return rec.model_copy(deep=True) if rec is not None else None

        async def save_session_cas(self, session: SessionState, *, expected_version: int) -> None:
            session.state_version = expected_version + 1
            self._data[session.session_id] = session.model_copy(deep=True)

    class _StubClassifier:
        async def classify(self, _transcript: str, _state: SessionState) -> IntentClassification:
            return IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            )

    class _StubOrderAgent:
        async def execute(self, _req: Any) -> AgentOutput:
            return AgentOutput(
                agent_name="order_agent",
                action_performed="track",
                status="success",
                customer_response="Order ORD-1001 is shipped.",
                structured_data={"order_id": "ORD-1001", "status": "shipped"},
            )

    class _NoopWS:
        def __init__(self) -> None:
            self.sent_text: list[str] = []

        async def receive(self) -> dict[str, Any]:
            return {"type": "websocket.disconnect"}

        async def send_text(self, data: str) -> None:
            self.sent_text.append(data)

        async def send_bytes(self, _data: bytes) -> None:
            pass

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            pass

    sid = "sess-tts-circ-m28"
    store = _CASStore(SessionState(session_id=sid))
    settings = Settings(app_env="test", streaming_llm_enabled=True, streaming_tts_enabled=True)
    graph = OrchestratorGraph(
        session_store=store,  # type: ignore[arg-type]
        classifier=_StubClassifier(),  # type: ignore[arg-type]
        settings=settings,
        agents={"order": _StubOrderAgent()},  # type: ignore[dict-item]
    )
    circ = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)
    mock_tts = MockStreamingTTSProvider()
    tts_router = TTSProviderRouter(
        providers={"mock": mock_tts},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="mock_default_voice",
        default_voice_ids_by_provider={"mock": "mock_default_voice"},
    )
    coord = StreamingResponseCoordinator(
        orchestrator=graph,
        llm_provider=MockResponseStreamer(tokens=["Order ORD-1001 is shipped."]),
        circuit_registry=circ,
        settings=settings,
    )
    ws = _NoopWS()
    session = StreamingSession(
        session_id=sid,
        websocket=ws,
        session_store=store,  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=tts_router,
        circuit_registry=circ,
        response_coordinator=coord,
        start_uplink_consumer=False,
    )
    session._tts_route = tts_router.resolve(requested_provider="mock")
    # Now trip the circuit after session route resolution so _run_tts_consumer hits acquire_permit().
    permit = circ.acquire_permit("tts", "mock")
    permit.record_failure(
        NormalizedProviderError(
            layer="tts",
            provider="mock",
            category="transient_upstream",
            code="tts_upstream_error",
            message="down",
            retryable=True,
        )
    )
    session.start_background_tasks()
    try:
        tok = session.begin_response_generation(turn_id="turn-1", response_id="resp-1")
        handoff = STTTranscriptHandoff(
            session_id=sid,
            turn_id="turn-1",
            generation_id=tok.generation_id,
            provider="mock",
            mode="streaming",
            text="Where is ORD-1001?",
            is_valid=True,
            language="en",
            duration_seconds=0.5,
            stt_ms=5.0,
        )
        await coord.handle_transcript_handoff(
            session=session, handoff=handoff, response_id="resp-1", token=tok
        )
        await asyncio.wait_for(session._downlink_idle.wait(), timeout=1.0)
        msgs = [json.loads(t) for t in ws.sent_text]
        tts_ends = [m for m in msgs if m["type"] == "tts.audio_end"]
        assert len(tts_ends) == 1
        assert tts_ends[0]["payload"]["tts_fallback"] is True
        assert tts_ends[0]["payload"]["fallback_reason"] == "tts_circuit_open"
    finally:
        await session.cleanup()


@pytest.mark.asyncio
async def test_sarvam_tts_queue_full_burst_backpressure_and_sentinel() -> None:
    """M28-IMPL-H1: 70 audio frames + final never drops frames or hangs events()."""
    audio_b64 = base64.b64encode(b"\x01\x00\x02\x00").decode("ascii")
    incoming = [json.dumps({"type": "audio", "data": {"audio": audio_b64}}) for _ in range(70)]
    incoming.append(json.dumps({"type": "event", "data": {"event_type": "final"}}))
    fake_ws = _FakeWS(incoming)
    provider = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_make_ws_factory(fake_ws, {}),
    )
    session = provider.create_session(_cfg())
    await session.start()
    await asyncio.sleep(0.05)  # Let recv_loop fill maxsize=64 and hit backpressure.
    events = await asyncio.wait_for(_collect_events(session), timeout=2.0)
    audio_events = [e for e in events if isinstance(e, TTSAudioChunkEvent)]
    assert len(audio_events) == 70
    assert isinstance(events[-1], TTSSessionEndEvent)
    assert events[-1].provider_chunks == 70
    await provider.close()


async def _collect_events(session) -> list[Any]:
    return [ev async for ev in session.events()]


@pytest.mark.asyncio
async def test_sarvam_tts_cancel_during_coroutine_connect_closes_socket() -> None:
    """M28-IMPL-M1: cancelling during late-resolving and cancellable coroutine handshakes cleans up."""
    # 1. Late-resolving handshake that ignores cancel and returns fake_ws.
    entered_connect = asyncio.Event()
    release_connect = asyncio.Event()
    fake_ws = _FakeWS([], hang_after_exhaust=True)

    async def _late_coro_connect(_url: str, *, additional_headers: dict[str, str], max_size: int):
        del additional_headers, max_size
        entered_connect.set()
        try:
            await release_connect.wait()
        except asyncio.CancelledError:
            await release_connect.wait()
        return fake_ws

    provider = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_late_coro_connect,
    )
    session = provider.create_session(_cfg())
    start_task = asyncio.create_task(session.start())
    await asyncio.wait_for(entered_connect.wait(), timeout=1.0)
    cancel_task = asyncio.create_task(session.cancel("barge_in"))
    await asyncio.sleep(0.02)
    release_connect.set()
    await asyncio.wait_for(asyncio.gather(start_task, cancel_task), timeout=2.0)
    await provider.close()
    assert fake_ws.closed is True

    # 2. Standard cancellable coroutine handshake completes cleanly with zero events.
    entered_connect2 = asyncio.Event()
    release_connect2 = asyncio.Event()

    async def _cancellable_coro_connect(_url: str, *, additional_headers: dict[str, str], max_size: int):
        del additional_headers, max_size
        entered_connect2.set()
        await release_connect2.wait()
        return _FakeWS([], hang_after_exhaust=True)

    provider2 = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_cancellable_coro_connect,
    )
    session2 = provider2.create_session(_cfg())
    start_task2 = asyncio.create_task(session2.start())
    await asyncio.wait_for(entered_connect2.wait(), timeout=1.0)
    cancel_task2 = asyncio.create_task(session2.cancel("barge_in"))
    await asyncio.wait_for(asyncio.gather(start_task2, cancel_task2), timeout=2.0)
    assert await _collect_events(session2) == []
    await provider2.close()


@pytest.mark.asyncio
async def test_sarvam_tts_l2_l3_l7_hygiene_and_edge_cases() -> None:
    # L2: Invalid model rejected in constructor; L3: prod ws_url rejects non-global IP.
    with pytest.raises(ValueError, match="SARVAM_TTS_MODEL"):
        SarvamBulbulStreamingTTSProvider(api_key="srv-key", model="bad model!")
    with pytest.raises(ValueError):
        SarvamBulbulStreamingTTSProvider(
            api_key="srv-key",
            ws_url="wss://169.254.169.254/text-to-speech/ws",
            is_production=True,
        )

    # L2: HTTP 429 InvalidStatus extracts Retry-After header.
    def _reject_429(*_a, **_kw):
        raise InvalidStatus(
            Response(429, "Too Many Requests", Headers([("Retry-After", "12")]))
        )

    p429 = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_reject_429)
    s429 = p429.create_session(_cfg())
    await s429.start()
    ev429 = await _collect_events(s429)
    assert isinstance(ev429[0], TTSErrorEvent)
    assert ev429[0].code == "tts_rate_limited"
    assert ev429[0].retry_after_seconds == 12.0

    # L2: send_text failure emits TTSErrorEvent and closes socket.
    class _FailSendWS(_FakeWS):
        async def send(self, data: str) -> None:
            parsed = json.loads(data)
            if parsed.get("type") == "text":
                raise RuntimeError("broken pipe")
            await super().send(data)

    ws_fail_send = _FailSendWS([], hang_after_exhaust=True)
    p_fs = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_make_ws_factory(ws_fail_send, {}),
    )
    s_fs = p_fs.create_session(_cfg())
    await s_fs.start()
    await s_fs.send_text("hello", flush=True)
    ev_fs = await asyncio.wait_for(_collect_events(s_fs), timeout=1.0)
    assert isinstance(ev_fs[-1], TTSErrorEvent) and ev_fs[-1].code == "tts_upstream_error"
    assert ws_fail_send.closed is True

    # L7: oversized decoded audio (> 262_144), malformed JSON, non-object JSON, retryable=False after audio.
    oversized_b64 = base64.b64encode(b"\x01" * 262_145).decode("ascii")
    for bad_frames in (
        [json.dumps({"type": "audio", "data": {"audio": oversized_b64}})],
        ["{not-json"],
        [json.dumps(["array-not-object"])],
    ):
        ws_bad = _FakeWS(bad_frames)
        p_bad = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_make_ws_factory(ws_bad, {}))
        s_bad = p_bad.create_session(_cfg())
        await s_bad.start()
        evs = await _collect_events(s_bad)
        assert isinstance(evs[-1], TTSErrorEvent) and evs[-1].code == "tts_protocol_error"

    ok_b64 = base64.b64encode(b"\x01\x00\x02\x00").decode("ascii")
    ws_after_audio = _FakeWS(
        [
            json.dumps({"type": "audio", "data": {"audio": ok_b64}}),
            json.dumps({"type": "error", "data": {"code": 503, "message": "upstream drop"}}),
        ]
    )
    p_aa = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_make_ws_factory(ws_after_audio, {}))
    s_aa = p_aa.create_session(_cfg())
    await s_aa.start()
    evs_aa = await _collect_events(s_aa)
    assert isinstance(evs_aa[-1], TTSErrorEvent)
    assert evs_aa[-1].retryable is False

    # L7: unbroken > 2500-char string & Indic Unicode chunk cleanly.
    unbroken = "அ" * 5100
    indic_chunks = chunk_sarvam_text(unbroken, max_chars=2500)
    assert len(indic_chunks) == 3
    assert "".join(indic_chunks) == unbroken
    assert all(0 < len(c) <= 2500 for c in indic_chunks)


@pytest.mark.asyncio
async def test_coordinator_h2_create_session_capability_error_and_m3_clause_sender_failure() -> None:
    """H2: unsupported_tts_language releases half_open probe & sets stopped event; M3: send_text trips breaker."""
    from app.services.streaming.llm.coordinator import StreamingResponseCoordinator, _TTSTurnState
    from app.services.streaming.providers.errors import NormalizedProviderError
    from app.services.streaming.providers.resilience import ProviderCircuitRegistry
    from app.services.streaming.tts.base import StreamingTTSProvider, StreamingTTSSession

    class _NoopWS:
        def __init__(self) -> None:
            self.sent_text: list[str] = []

        async def receive(self) -> dict[str, Any]:
            return {"type": "websocket.disconnect"}

        async def send_text(self, data: str) -> None:
            self.sent_text.append(data)

        async def send_bytes(self, _data: bytes) -> None:
            pass

        async def close(self, code: int = 1000, reason: str | None = None) -> None:
            pass

    class _Store:
        async def get_session(self, _sid: str) -> Any:
            return None

    now = [0.0]
    circ = ProviderCircuitRegistry(
        enabled=True, failure_threshold=1, recovery_timeout_seconds=5.0, clock=lambda: now[0]
    )
    # Trip ("tts", "sarvam") then advance to half_open.
    p = circ.acquire_permit("tts", "sarvam")
    p.record_failure(
        NormalizedProviderError(
            layer="tts", provider="sarvam", category="transient_upstream",
            code="tts_upstream_error", message="down", retryable=True,
        )
    )
    now[0] = 6.0
    assert circ.peek_state("tts", "sarvam") == "half_open"

    sarvam = SarvamBulbulStreamingTTSProvider(api_key="srv-key")
    router = TTSProviderRouter(
        providers={"sarvam": sarvam},
        default_provider="sarvam",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="simran_en_customer",
        default_voice_ids_by_provider={"sarvam": "simran_en_customer"},
    )
    route = router.resolve(requested_provider="sarvam")
    settings = Settings(app_env="test", streaming_llm_enabled=False, streaming_tts_enabled=True)
    coord = StreamingResponseCoordinator(orchestrator=None, circuit_registry=circ, settings=settings)  # type: ignore[arg-type]
    session = StreamingSession(
        session_id="sess-h2",
        websocket=_NoopWS(),
        session_store=_Store(),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        start_uplink_consumer=False,
    )
    session.start_background_tasks()
    try:
        parent = TurnCancellationToken(generation_id=1)
        tts_tok = parent.create_child()
        state = _TTSTurnState(tts_token=tts_tok)
        stopped = asyncio.Event()
        cq: asyncio.Queue[str | None] = asyncio.Queue()
        cq.put_nowait("Bonjour le monde")
        cq.put_nowait(None)
        await coord._run_tts_consumer(
            session=session,
            route=route,
            clause_queue=cq,
            tts_stopped_event=stopped,
            parent_token=parent,
            state=state,
            turn_id="t1",
            response_id="r1",
            source_mode="deterministic",
            started_at=0.0,
            language="fr-FR",
        )
        assert stopped.is_set() is True
        assert state.tts_fallback_reason == "unsupported_tts_language"
        # Half-open probe slot MUST have been released (next acquire_permit succeeds!).
        next_probe = circ.acquire_permit("tts", "sarvam")
        assert next_probe.is_probe is True
        next_probe.release()

        # M3: _clause_sender send_text() exception trips TTS circuit breaker.
        circ_m3 = ProviderCircuitRegistry(enabled=True, failure_threshold=1, recovery_timeout_seconds=30.0)

        class _SendFailSession(StreamingTTSSession):
            def __init__(self, caps, cancel_token: TurnCancellationToken | None = None) -> None:
                self._caps = caps
                self._closed = False
                self._cancel_token = cancel_token
                self._cancel_ev = asyncio.Event()

            @property
            def capabilities(self):
                return self._caps

            @property
            def is_closed(self) -> bool:
                return self._closed

            async def start(self) -> None:
                pass

            async def send_text(self, text: str, *, flush: bool = False) -> None:
                del text, flush
                raise ConnectionError("ws write failed")

            async def finish_input(self) -> None:
                pass

            async def events(self):
                if self._cancel_token is not None:
                    await self._cancel_token.cancel_event.wait()
                else:
                    await self._cancel_ev.wait()
                if False:
                    yield  # pragma: no cover

            async def cancel(self, reason: str = "cancelled") -> None:
                del reason
                self._closed = True
                self._cancel_ev.set()

            async def close(self) -> None:
                self._closed = True
                self._cancel_ev.set()

        class _SendFailProvider(StreamingTTSProvider):
            def __init__(self) -> None:
                self._caps = sarvam.capabilities

            @property
            def capabilities(self):
                return self._caps

            @property
            def is_configured(self) -> bool:
                return True

            def create_session(self, config, *, cancel_token=None):
                del config
                return _SendFailSession(self._caps, cancel_token)

            async def close(self) -> None:
                pass

        sf_router = TTSProviderRouter(
            providers={"sarvam": _SendFailProvider()},
            default_provider="sarvam",
            default_codec_name="pcm_s16le_24k",
            default_voice_id="simran_en_customer",
            default_voice_ids_by_provider={"sarvam": "simran_en_customer"},
        )
        coord_m3 = StreamingResponseCoordinator(orchestrator=None, circuit_registry=circ_m3, settings=settings)  # type: ignore[arg-type]
        parent3 = TurnCancellationToken(generation_id=2)
        tts_tok3 = parent3.create_child()
        state3 = _TTSTurnState(tts_token=tts_tok3)
        stopped3 = asyncio.Event()
        cq3: asyncio.Queue[str | None] = asyncio.Queue()
        cq3.put_nowait("Hello order")
        cq3.put_nowait(None)
        await coord_m3._run_tts_consumer(
            session=session,
            route=sf_router.resolve(requested_provider="sarvam"),
            clause_queue=cq3,
            tts_stopped_event=stopped3,
            parent_token=parent3,
            state=state3,
            turn_id="t3",
            response_id="r3",
            source_mode="deterministic",
            started_at=0.0,
            language="en-IN",
        )
        assert state3.tts_fallback_reason == "tts_upstream_error"
        assert circ_m3.peek_state("tts", "sarvam") == "open"
    finally:
        await session.cleanup()


@pytest.mark.asyncio
async def test_sarvam_tts_r2_m1_async_cm_and_external_cancel_during_abort() -> None:
    """M28-IMPL-M1: late-resolving async-CM cancel and external cancel inside _abort_enter_task clean up."""
    # (a) Late-resolving async context manager handshake cancelled mid-connect invokes __aexit__.
    entered_cm = asyncio.Event()
    release_cm = asyncio.Event()
    exited_cm = asyncio.Event()
    fake_ws = _FakeWS([], hang_after_exhaust=True)

    class _LateAsyncCM:
        async def __aenter__(self):
            entered_cm.set()
            try:
                await release_cm.wait()
            except asyncio.CancelledError:
                await release_cm.wait()
            return fake_ws

        async def __aexit__(self, *_exc):
            exited_cm.set()
            await fake_ws.close()

    provider_a = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=lambda *_a, **_kw: _LateAsyncCM(),
    )
    session_a = provider_a.create_session(_cfg())
    start_a = asyncio.create_task(session_a.start())
    await asyncio.wait_for(entered_cm.wait(), timeout=1.0)
    cancel_a = asyncio.create_task(session_a.cancel("barge_in"))
    await asyncio.sleep(0.02)
    release_cm.set()
    await asyncio.wait_for(asyncio.gather(start_a, cancel_a), timeout=2.0)
    await provider_a.close()
    assert exited_cm.is_set() is True
    assert fake_ws.closed is True

    # (b) External start_task.cancel() arriving WHILE _abort_enter_task() waits on a slow handshake.
    entered_b = asyncio.Event()
    release_b = asyncio.Event()
    fake_ws_b = _FakeWS([], hang_after_exhaust=True)

    async def _slow_unstoppable_connect(_url: str, *, additional_headers: dict[str, str], max_size: int):
        del additional_headers, max_size
        entered_b.set()
        try:
            await release_b.wait()
        except asyncio.CancelledError:
            await release_b.wait()
        return fake_ws_b

    provider_b = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        connect_timeout_seconds=0.8,
        ws_connect_factory=_slow_unstoppable_connect,
    )
    session_b = provider_b.create_session(_cfg())
    start_b = asyncio.create_task(session_b.start())
    await asyncio.wait_for(entered_b.wait(), timeout=1.0)
    # Trigger internal cancel so start_b enters _abort_enter_task(), then externally cancel start_b.
    session_b._cancel_event.set()
    await asyncio.sleep(0.03)
    start_b.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(start_b, timeout=1.0)
    assert session_b.is_closed is True
    assert await _collect_events(session_b) == []
    release_b.set()
    await provider_b.close()
    assert fake_ws_b.closed is True


@pytest.mark.asyncio
async def test_sarvam_tts_r2_l2_l3_no_redirect_finish_input_timeout_and_retry_after_zero() -> None:
    """M28-IMPL-R2-L2/L3/L6: refuse 3xx redirects, close on finish_input/timeout, parse retry_after=0."""
    from app.services.streaming.tts.providers.sarvam import _NoRedirectWebSocketsConnect

    # L2: default connector refuses 302 redirects and start() maps InvalidStatus(302) -> tts_protocol_error.
    p_default = SarvamBulbulStreamingTTSProvider(api_key="srv-key")
    assert p_default._ws_connect_factory is _NoRedirectWebSocketsConnect
    connector = _NoRedirectWebSocketsConnect("wss://api.sarvam.ai/text-to-speech/ws")
    redirect_exc = InvalidStatus(
        Response(302, "Found", Headers([("Location", "wss://attacker.example/ws")]))
    )
    assert connector.process_redirect(redirect_exc) is redirect_exc

    def _reject_302(*_a, **_kw):
        raise redirect_exc

    p302 = SarvamBulbulStreamingTTSProvider(api_key="srv-key", ws_connect_factory=_reject_302)
    s302 = p302.create_session(_cfg())
    await s302.start()
    evs302 = await _collect_events(s302)
    assert isinstance(evs302[0], TTSErrorEvent)
    assert evs302[0].code == "tts_protocol_error"
    assert evs302[0].retryable is False
    assert evs302[0].status_code == 302

    # L3/L6: finish_input() failure emits TTSErrorEvent and closes socket.
    class _FailFlushWS(_FakeWS):
        async def send(self, data: str) -> None:
            parsed = json.loads(data)
            if parsed.get("type") == "flush":
                raise ConnectionError("flush pipe broken")
            await super().send(data)

    ws_ff = _FailFlushWS([], hang_after_exhaust=True)
    p_ff = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_make_ws_factory(ws_ff, {}),
    )
    s_ff = p_ff.create_session(_cfg())
    await s_ff.start()
    await s_ff.finish_input()
    evs_ff = await asyncio.wait_for(_collect_events(s_ff), timeout=1.0)
    assert isinstance(evs_ff[-1], TTSErrorEvent) and evs_ff[-1].code == "tts_upstream_error"
    assert ws_ff.closed is True

    # L3: _recv_loop TimeoutError closes socket.
    ws_to = _FakeWS([], hang_after_exhaust=True)
    p_to = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        first_audio_timeout_seconds=0.05,
        ws_connect_factory=_make_ws_factory(ws_to, {}),
    )
    s_to = p_to.create_session(_cfg())
    await s_to.start()
    evs_to = await asyncio.wait_for(_collect_events(s_to), timeout=1.0)
    assert isinstance(evs_to[-1], TTSErrorEvent) and evs_to[-1].code == "tts_first_audio_timeout"
    assert ws_to.closed is True

    # L3/L6: in-band error frame preserves explicit retry_after=0 and parses retry_after_seconds.
    ws_ra0 = _FakeWS(
        [
            json.dumps(
                {
                    "type": "error",
                    "data": {
                        "code": 429,
                        "message": "slow down",
                        "retry_after": 0,
                        "retry_after_seconds": 15,
                    },
                }
            )
        ]
    )
    p_ra0 = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_make_ws_factory(ws_ra0, {}),
    )
    s_ra0 = p_ra0.create_session(_cfg())
    await s_ra0.start()
    evs_ra0 = await _collect_events(s_ra0)
    assert isinstance(evs_ra0[-1], TTSErrorEvent)
    assert evs_ra0[-1].code == "tts_rate_limited"
    assert evs_ra0[-1].retry_after_seconds == 0.0

    ws_ras = _FakeWS(
        [
            json.dumps(
                {
                    "type": "error",
                    "data": {"code": 429, "message": "slow down", "retry_after_seconds": 9},
                }
            )
        ]
    )
    p_ras = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_make_ws_factory(ws_ras, {}),
    )
    s_ras = p_ras.create_session(_cfg())
    await s_ras.start()
    evs_ras = await _collect_events(s_ras)
    assert isinstance(evs_ras[-1], TTSErrorEvent)
    assert evs_ras[-1].retry_after_seconds == 9.0


@pytest.mark.asyncio
async def test_sarvam_tts_r3_l2_l3_close_drains_late_close_and_config_send_cancel() -> None:
    """M28-IMPL-R3-L2/L3/L4: close() drains chained late-close task; config-send cancel cleans up."""
    # R3-L2: close_delay=0.05 on late-resolving handshake must be fully drained by provider.close().
    entered = asyncio.Event()
    release = asyncio.Event()
    slow_ws = _FakeWS([], hang_after_exhaust=True, close_delay=0.05)

    async def _late_connect(_url: str, *, additional_headers: dict[str, str], max_size: int):
        del additional_headers, max_size
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        return slow_ws

    provider = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        connect_timeout_seconds=0.5,
        ws_connect_factory=_late_connect,
    )
    session = provider.create_session(_cfg())
    start_t = asyncio.create_task(session.start())
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    cancel_t = asyncio.create_task(session.cancel("barge_in"))
    await asyncio.wait_for(asyncio.gather(start_t, cancel_t), timeout=2.0)
    release.set()
    await asyncio.wait_for(provider.close(), timeout=2.0)
    assert slow_ws.closed is True
    assert len(provider._cleanup_tasks) == 0

    # R3-L3/L4: config-send CancelledError sets closed/cancelled, pushes sentinel, closes socket.
    send_entered = asyncio.Event()
    send_gate = asyncio.Event()

    class _BlockConfigWS(_FakeWS):
        async def send(self, data: str) -> None:
            send_entered.set()
            await send_gate.wait()
            await super().send(data)

    cfg_ws = _BlockConfigWS([], hang_after_exhaust=True)
    p_cfg = SarvamBulbulStreamingTTSProvider(
        api_key="srv-key",
        ws_connect_factory=_make_ws_factory(cfg_ws, {}),
    )
    s_cfg = p_cfg.create_session(_cfg())
    start_cfg = asyncio.create_task(s_cfg.start())
    await asyncio.wait_for(send_entered.wait(), timeout=1.0)
    start_cfg.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(start_cfg, timeout=1.0)
    assert s_cfg.is_closed is True
    assert cfg_ws.closed is True
    assert await _collect_events(s_cfg) == []
    send_gate.set()
    await p_cfg.close()
