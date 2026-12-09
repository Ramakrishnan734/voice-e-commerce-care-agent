"""Unit and optional live integration tests for the Whisper STT pipeline."""

import io
import wave

import httpx
import pytest

from app.core.config import Settings
from app.services.stt import (
    AudioValidationError,
    AudioValidator,
    GroqWhisperSTTService,
    STTProviderError,
    STTService,
    create_stt_service,
)

_DUMMY_AUDIO = b"RIFF" + (b"\x00" * 2048)


def _make_wav_bytes(duration_seconds: float = 0.25, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * int(duration_seconds * sample_rate))
    return buf.getvalue()


def test_audio_validator_accepts_valid_mime_types_and_codec_params() -> None:
    validator = AudioValidator(min_bytes=1024, max_bytes=10 * 1024 * 1024)

    webm = validator.validate(_DUMMY_AUDIO, "mic recording.webm", "audio/webm;codecs=opus")
    assert webm.content_type == "audio/webm"
    assert webm.filename == "mic_recording.webm"
    assert webm.size_bytes == len(_DUMMY_AUDIO)

    wav = validator.validate(_DUMMY_AUDIO, "clip.wav", "audio/x-wav")
    assert wav.content_type == "audio/wav"
    assert wav.filename == "clip.wav"

    ogg = validator.validate(_DUMMY_AUDIO, "voice.ogg", "audio/ogg; codecs=opus")
    assert ogg.content_type == "audio/ogg"

    octet_mp3 = validator.validate(_DUMMY_AUDIO, "sample.mp3", "application/octet-stream")
    assert octet_mp3.content_type == "audio/mpeg"
    assert octet_mp3.filename == "sample.mp3"


def test_audio_validator_rejects_empty_small_large_and_invalid_mime() -> None:
    validator = AudioValidator(min_bytes=1024, max_bytes=4096)

    with pytest.raises(AudioValidationError) as exc_empty:
        validator.validate(b"", "empty.webm", "audio/webm")
    assert exc_empty.value.code == "empty_audio"

    with pytest.raises(AudioValidationError) as exc_small:
        validator.validate(b"x" * 512, "tiny.webm", "audio/webm")
    assert exc_small.value.code == "audio_too_small"

    with pytest.raises(AudioValidationError) as exc_large:
        validator.validate(b"x" * 5000, "huge.webm", "audio/webm")
    assert exc_large.value.code == "audio_too_large"

    with pytest.raises(AudioValidationError) as exc_mime:
        validator.validate(_DUMMY_AUDIO, "notes.txt", "text/plain")
    assert exc_mime.value.code == "unsupported_mime_type"


@pytest.mark.asyncio
async def test_groq_whisper_transcribe_success_and_request_shape() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = request.content.decode("latin-1", errors="ignore")
        return httpx.Response(
            200,
            json={
                "text": "Where is my order ORD-1002?",
                "language": "english",
                "duration": 2.4,
                "segments": [
                    {
                        "start": 0.0,
                        "end": 2.4,
                        "avg_logprob": -0.22,
                        "no_speech_prob": 0.04,
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = GroqWhisperSTTService(
            api_key="test-groq-key",
            http_client=client,
        )
        result = await service.transcribe(
            _DUMMY_AUDIO,
            filename="query.webm",
            content_type="audio/webm;codecs=opus",
        )

    assert captured["url"] == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert captured["auth"] == "Bearer test-groq-key"
    assert "whisper-large-v3-turbo" in str(captured["body"])
    assert "verbose_json" in str(captured["body"])
    assert result.is_valid is True
    assert result.text == "Where is my order ORD-1002?"
    assert result.failure_reason is None
    assert result.avg_logprob == -0.22
    assert result.no_speech_prob == 0.04
    assert result.duration_seconds == 2.4
    assert result.latency_ms >= 0.0


@pytest.mark.asyncio
async def test_groq_whisper_preserves_real_thank_you_when_speech_confident() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "text": "Thank you.",
                "language": "english",
                "duration": 1.1,
                "segments": [{"start": 0.0, "end": 1.1, "avg_logprob": -0.18, "no_speech_prob": 0.05}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = GroqWhisperSTTService(api_key="test-groq-key", http_client=client)
        result = await service.transcribe(_DUMMY_AUDIO, "bye.webm", "audio/webm")

    assert result.is_valid is True
    assert result.text == "Thank you."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "expected_reason"),
    [
        (
            {"text": "...", "segments": [{"avg_logprob": -0.3, "no_speech_prob": 0.1}]},
            "empty_transcript",
        ),
        (
            {"text": "Thank you.", "segments": [{"avg_logprob": -0.4, "no_speech_prob": 0.65}]},
            "hallucination_filtered",
        ),
        (
            {"text": "hello there", "segments": [{"avg_logprob": -0.3, "no_speech_prob": 0.90}]},
            "silence_detected",
        ),
        (
            {"text": "garbled noise", "segments": [{"avg_logprob": -1.85, "no_speech_prob": 0.15}]},
            "low_confidence",
        ),
    ],
)
async def test_groq_whisper_filters_empty_silence_low_confidence_and_hallucination(
    payload: dict, expected_reason: str
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = GroqWhisperSTTService(api_key="test-groq-key", http_client=client)
        result = await service.transcribe(_DUMMY_AUDIO, "clip.webm", "audio/webm")

    assert result.is_valid is False
    assert result.text == ""
    assert result.failure_reason == expected_reason
    assert result.retry_prompt is not None


@pytest.mark.asyncio
async def test_groq_whisper_provider_error_handling() -> None:
    unconfigured = GroqWhisperSTTService(api_key=None)
    with pytest.raises(STTProviderError) as exc_cfg:
        await unconfigured.transcribe(_DUMMY_AUDIO, "clip.webm", "audio/webm")
    assert exc_cfg.value.code == "stt_not_configured"
    assert exc_cfg.value.retryable is False

    cases = [
        (httpx.Response(429, json={"error": "rate_limit"}), "stt_rate_limited", True),
        (httpx.Response(503, json={"error": "unavailable"}), "stt_upstream_error", True),
        (httpx.Response(401, json={"error": "unauthorized"}), "stt_auth_error", False),
        (httpx.Response(200, text="not-json"), "stt_invalid_response", True),
    ]
    for resp, expected_code, expected_retryable in cases:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req, r=resp: r)
        ) as client:
            service = GroqWhisperSTTService(api_key="test-key", http_client=client)
            with pytest.raises(STTProviderError) as exc_err:
                await service.transcribe(_DUMMY_AUDIO, "clip.webm", "audio/webm")
            assert exc_err.value.code == expected_code
            assert exc_err.value.retryable is expected_retryable

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        service = GroqWhisperSTTService(api_key="test-key", http_client=client)
        with pytest.raises(STTProviderError) as exc_to:
            await service.transcribe(_DUMMY_AUDIO, "clip.webm", "audio/webm")
        assert exc_to.value.code == "stt_timeout"
        assert exc_to.value.retryable is True


def test_create_stt_service_factory() -> None:
    settings = Settings(stt_provider="groq", groq_api_key="test-key")
    service = create_stt_service(settings)
    assert isinstance(service, STTService)
    assert isinstance(service, GroqWhisperSTTService)

    bad_settings = Settings(stt_provider="unknown_provider")
    with pytest.raises(ValueError, match="Unsupported STT_PROVIDER"):
        create_stt_service(bad_settings)


@pytest.mark.skipif(
    not Settings().groq_api_key or Settings().groq_api_key == "your_groq_api_key_here",
    reason="GROQ_API_KEY not configured for live Whisper STT test",
)
@pytest.mark.asyncio
async def test_groq_whisper_live_smoke() -> None:
    service = create_stt_service(Settings())
    wav_bytes = _make_wav_bytes(duration_seconds=0.3)
    result = await service.transcribe(wav_bytes, filename="silence.wav", content_type="audio/wav")
    assert result.latency_ms > 0.0
    assert isinstance(result.is_valid, bool)
