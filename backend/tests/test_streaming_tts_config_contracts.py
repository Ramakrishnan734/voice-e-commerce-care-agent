"""Unit tests for M24 TTS config bounds, strict booleans, contracts, L8, and child tokens."""

import asyncio
from dataclasses import FrozenInstanceError
import json

import httpx
from pydantic import ValidationError
import pytest

from app.core.config import Settings
from app.core.logging import sanitize_log_payload
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.events import StreamingLLMError
from app.services.streaming.llm.groq_streamer import GroqResponseStreamer
from app.services.streaming.llm.grounding import (
    GroundedStreamRequest,
    GroundingContext,
    VisibleTextDetector,
)
from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
)
from app.services.streaming.tts.events import (
    TTSAlignmentEvent,
    TTSAudioChunkEvent,
    TTSCapabilities,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSSessionStartedEvent,
    TTSVoiceValidationError,
    validate_voice_id,
)


def test_default_tts_settings_fail_safe(monkeypatch) -> None:
    for var in (
        "STREAMING_TTS_ENABLED",
        "STREAMING_LLM_ENABLED",
        "TTS_EMIT_ALIGNMENT",
        "TTS_PROVIDER",
        "TTS_OUTPUT_CODEC",
    ):
        monkeypatch.delenv(var, raising=False)
    cfg = Settings(app_env="test")
    assert cfg.streaming_tts_enabled is False
    assert cfg.streaming_llm_enabled is False
    assert cfg.tts_emit_alignment is False
    assert cfg.tts_provider == "elevenlabs"
    assert cfg.tts_output_codec == "pcm_s16le_24k"
    assert cfg.tts_connect_timeout_seconds == 2.0
    assert cfg.tts_first_audio_timeout_seconds == 3.0
    assert cfg.tts_stream_timeout_seconds == 15.0
    assert cfg.tts_backpressure_timeout_seconds == 3.0
    assert cfg.tts_goodbye_drain_timeout_seconds == 5.0
    assert cfg.tts_downlink_chunk_ms == 40
    assert cfg.tts_first_clause_min_chars == 24
    assert cfg.tts_subsequent_clause_min_chars == 48
    assert cfg.tts_min_sentence_chars == 12
    assert cfg.tts_max_clause_chars == 180
    assert cfg.tts_buffer_max_delay_ms == 400
    assert cfg.tts_max_total_chars == 1500
    cfg.validate_security_config()


@pytest.mark.parametrize(
    "field_name",
    ["streaming_tts_enabled", "streaming_llm_enabled", "tts_emit_alignment"],
)
@pytest.mark.parametrize("bad_value", ["yes", "no", "1", "0", "on", "off", 1, 0])
def test_strict_bool_switches_reject_ambiguous_values(field_name: str, bad_value) -> None:
    with pytest.raises(ValidationError):
        Settings(app_env="test", **{field_name: bad_value})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_voice_id",
    [
        "",
        "voice/with/slash",
        "voice?api_key=123",
        "../evil",
        "voice id",
        "a" * 65,
        "voice;drop",
        123,
    ],
)
def test_voice_id_validation_blocks_injection(bad_voice_id) -> None:
    with pytest.raises(TTSVoiceValidationError) as exc_info:
        validate_voice_id(bad_voice_id)
    assert exc_info.value.code == "invalid_tts_voice_id"
    if isinstance(bad_voice_id, str):
        with pytest.raises(RuntimeError, match="ELEVENLABS_VOICE_ID"):
            Settings(app_env="test", elevenlabs_voice_id=bad_voice_id).validate_security_config()


def test_tts_config_bounds_and_cross_field_validation() -> None:
    invalid_cases = [
        ({"tts_provider": "unknown"}, "TTS_PROVIDER"),
        ({"tts_output_codec": "opus"}, "TTS_OUTPUT_CODEC"),
        ({"tts_stream_timeout_seconds": 0.0}, "TTS_STREAM_TIMEOUT_SECONDS"),
        ({"tts_stream_timeout_seconds": 61.0}, "TTS_STREAM_TIMEOUT_SECONDS"),
        ({"tts_stream_timeout_seconds": float("nan")}, "TTS_STREAM_TIMEOUT_SECONDS"),
        ({"tts_connect_timeout_seconds": 20.0}, "TTS_CONNECT_TIMEOUT_SECONDS"),
        ({"tts_first_audio_timeout_seconds": 20.0}, "TTS_FIRST_AUDIO_TIMEOUT_SECONDS"),
        ({"tts_backpressure_timeout_seconds": 0.0}, "TTS_BACKPRESSURE_TIMEOUT_SECONDS"),
        ({"tts_goodbye_drain_timeout_seconds": 20.0}, "TTS_GOODBYE_DRAIN_TIMEOUT_SECONDS"),
        ({"tts_downlink_chunk_ms": 10}, "TTS_DOWNLINK_CHUNK_MS"),
        ({"tts_downlink_chunk_ms": 250}, "TTS_DOWNLINK_CHUNK_MS"),
        (
            {"tts_output_codec": "pcm_s16le_24k", "tts_downlink_chunk_ms": 200, "ws_max_binary_payload_bytes": 1024},
            "WS_MAX_BINARY_PAYLOAD_BYTES",
        ),
        ({"tts_min_sentence_chars": 2}, "TTS_MIN_SENTENCE_CHARS"),
        ({"tts_first_clause_min_chars": 4}, "TTS_FIRST_CLAUSE_MIN_CHARS"),
        ({"tts_subsequent_clause_min_chars": 10}, "TTS_SUBSEQUENT_CLAUSE_MIN_CHARS"),
        ({"tts_max_clause_chars": 50}, "TTS_MAX_CLAUSE_CHARS"),
        ({"tts_buffer_max_delay_ms": 50}, "TTS_BUFFER_MAX_DELAY_MS"),
        ({"tts_max_total_chars": 64}, "TTS_MAX_TOTAL_CHARS"),
        (
            {"tts_min_sentence_chars": 40, "tts_first_clause_min_chars": 24},
            "TTS clause bounds",
        ),
        (
            {"tts_first_clause_min_chars": 60, "tts_subsequent_clause_min_chars": 48},
            "TTS clause bounds",
        ),
        (
            {"tts_max_clause_chars": 300, "tts_max_total_chars": 200},
            "TTS clause bounds",
        ),
    ]
    for kwargs, pattern in invalid_cases:
        with pytest.raises(RuntimeError, match=pattern):
            Settings(app_env="test", **kwargs).validate_security_config()

    # MP3 codec ignores PCM byte derivation check
    Settings(
        app_env="test",
        tts_output_codec="mp3",
        tts_downlink_chunk_ms=200,
        ws_max_binary_payload_bytes=1024,
    ).validate_security_config()


def test_logging_redacts_provider_header_keys() -> None:
    payload = {
        "xi-api-key": "el-secret-1",
        "xi_api_key": "el-secret-2",
        "api-subscription-key": "srv-secret-3",
        "ok": "hello",
    }
    redacted = sanitize_log_payload(payload)
    assert redacted["xi-api-key"] == "[REDACTED]"
    assert redacted["xi_api_key"] == "[REDACTED]"
    assert redacted["api-subscription-key"] == "[REDACTED]"
    assert redacted["ok"] == "hello"


def test_tts_events_immutable_and_capabilities_safe() -> None:
    caps = TTSCapabilities(
        provider_name="elevenlabs",
        model_name="eleven_flash_v2_5",
        supports_streaming_input=True,
        supports_streaming_output=True,
        supports_alignment=True,
        supports_server_cancel=False,
        supported_codecs=(CODEC_PCM_S16LE_24K, CODEC_PCM_S16LE_16K, CODEC_MP3),
        supported_sample_rates=(24000, 16000, 44100),
        max_chars_per_message=500,
    )
    meta = caps.to_dict()
    assert meta["supported_codecs"] == ["pcm_s16le_24k", "pcm_s16le_16k", "mp3"]
    assert "api_key" not in json.dumps(meta)

    started = TTSSessionStartedEvent("elevenlabs", "eleven_flash_v2_5", CODEC_PCM_S16LE_24K, 24000, "EXAVITQu4vr4xnSDxMaL")
    chunk = TTSAudioChunkEvent(b"\x00\x01", CODEC_PCM_S16LE_24K, 24000, 0)
    align = TTSAlignmentEvent(("a",), (0,), (10,))
    end = TTSSessionEndEvent(2, 1)
    err = TTSErrorEvent("tts_auth_error", "auth failed", False, 401)
    for ev in (started, chunk, align, end, err):
        with pytest.raises(FrozenInstanceError):
            ev.event_type = "mutated"  # type: ignore[misc]


def test_visible_text_detector_split_think_and_whitespace() -> None:
    det = VisibleTextDetector()
    assert det.feed("   \n\t ") is False
    assert det.feed("<th") is False
    assert det.feed("ink>internal plan") is False
    assert det.feed("</th") is False
    assert det.feed("ink>   ") is False
    assert det.feed("Your order is shipped.") is True
    # Sticky once visible text appears
    assert det.feed("<think>ignored</think>") is True


@pytest.mark.asyncio
async def test_groq_streamer_l8_split_think_does_not_defeat_first_token_timeout() -> None:
    class _SplitThinkStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for text in ("   ", "<th", "ink>reasoning</th", "ink>   "):
                frame = json.dumps({"choices": [{"delta": {"content": text}, "finish_reason": None}]})
                yield f"data: {frame}\n\n".encode("utf-8")
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.25)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SplitThinkStream(),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        streamer = GroqResponseStreamer(
            api_key="gsk-test-valid-key-123456",
            model="llama-3.1-8b-instant",
            connect_timeout_seconds=1.0,
            first_token_timeout_seconds=0.12,
            overall_timeout_seconds=2.0,
            http_client=client,
        )
        req = GroundedStreamRequest(
            system_prompt="sys",
            user_prompt="user",
            context=GroundingContext(
                intent="order",
                action_performed="track",
                status="success",
                authoritative_summary="Order ORD-1001 is shipped.",
                verified_facts={"order_id": "ORD-1001", "status": "shipped"},
                sanitized_transcript="where is my order",
                is_authenticated=False,
                language="en",
            ),
        )
        token = TurnCancellationToken(generation_id=1)
        with pytest.raises(StreamingLLMError) as exc_info:
            async for _ in streamer.stream_response(req, cancel_token=token):
                pass
        assert exc_info.value.code == "llm_first_token_timeout"


@pytest.mark.asyncio
async def test_turn_cancellation_token_child_cascade() -> None:
    parent = TurnCancellationToken(generation_id=3)
    child = parent.create_child()
    cleaned: list[str] = []

    async def _parent_cb() -> None:
        cleaned.append("parent")

    async def _child_cb() -> None:
        cleaned.append("child")

    parent.register_cleanup(_parent_cb)
    child.register_cleanup(_child_cb)

    # Cancelling child alone does NOT cancel parent
    assert child.cancel("child_only") is True
    assert parent.is_cancelled is False

    # Fresh child cancels synchronously when parent cancels
    child2 = parent.create_child()
    child2.register_cleanup(_child_cb)
    assert parent.cancel("parent_stop") is True
    assert child2.is_cancelled is True
    assert child2.reason == "parent_stop"

    await parent.run_cleanups()
    assert cleaned == ["parent", "child", "child"]


def test_production_forbids_mock_streaming_tts_when_enabled() -> None:
    cfg = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="x" * 40,
        twilio_account_sid="AC123",
        twilio_auth_token="auth-tok",
        twilio_from_number="+15550001111",
        ws_allow_missing_origin=False,
        streaming_tts_enabled=True,
        tts_provider="mock",
    )
    with pytest.raises(RuntimeError, match="TTS_PROVIDER=mock"):
        cfg.validate_security_config()
