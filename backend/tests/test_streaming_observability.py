"""Unit and integration tests for Phase 6 streaming configuration and observability."""

import asyncio
import json
import logging
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings
from app.core.logging import (
    JsonFormatter,
    clear_request_context,
    clear_stream_context,
    get_generation_id,
    get_request_id,
    get_response_id,
    get_session_id,
    get_turn_id,
    sanitize_log_payload,
    set_request_id,
    set_session_id,
    set_stream_context,
)
from app.main import create_app
from app.services.streaming.protocol import WS_CLOSE_ORIGIN_FORBIDDEN


def _make_record(message: str = "test event", *, data=None) -> logging.LogRecord:
    record = logging.LogRecord(
        name="test.observability",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )
    record.event = "test.event"
    if data is not None:
        record.data = data
    return record


@pytest.mark.asyncio
async def test_stream_context_vars_are_isolated_across_concurrent_tasks() -> None:
    formatter = JsonFormatter()
    clear_request_context()

    async def worker(idx: int) -> dict:
        set_stream_context(
            session_id=f"sess-{idx}",
            turn_id=f"turn-{idx}",
            response_id=f"resp-{idx}",
            generation_id=idx * 10,
        )
        await asyncio.sleep(0.01 if idx == 1 else 0.005)
        formatted = formatter.format(_make_record(f"worker {idx}"))
        return json.loads(formatted)

    res1, res2 = await asyncio.gather(worker(1), worker(2))
    assert res1["session_id"] == "sess-1"
    assert res1["turn_id"] == "turn-1"
    assert res1["response_id"] == "resp-1"
    assert res1["generation_id"] == 10

    assert res2["session_id"] == "sess-2"
    assert res2["turn_id"] == "turn-2"
    assert res2["response_id"] == "resp-2"
    assert res2["generation_id"] == 20


def test_clear_stream_and_request_context_and_v1_formatter_compat() -> None:
    formatter = JsonFormatter()
    clear_request_context()

    # v1 behavior: stream keys omitted when unset
    v1_payload = json.loads(formatter.format(_make_record("v1 log")))
    assert "turn_id" not in v1_payload
    assert "response_id" not in v1_payload
    assert "generation_id" not in v1_payload

    set_request_id("req-123")
    set_stream_context(
        session_id="sess-123",
        turn_id="turn-123",
        response_id="resp-123",
        generation_id=3,
    )
    assert get_request_id() == "req-123"
    assert get_session_id() == "sess-123"
    assert get_turn_id() == "turn-123"
    assert get_response_id() == "resp-123"
    assert get_generation_id() == 3

    # clear_stream_context preserves request_id and session_id
    clear_stream_context()
    assert get_request_id() == "req-123"
    assert get_session_id() == "sess-123"
    assert get_turn_id() is None
    assert get_response_id() is None
    assert get_generation_id() is None

    # clear_request_context clears all 5 ContextVars
    set_stream_context(session_id="sess-456", turn_id="t", response_id="r", generation_id=7)
    clear_request_context()
    assert get_request_id() is None
    assert get_session_id() is None
    assert get_turn_id() is None
    assert get_response_id() is None
    assert get_generation_id() is None


def test_log_redaction_for_provider_keys_audio_bytes_otp_and_phones() -> None:
    formatter = JsonFormatter()
    clear_request_context()
    set_session_id("sess-redact")

    raw_data = {
        "sarvam_api_key": "sk-sarvam-secret",
        "smallest_api_key": "sk-smallest-secret",
        "deepgram_api_key": "sk-deepgram-secret",
        "raw_audio": "should-be-redacted",
        "audio_bytes": b"\x00\x01\x02\x03",
        "pcm_payload": bytearray(b"\x01\x02"),
        "audio_base64": "AAAA",
        "blob": b"123456",
        "view": memoryview(b"abcd"),
        "otp": "042918",
        "phone_number": "+91 98765 43210",
        "nested": {"frame": b"\xde\xad\xbe\xef"},
    }

    sanitized = sanitize_log_payload(raw_data)
    for key in (
        "sarvam_api_key",
        "smallest_api_key",
        "deepgram_api_key",
        "raw_audio",
        "audio_bytes",
        "pcm_payload",
        "audio_base64",
        "otp",
    ):
        assert sanitized[key] == "[REDACTED]"

    assert sanitized["blob"] == "[REDACTED_BYTES:6]"
    assert sanitized["view"] == "[REDACTED_BYTES:4]"
    assert sanitized["nested"]["frame"] == "[REDACTED_BYTES:4]"
    assert sanitized["phone_number"] == "******3210"

    formatted = formatter.format(_make_record("otp is 042918 for 9876543210", data=raw_data))
    assert "sk-sarvam-secret" not in formatted
    assert "sk-smallest-secret" not in formatted
    assert "sk-deepgram-secret" not in formatted
    assert "042918" not in formatted
    assert "9876543210" not in formatted
    assert "******3210" in formatted
    assert "[REDACTED_OTP]" in formatted
    assert "[REDACTED_BYTES:4]" in formatted


def test_ws_settings_defaults_and_security_validation() -> None:
    dev_settings = Settings(app_env="development", otp_delivery_provider="mock")
    assert dev_settings.effective_ws_allow_missing_origin is True
    dev_settings.validate_security_config()

    test_settings = Settings(app_env="test", otp_delivery_provider="mock")
    assert test_settings.effective_ws_allow_missing_origin is True
    test_settings.validate_security_config()

    prod_settings = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="p" * 32,
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+15550001111",
    )
    assert prod_settings.effective_ws_allow_missing_origin is False
    prod_settings.validate_security_config()

    # Production rejects explicit ws_allow_missing_origin=True
    unsafe_prod = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="p" * 32,
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+15550001111",
        ws_allow_missing_origin=True,
    )
    with pytest.raises(RuntimeError, match="WS_ALLOW_MISSING_ORIGIN"):
        unsafe_prod.validate_security_config()

    # Invalid ws_default_response_mode rejected
    bad_mode = Settings(app_env="test", ws_default_response_mode="invalid_mode")
    with pytest.raises(RuntimeError, match="WS_DEFAULT_RESPONSE_MODE"):
        bad_mode.validate_security_config()

    # Invalid bounds rejected
    bad_cap = Settings(app_env="test", ws_max_concurrent_sessions=0)
    with pytest.raises(RuntimeError, match="WS_MAX_CONCURRENT_SESSIONS"):
        bad_cap.validate_security_config()

    bad_payload = Settings(app_env="test", ws_max_binary_payload_bytes=512)
    with pytest.raises(RuntimeError, match="WS_MAX_BINARY_PAYLOAD_BYTES"):
        bad_payload.validate_security_config()

    bad_lock = Settings(app_env="test", streaming_session_lock_ttl_seconds=0)
    with pytest.raises(RuntimeError, match="STREAMING_SESSION_LOCK_TTL_SECONDS"):
        bad_lock.validate_security_config()


def test_ws_rejects_missing_origin_when_disallowed() -> None:
    settings = Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"ws-obs-{uuid4().hex}-padding-0000",
        cors_origins="http://localhost:5173",
        ws_allow_missing_origin=False,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(f"/api/v1/sessions/{sid}/stream"):
                    pass
            assert exc_info.value.code == WS_CLOSE_ORIGIN_FORBIDDEN
        finally:
            client.delete(f"/api/v1/sessions/{sid}")
