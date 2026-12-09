"""Unit and optional live smoke tests for ElevenLabs TTS service."""

import httpx
import pytest

from app.core.config import Settings
from app.services.tts import (
    ElevenLabsTTSService,
    TTSService,
    create_tts_service,
    sanitize_text_for_tts,
)


def test_sanitize_text_for_tts_strips_markdown_and_extra_spaces() -> None:
    raw = "### Order Update\n- **ORD-1002** is `shipped`.\n  - Arriving *soon*!   "
    cleaned = sanitize_text_for_tts(raw)
    assert cleaned == "Order Update ORD-1002 is shipped. Arriving soon!"

    long_text = "word " * 400
    capped = sanitize_text_for_tts(long_text, max_chars=120)
    assert len(capped) <= 121
    assert capped.endswith(".")


@pytest.mark.asyncio
async def test_elevenlabs_tts_success_and_request_contract() -> None:
    captured: dict[str, object] = {}
    fake_mp3 = b"ID3\x04\x00fake-mp3-bytes"

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["api_key"] = request.headers.get("xi-api-key")
        captured["accept"] = request.headers.get("Accept")
        captured["json"] = request.read().decode("utf-8")
        return httpx.Response(200, content=fake_mp3, headers={"content-type": "audio/mpeg"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = ElevenLabsTTSService(
            api_key="test-eleven-key",
            voice_id="voice123",
            model_id="eleven_flash_v2_5",
            http_client=client,
        )
        result = await service.synthesize("**Order ORD-1002** is shipped.")

    assert captured["url"] == (
        "https://api.elevenlabs.io/v1/text-to-speech/voice123?output_format=mp3_44100_128"
    )
    assert captured["api_key"] == "test-eleven-key"
    assert captured["accept"] == "audio/mpeg"
    assert "eleven_flash_v2_5" in str(captured["json"])
    assert "Order ORD-1002 is shipped." in str(captured["json"])
    assert result.tts_fallback is False
    assert result.audio_bytes == fake_mp3
    assert result.audio_mime_type == "audio/mpeg"
    assert result.error_code is None
    assert result.latency_ms >= 0.0


@pytest.mark.asyncio
async def test_elevenlabs_tts_graceful_fallback_on_missing_key_and_errors() -> None:
    unconfigured = ElevenLabsTTSService(api_key=None)
    res_missing = await unconfigured.synthesize("Hello")
    assert res_missing.tts_fallback is True
    assert res_missing.audio_bytes is None
    assert res_missing.error_code == "tts_not_configured"

    cases = [
        (httpx.Response(429, text="rate limited"), "tts_rate_limited"),
        (httpx.Response(401, text="unauthorized"), "tts_auth_error"),
        (httpx.Response(503, text="unavailable"), "tts_upstream_error"),
        (httpx.Response(200, content=b""), "tts_empty_audio"),
    ]
    for resp, expected_code in cases:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req, r=resp: r)
        ) as client:
            service = ElevenLabsTTSService(api_key="test-key", http_client=client)
            res = await service.synthesize("Hello customer")
            assert res.tts_fallback is True
            assert res.audio_bytes is None
            assert res.error_code == expected_code

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        service = ElevenLabsTTSService(api_key="test-key", http_client=client)
        res_to = await service.synthesize("Hello customer")
        assert res_to.tts_fallback is True
        assert res_to.error_code == "tts_timeout"


def test_create_tts_service_factory() -> None:
    service = create_tts_service(Settings())
    assert isinstance(service, TTSService)
    assert isinstance(service, ElevenLabsTTSService)


@pytest.mark.skipif(
    not Settings().elevenlabs_api_key
    or Settings().elevenlabs_api_key == "your_elevenlabs_api_key_here",
    reason="ELEVENLABS_API_KEY not configured for live TTS test",
)
@pytest.mark.asyncio
async def test_elevenlabs_tts_live_smoke() -> None:
    service = create_tts_service(Settings())
    res = await service.synthesize("Hello from Voice Customer Care.")
    assert res.tts_fallback is False
    assert res.audio_bytes is not None and len(res.audio_bytes) > 100
