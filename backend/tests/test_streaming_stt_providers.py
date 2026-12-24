"""Unit tests (mocked transports) and gated live smoke tests for streaming STT providers."""

import asyncio
import base64
import io
import json
from typing import Any, Optional
import wave

import httpx
import pytest

from app.core.config import Settings
from app.core.live_provider_gate import require_live_provider
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.stt.base import STTSessionConfig, pcm16_to_wav_bytes
from app.services.streaming.stt.events import (
    STTErrorEvent,
    STTFinalTranscriptEvent,
    STTPartialTranscriptEvent,
    STTSessionEndedEvent,
    STTSessionStartedEvent,
)
from app.services.streaming.stt.providers.groq_whisper import GroqWhisperBatchSTTProvider
from app.services.streaming.stt.providers.sarvam import (
    SARVAM_MAX_FRAME_BYTES,
    SarvamSaarasStreamingProvider,
)
from app.services.stt.groq_whisper import GroqWhisperSTTService


class _FakeSarvamWS:
    """Deterministic fake async WebSocket matching websockets client contract."""

    def __init__(self, script: Optional[list[Any]] = None) -> None:
        self.sent_json: list[dict[str, Any]] = []
        self.closed = False
        self._incoming: asyncio.Queue[Any] = asyncio.Queue()
        for item in script or []:
            self._incoming.put_nowait(item)

    async def push(self, item: Any) -> None:
        await self._incoming.put(item)

    async def send(self, data: str) -> None:
        self.sent_json.append(json.loads(data))

    async def close(self) -> None:
        self.closed = True
        await self._incoming.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, str) else json.dumps(item)


def _cfg(turn_id: str = "turn-001", generation_id: int = 0) -> STTSessionConfig:
    return STTSessionConfig(
        session_id="sess-stt-1",
        turn_id=turn_id,
        generation_id=generation_id,
        sample_rate=16000,
        channels=1,
        encoding="pcm_s16le",
    )


def test_capabilities_honesty_and_pcm16_to_wav_bytes() -> None:
    sarvam_fast = SarvamSaarasStreamingProvider(api_key="srv-key", stream_type="fast")
    assert sarvam_fast.capabilities.tier == "streaming"
    assert sarvam_fast.capabilities.supports_streaming_input is True
    assert sarvam_fast.capabilities.supports_partial_transcripts is True
    assert sarvam_fast.capabilities.supports_language_detection is True
    assert sarvam_fast.capabilities.requires_endpoint_signal is True

    sarvam_sim = SarvamSaarasStreamingProvider(
        api_key="srv-key", stream_type="simulated", endpointing="vad"
    )
    assert sarvam_sim.capabilities.supports_partial_transcripts is False
    assert sarvam_sim.capabilities.requires_endpoint_signal is False

    groq_svc = GroqWhisperSTTService(api_key="gsk-key")
    groq_adapter = GroqWhisperBatchSTTProvider(groq_service=groq_svc)
    assert groq_adapter.capabilities.tier == "batch"
    assert groq_adapter.capabilities.supports_streaming_input is False
    assert groq_adapter.capabilities.supports_partial_transcripts is False
    assert groq_adapter.capabilities.supports_final_transcript is True

    # Valid WAV wrapping
    pcm = b"\x01\x00" * 160
    wav_bytes = pcm16_to_wav_bytes(pcm, sample_rate=16000, channels=1)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.readframes(160) == pcm

    with pytest.raises(ValueError, match="even"):
        pcm16_to_wav_bytes(b"\x01\x02\x03")


@pytest.mark.asyncio
async def test_sarvam_streaming_auth_header_chunking_partials_final_and_dedup() -> None:
    captured_connect: dict[str, Any] = {}
    fake_ws = _FakeSarvamWS()

    async def fake_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
        captured_connect["url"] = url
        captured_connect["headers"] = additional_headers
        captured_connect["open_timeout"] = open_timeout
        return fake_ws

    secret_key = "srv-super-secret-header-key"
    provider = SarvamSaarasStreamingProvider(
        api_key=secret_key,
        model="saaras:v4",
        language="auto",
        mode="codemix",
        stream_type="fast",
        endpointing="manual",
        ws_connect_factory=fake_connect,
    )
    session = provider.create_session(_cfg())
    await session.start()

    # API key MUST be in header only, never in URL query string
    assert secret_key not in captured_connect["url"]
    assert "wss://api.sarvam.ai/speech-to-text-realtime/ws?" in captured_connect["url"]
    assert "model=saaras%3Av4" in captured_connect["url"]
    assert "encoding=linear16" in captured_connect["url"]
    assert captured_connect["headers"]["Api-Subscription-Key"] == secret_key

    # Forward >16_000 bytes -> sliced into <=16_000 even chunks after speech_start
    big_pcm = b"\x02\x00" * 10_000  # 20_000 bytes
    await session.send_audio(big_pcm, is_eos=True)
    events_sent = [m["event"] for m in fake_ws.sent_json]
    assert events_sent == ["speech_start", "audio_input", "audio_input", "speech_end"]
    c1 = base64.b64decode(fake_ws.sent_json[1]["audio"])
    c2 = base64.b64decode(fake_ws.sent_json[2]["audio"])
    assert len(c1) == SARVAM_MAX_FRAME_BYTES
    assert len(c2) == 4_000
    assert c1 + c2 == big_pcm

    # Push session.begin, partial (with phone/OTP to verify sanitization), duplicate finals, end
    await fake_ws.push({"event": "session.begin", "request_id": "req-sarvam-1"})
    await fake_ws.push(
        {
            "event": "transcript.partial",
            "text": "My otp is 042918 phone 9876543210",
            "language": "ta-IN",
            "utterance_idx": 0,
        }
    )
    await fake_ws.push(
        {
            "event": "transcript.final",
            "text": "En order ORD-1002 enga irukku? Call 9876543210",
            "language": "ta-IN",
            "language_confidence": 0.94,
            "start_s": 0.1,
            "end_s": 1.6,
            "utterance_idx": 0,
        }
    )
    # Duplicate utterance_idx=0 MUST be ignored
    await fake_ws.push(
        {
            "event": "transcript.final",
            "text": "DUPLICATE FINAL SHOULD NOT APPEAR",
            "utterance_idx": 0,
        }
    )
    await fake_ws.push({"event": "session.end", "audio_duration_s": 1.6})

    received = [ev async for ev in session.events()]
    await session.close()

    assert isinstance(received[0], STTSessionStartedEvent)
    assert received[0].provider_request_id == "req-sarvam-1"

    assert isinstance(received[1], STTPartialTranscriptEvent)
    assert "042918" not in received[1].text
    assert "9876543210" not in received[1].text
    assert "[REDACTED_OTP]" in received[1].text
    assert "******3210" in received[1].text

    finals = [ev for ev in received if isinstance(ev, STTFinalTranscriptEvent)]
    assert len(finals) == 1
    assert finals[0].is_valid is True
    assert finals[0].duration_seconds == 1.5
    assert "9876543210" not in finals[0].text
    assert "******3210" in finals[0].text

    assert isinstance(received[-1], STTSessionEndedEvent)
    assert received[-1].audio_duration_s == 1.6
    assert fake_ws.closed is True


@pytest.mark.asyncio
async def test_sarvam_errors_malformed_timeouts_disconnect_and_cancel() -> None:
    # 1. Connect timeout
    async def slow_connect(*_args, **_kwargs):
        await asyncio.sleep(5)

    p_timeout = SarvamSaarasStreamingProvider(
        api_key="srv-key",
        connect_timeout_seconds=0.05,
        ws_connect_factory=slow_connect,
    )
    s_to = p_timeout.create_session(_cfg())
    await s_to.start()
    evs_to = [ev async for ev in s_to.events()]
    assert any(isinstance(e, STTErrorEvent) and e.code == "stt_connect_timeout" for e in evs_to)

    # 2. Malformed JSON, malformed final transcript text
    ws_bad = _FakeSarvamWS(
        [
            "{not-json",
            {"event": "transcript.final", "text": 12345, "utterance_idx": 0},
        ]
    )

    async def connect_bad(*_a, **_kw):
        return ws_bad

    p_bad = SarvamSaarasStreamingProvider(api_key="srv-key", ws_connect_factory=connect_bad)
    s_bad = p_bad.create_session(_cfg())
    await s_bad.start()
    evs_bad = [ev async for ev in s_bad.events()]
    codes = [e.code for e in evs_bad if isinstance(e, STTErrorEvent)]
    assert "stt_invalid_response" in codes
    assert "stt_malformed_transcript" in codes
    await s_bad.close()

    # 3. Post-finish_input finalization timeout
    ws_hang = _FakeSarvamWS()

    async def connect_hang(*_a, **_kw):
        return ws_hang

    p_hang = SarvamSaarasStreamingProvider(
        api_key="srv-key", final_timeout_seconds=0.08, ws_connect_factory=connect_hang
    )
    s_hang = p_hang.create_session(_cfg())
    await s_hang.start()
    await s_hang.send_audio(b"\x01\x00" * 100, is_eos=True)
    evs_hang = [ev async for ev in s_hang.events()]
    assert any(isinstance(e, STTErrorEvent) and e.code == "stt_timeout" for e in evs_hang)
    assert ws_hang.closed is True

    # 4. Unexpected network disconnect mid-stream
    ws_drop = _FakeSarvamWS([RuntimeError("socket reset")])

    async def connect_drop(*_a, **_kw):
        return ws_drop

    p_drop = SarvamSaarasStreamingProvider(api_key="srv-key", ws_connect_factory=connect_drop)
    s_drop = p_drop.create_session(_cfg())
    await s_drop.start()
    evs_drop = [ev async for ev in s_drop.events()]
    assert any(isinstance(e, STTErrorEvent) and e.code == "stt_network_error" for e in evs_drop)
    await s_drop.close()

    # 5. Cancellation suppresses late events and closes socket
    ws_cancel = _FakeSarvamWS()

    async def connect_cancel(*_a, **_kw):
        return ws_cancel

    token = TurnCancellationToken(generation_id=1)
    p_cancel = SarvamSaarasStreamingProvider(api_key="srv-key", ws_connect_factory=connect_cancel)
    s_cancel = p_cancel.create_session(_cfg(generation_id=1), cancel_token=token)
    await s_cancel.start()
    await s_cancel.send_audio(b"\x01\x00" * 160)
    await s_cancel.cancel("barge_in")
    await ws_cancel.push({"event": "transcript.final", "text": "LATE TRANSCRIPT", "utterance_idx": 0})
    evs_cancel = [ev async for ev in s_cancel.events()]
    assert evs_cancel == []
    assert ws_cancel.closed is True


@pytest.mark.asyncio
async def test_groq_batch_adapter_buffers_emits_no_partials_caps_and_cancels() -> None:
    calls = 0

    def ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert "audio/wav" in request.content.decode("latin-1", errors="ignore")
        return httpx.Response(
            200,
            json={
                "text": "Track order ORD-1002",
                "language": "english",
                "duration": 0.5,
                "segments": [{"start": 0.0, "end": 0.5, "avg_logprob": -0.1, "no_speech_prob": 0.01}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        groq_svc = GroqWhisperSTTService(api_key="gsk-test", http_client=client)
        adapter = GroqWhisperBatchSTTProvider(groq_service=groq_svc, max_utterance_bytes=4096)
        sess = adapter.create_session(_cfg())
        await sess.start()
        # Push two chunks totaling > 4096 bytes -> capped cleanly with warning event
        await sess.send_audio(b"\x01\x00" * 1500)  # 3000 B
        await sess.send_audio(b"\x02\x00" * 1000, is_eos=True)  # 2000 B -> cap at 4096 B
        events = [ev async for ev in sess.events()]
        await sess.close()

    assert calls == 1
    assert not any(isinstance(e, STTPartialTranscriptEvent) for e in events)
    assert any(isinstance(e, STTErrorEvent) and e.code == "stt_buffer_limit_reached" for e in events)
    finals = [e for e in events if isinstance(e, STTFinalTranscriptEvent)]
    assert len(finals) == 1
    assert finals[0].is_valid is True
    assert finals[0].text == "Track order ORD-1002"
    assert isinstance(events[-1], STTSessionEndedEvent)

    # Error mapping (429 rate limited)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(429, json={"error": "rate"}))
    ) as client_err:
        groq_err = GroqWhisperSTTService(api_key="gsk-test", http_client=client_err)
        sess_err = GroqWhisperBatchSTTProvider(groq_service=groq_err).create_session(_cfg())
        await sess_err.start()
        await sess_err.send_audio(b"\x01\x00" * 800, is_eos=True)
        evs_err = [ev async for ev in sess_err.events()]
        await sess_err.close()
    assert any(isinstance(e, STTErrorEvent) and e.code == "stt_rate_limited" for e in evs_err)

    # Cancellation mid-HTTP call suppresses late result
    started_evt = asyncio.Event()

    async def slow_handler(_request: httpx.Request) -> httpx.Response:
        started_evt.set()
        await asyncio.sleep(5)
        return httpx.Response(200, json={"text": "STALE", "segments": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(slow_handler)) as client_slow:
        groq_slow = GroqWhisperSTTService(api_key="gsk-test", http_client=client_slow)
        sess_cancel = GroqWhisperBatchSTTProvider(groq_service=groq_slow).create_session(_cfg())
        await sess_cancel.start()
        await sess_cancel.send_audio(b"\x01\x00" * 800, is_eos=True)
        await asyncio.wait_for(started_evt.wait(), timeout=1.0)
        await sess_cancel.cancel("user_stop")
        evs_cancel = [ev async for ev in sess_cancel.events()]
    assert not any(isinstance(e, STTFinalTranscriptEvent) for e in evs_cancel)


@pytest.mark.asyncio
async def test_sarvam_realtime_stt_live_smoke() -> None:
    require_live_provider(provider_name="sarvam", api_key_env_var="SARVAM_API_KEY")
    settings = Settings()
    provider = SarvamSaarasStreamingProvider(
        api_key=settings.sarvam_api_key,
        ws_url=settings.sarvam_stt_ws_url,
        model=settings.sarvam_stt_model,
        language=settings.sarvam_stt_language,
        mode=settings.sarvam_stt_mode,
        stream_type=settings.sarvam_stt_stream_type,
        endpointing=settings.sarvam_stt_endpointing,
    )
    sess = provider.create_session(_cfg())
    await sess.start()
    await sess.send_audio(b"\x00\x00" * 4800, is_eos=True)
    events = [ev async for ev in sess.events()]
    await sess.close()
    assert any(isinstance(e, (STTSessionStartedEvent, STTFinalTranscriptEvent)) for e in events)


@pytest.mark.asyncio
async def test_groq_batch_streaming_adapter_live_smoke() -> None:
    require_live_provider(provider_name="groq", api_key_env_var="GROQ_API_KEY")
    settings = Settings()
    groq_svc = GroqWhisperSTTService(
        api_key=settings.groq_api_key,
        model=settings.groq_whisper_model,
        base_url=settings.groq_api_base_url,
        language=settings.stt_language,
        timeout_seconds=settings.stt_timeout_seconds,
    )
    sess = GroqWhisperBatchSTTProvider(groq_service=groq_svc).create_session(_cfg())
    await sess.start()
    await sess.send_audio(b"\x00\x00" * 4800, is_eos=True)
    events = [ev async for ev in sess.events()]
    await sess.close()
    assert any(isinstance(e, STTFinalTranscriptEvent) for e in events)
