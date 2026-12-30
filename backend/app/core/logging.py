"""Structured JSON logging with request/session context and automatic PII masking."""

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import re
import sys
from typing import Any, Optional

request_id_ctx: ContextVar[Optional[str]] = ContextVar("request_id", default=None)
session_id_ctx: ContextVar[Optional[str]] = ContextVar("session_id", default=None)
turn_id_ctx: ContextVar[Optional[str]] = ContextVar("turn_id", default=None)
response_id_ctx: ContextVar[Optional[str]] = ContextVar("response_id", default=None)
generation_id_ctx: ContextVar[Optional[int]] = ContextVar("generation_id", default=None)

_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "password",
        "passwd",
        "secret",
        "token",
        "groq_api_key",
        "elevenlabs_api_key",
        "sarvam_api_key",
        "smallest_api_key",
        "deepgram_api_key",
        "openai_compat_api_key",
        "openai_api_key",
        "gemini_api_key",
        "xi-api-key",
        "xi_api_key",
        "api-subscription-key",
        "x-goog-api-key",
        "x_goog_api_key",
        "raw_audio",
        "audio_bytes",
        "pcm_payload",
        "audio_base64",
        "otp",
        "otp_code",
        "otp_hash",
        "otp_salt",
        "otp_secret_key",
        "verification_code",
        "passcode",
        "twilio_auth_token",
    }
)
_PHONE_KEY_NAMES = frozenset({"mobile", "mobile_number", "phone", "phone_number"})

_INDIAN_OR_PLUS_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+?91[\s-]?)?(?:[6-9]\d{4}[\s-]?\d{5}|[6-9]\d{2}[\s-]?\d{3}[\s-]?\d{4})(?!\w)"
)
_GENERIC_10_DIGIT_RE = re.compile(r"(?<!\w)\d{10}(?!\w)")
_INLINE_OTP_RE = re.compile(
    r"(?i)\b((?:otp|verification\s+code|passcode|security\s+code)\s*(?:is|:|=)?\s*)\d{4,8}\b"
)


def set_request_id(request_id: Optional[str]) -> None:
    """Bind correlation request_id to the current async context."""
    request_id_ctx.set(request_id)


def set_session_id(session_id: Optional[str]) -> None:
    """Bind session_id to the current async context."""
    session_id_ctx.set(session_id)


def set_turn_id(turn_id: Optional[str]) -> None:
    """Bind streaming turn_id to the current async context."""
    turn_id_ctx.set(turn_id)


def set_response_id(response_id: Optional[str]) -> None:
    """Bind streaming response_id to the current async context."""
    response_id_ctx.set(response_id)


def set_generation_id(generation_id: Optional[int]) -> None:
    """Bind monotonic generation_id to the current async context."""
    generation_id_ctx.set(generation_id)


def set_stream_context(
    *,
    session_id: Optional[str] = None,
    turn_id: Optional[str] = None,
    response_id: Optional[str] = None,
    generation_id: Optional[int] = None,
) -> None:
    """Bind streaming correlation IDs to the current async context."""
    session_id_ctx.set(session_id)
    turn_id_ctx.set(turn_id)
    response_id_ctx.set(response_id)
    generation_id_ctx.set(generation_id)


def clear_stream_context() -> None:
    """Reset streaming correlation IDs without clearing HTTP request_id."""
    turn_id_ctx.set(None)
    response_id_ctx.set(None)
    generation_id_ctx.set(None)


def get_request_id() -> Optional[str]:
    """Return the current context's request_id."""
    return request_id_ctx.get()


def get_session_id() -> Optional[str]:
    """Return the current context's session_id."""
    return session_id_ctx.get()


def get_turn_id() -> Optional[str]:
    """Return the current context's turn_id."""
    return turn_id_ctx.get()


def get_response_id() -> Optional[str]:
    """Return the current context's response_id."""
    return response_id_ctx.get()


def get_generation_id() -> Optional[int]:
    """Return the current context's generation_id."""
    return generation_id_ctx.get()


def clear_request_context() -> None:
    """Reset request, session, and streaming correlation context variables."""
    request_id_ctx.set(None)
    session_id_ctx.set(None)
    turn_id_ctx.set(None)
    response_id_ctx.set(None)
    generation_id_ctx.set(None)


def mask_mobile_number(value: str) -> str:
    """Mask a mobile number so only the last 4 digits remain visible (e.g. ******3210)."""
    digits = re.sub(r"\D", "", value)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) >= 4:
        return f"******{digits[-4:]}"
    return "****"


def sanitize_log_text(text: str) -> str:
    """Mask mobile numbers and inline OTP phrases embedded in free-form log strings."""
    masked = _INDIAN_OR_PLUS_PHONE_RE.sub(lambda m: mask_mobile_number(m.group(0)), text)
    masked = _GENERIC_10_DIGIT_RE.sub(lambda m: mask_mobile_number(m.group(0)), masked)
    return _INLINE_OTP_RE.sub(r"\1[REDACTED_OTP]", masked)


def sanitize_log_payload(obj: Any) -> Any:
    """Recursively redact sensitive keys, raw bytes, and mobile numbers in structured log data."""
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return f"[REDACTED_BYTES:{len(obj)}]"
    if isinstance(obj, dict):
        sanitized: dict[str, Any] = {}
        for key, val in obj.items():
            key_lower = str(key).lower()
            if key_lower in _SENSITIVE_KEY_NAMES:
                sanitized[key] = "[REDACTED]"
            elif key_lower in _PHONE_KEY_NAMES and isinstance(val, str):
                sanitized[key] = mask_mobile_number(val)
            else:
                sanitized[key] = sanitize_log_payload(val)
        return sanitized
    if isinstance(obj, list):
        return [sanitize_log_payload(item) for item in obj]
    if isinstance(obj, tuple):
        return [sanitize_log_payload(item) for item in obj]
    if isinstance(obj, str):
        return sanitize_log_text(obj)
    return obj


class JsonFormatter(logging.Formatter):
    """Formats Python log records as single-line JSON with context and PII masking."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", "app.log"),
            "message": sanitize_log_text(record.getMessage()),
            "request_id": get_request_id(),
            "session_id": get_session_id(),
        }

        turn_id = get_turn_id()
        if turn_id is not None:
            payload["turn_id"] = turn_id
        response_id = get_response_id()
        if response_id is not None:
            payload["response_id"] = response_id
        generation_id = get_generation_id()
        if generation_id is not None:
            payload["generation_id"] = generation_id

        extra_data = getattr(record, "data", None)
        if extra_data is not None:
            payload["data"] = sanitize_log_payload(extra_data)

        if record.exc_info:
            payload["exception"] = sanitize_log_text(self.formatException(record.exc_info))

        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(log_level: str = "INFO") -> None:
    """Configure root logging with JsonFormatter on stdout."""
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level.upper())

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root_logger.handlers.clear()
    root_logger.addHandler(handler)
