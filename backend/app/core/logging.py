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
        "x-api-key",
        "x_api_key",
        "api-subscription-key",
        "api_subscription_key",
        "x-goog-api-key",
        "x_goog_api_key",
        "proxy-authorization",
        "proxy_authorization",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "api-key",
        "client_secret",
        "secret_key",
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
        "credential",
        "signature",
    }
)
_PHONE_KEY_NAMES = frozenset({"mobile", "mobile_number", "phone", "phone_number"})

_INDIAN_OR_PLUS_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+?91[\s-]?)?(?:[6-9]\d{4}[\s-]?\d{5}|[6-9]\d{2}[\s-]?\d{3}[\s-]?\d{4})(?!\w)"
)
_GENERIC_10_DIGIT_RE = re.compile(r"(?<!\w)\d{10}(?!\w)")
_INLINE_OTP_RE = re.compile(
    r"""(?i)\b((?:otp_code|otp|one[- ]time(?:[ -]pass(?:word|code))?|verification\s++code|passcode|security\s++code)(?:\s*+(?:is\b|[:=]))?\s*+["']?)(?!\d{4}-\d{2}-\d{2}\b)\d(?:[ -]++\d|\d){3,7}\b"""
)
_LOG_GLUED_TAIL_ANY = r"""(?:[^\s,;}\]]++|[}\]]++(?=[^\s,;&}\]])[^\s,;}\]]*+)*+"""
_LOG_GLUED_TAIL_KV = r"""(?:[^&\s#,;}\]]++|[}\]]++(?=[^&\s#,;}\]])[^&\s#,;}\]]*+)*+"""
_LOG_REDACTED_RUN_ANY = r"""\[REDACTED(?:_OTP)?\]\]*+""" + _LOG_GLUED_TAIL_ANY
_LOG_REDACTED_RUN_KV = r"""\[REDACTED(?:_OTP)?\]\]*+""" + _LOG_GLUED_TAIL_KV
_LOG_DQ_ANY = r'"(?:\\[\s\S]|[^"\\])*+(?:\\)?(?:"' + _LOG_GLUED_TAIL_ANY + r")?"
_LOG_SQ_ANY = r"'(?:\\[\s\S]|[^'\\])*+(?:\\)?(?:'" + _LOG_GLUED_TAIL_ANY + r")?"
_LOG_DQ_KV = r'"(?:\\[\s\S]|[^"\\])*+(?:\\)?(?:"' + _LOG_GLUED_TAIL_KV + r")?"
_LOG_SQ_KV = r"'(?:\\[\s\S]|[^'\\])*+(?:\\)?(?:'" + _LOG_GLUED_TAIL_KV + r")?"
_LOG_VAL_ANY = (
    r"""(?:"""
    + _LOG_DQ_ANY
    + r"""|"""
    + _LOG_SQ_ANY
    + r"""|"""
    + _LOG_REDACTED_RUN_ANY
    + r"""|[^\s,;"'}\]]++"""
    + _LOG_GLUED_TAIL_ANY
    + r""")"""
)
_LOG_VAL_KV_EQ = (
    r"""(?:"""
    + _LOG_DQ_KV
    + r"""|"""
    + _LOG_SQ_KV
    + r"""|"""
    + _LOG_REDACTED_RUN_KV
    + r"""|[^&\s#"',;}\]]++"""
    + _LOG_GLUED_TAIL_KV
    + r""")"""
)
_LOG_AUTH_PARAM_ITEM = r"[A-Za-z0-9._-]++=" + _LOG_VAL_ANY
_LOG_AUTH_PARAM_LIST = _LOG_AUTH_PARAM_ITEM + r"(?:\s*+,\s*+" + _LOG_AUTH_PARAM_ITEM + r")*+"
_LOG_CRED_TOKEN_PAT = (
    r"""(?:"""
    + _LOG_DQ_ANY
    + r"""|"""
    + _LOG_SQ_ANY
    + r"""|(?:(?=[^\s,;"'}\]]*[\d:=_+/-])|(?=[^\s,;"'}\]]*[a-z])(?=[^\s,;"'}\]][^\s,;"'}\]]*[A-Z]))[^\s,;"'}\]]{5,})"""
)
_LOG_SCHEME_TRAILING_TOK = r"""(?:""" + _LOG_CRED_TOKEN_PAT + r"""|[^\s,;"'}\]]{8,})"""
_LOG_BARE_CRED_VALUE = (
    r"(?:"
    + _LOG_REDACTED_RUN_ANY
    + r"|\[REDACTED(?!\])[^\s,;" + '"' + r"'}\]]*+\]?+"
    + _LOG_GLUED_TAIL_ANY
    + r"|"
    + _LOG_CRED_TOKEN_PAT
    + r")"
)
_LOG_CLEAN_TAIL = r"""(?:[\s,;&]|[:.)}]++(?:\]++(?=[\s,;&]|$)|(?=[\s,;&]|$))|$)"""
_LOG_CLEAN_QUOTED_TAIL = r"""(?:[\s,;&]|[:.)}\]]++(?=[\s,;&]|$)|$)"""
_LOG_CLEAN_KV_TAIL = r"""(?:[&\s#,;]|[:.)}]++(?:\]++(?=[&\s#,;]|$)|(?=[&\s#,;]|$))|$)"""
_LOG_CLEAN_KV_QUOTED_TAIL = r"""(?:[&\s#,;]|[:.)}\]]++(?=[&\s#,;]|$)|$)"""
_LOG_CLEAN_REDACTED_LA = (
    r"""(?!(?:"\[REDACTED\]"|'\[REDACTED\]')"""
    + _LOG_CLEAN_QUOTED_TAIL
    + r"""|\[REDACTED\]"""
    + _LOG_CLEAN_TAIL
    + r""")"""
)
_LOG_CLEAN_KV_REDACTED_LA = (
    r"""(?!(?:"\[REDACTED\]"|'\[REDACTED\]')"""
    + _LOG_CLEAN_KV_QUOTED_TAIL
    + r"""|\[REDACTED\]"""
    + _LOG_CLEAN_KV_TAIL
    + r""")"""
)
_LOG_CLEAN_AUTH_REDACTED_LA = (
    r"""(?!(?:(?:[A-Za-z0-9._-]+\s+)?(?:"\[REDACTED\]"|'\[REDACTED\]')"""
    + _LOG_CLEAN_QUOTED_TAIL
    + r"""|(?:[A-Za-z0-9._-]+\s+)?\[REDACTED\]"""
    + _LOG_CLEAN_TAIL
    + r"""))"""
)
_LOG_NEXT_HEADER_LABEL_LA = (
    r"""(?!(?i:authorization|proxy-authorization|xi-api-key|x-api-key|x-goog-api-key|api-subscription-key)\s*[:=])"""
)
_LOG_AUTH_HEADER_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_-])(["']?(?:authorization|proxy-authorization)["']?\s*[:=]\s*)"""
    + _LOG_CLEAN_AUTH_REDACTED_LA
    + r"""(?:(?:[A-Za-z0-9._-]+\s+)?(?:"""
    + _LOG_AUTH_PARAM_LIST
    + r"""|"""
    + _LOG_VAL_ANY
    + r"""))"""
)
_LOG_OTHER_HEADER_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_-])(["']?(?:xi-api-key|x-api-key|x-goog-api-key|api-subscription-key)["']?\s*[:=]\s*)"""
    + _LOG_CLEAN_REDACTED_LA
    + _LOG_VAL_ANY
)
_LOG_REDACTED_CRED_AFTER_RE = re.compile(
    r"""\b((?i:authorization|proxy-authorization)\s*[:=]\s*(?:(?i:bearer|basic|token|digest|apikey)\s+["']?\[REDACTED\]['"]?(?=\s+"""
    + _LOG_NEXT_HEADER_LABEL_LA
    + _LOG_SCHEME_TRAILING_TOK
    + r""")|(?:[A-Za-z0-9._-]+\s+)?["']?\[REDACTED\]['"]?(?=\s+"""
    + _LOG_NEXT_HEADER_LABEL_LA
    + _LOG_CRED_TOKEN_PAT
    + r"""))|\b(?i:bearer|apikey)\s+["']?\[REDACTED\]['"]?(?=\s+"""
    + _LOG_NEXT_HEADER_LABEL_LA
    + _LOG_SCHEME_TRAILING_TOK
    + r"""))(?:\s+"""
    + _LOG_NEXT_HEADER_LABEL_LA
    + _LOG_SCHEME_TRAILING_TOK
    + r""")+"""
)
_LOG_REDACTED_AUTH_PARAM_AFTER_RE = re.compile(
    r"""\b((?i:authorization|proxy-authorization)\s*[:=]\s*(?:[A-Za-z0-9._-]+\s+)?["']?\[REDACTED\]['"]?|(?i:digest)\s+["']?\[REDACTED\]['"]?)(?:\s*+,\s*+"""
    + _LOG_AUTH_PARAM_ITEM
    + r""")+"""
)
_LOG_BEARER_RE = re.compile(
    r"""(?i)\b(bearer|apikey)\s+""" + _LOG_CLEAN_REDACTED_LA + _LOG_VAL_ANY
)
_LOG_BARE_CRED_SCHEME_RE = re.compile(
    r"""\b((?i:basic|token|digest))\s+"""
    + _LOG_CLEAN_REDACTED_LA
    + r"""(?:"""
    + _LOG_AUTH_PARAM_LIST
    + r"""|"""
    + _LOG_BARE_CRED_VALUE
    + r""")"""
)
_LOG_KV_KEY_NAMES = (
    r"(?:[a-z0-9_-]{1,32}[_-]api[_-]?key|api[_-]?key|apikey|token|"
    r"access_token|refresh_token|id_token|secret|client_secret|secret_key|"
    r"otp_secret_key|password|passwd|auth_token|twilio_auth_token|credential|signature)"
)
_LOG_KV_SCHEME_PREFIX = r"(?:(?i:bearer|basic|token|digest|apikey)\s++)?"
_LOG_KV_SECRET_RE = re.compile(
    r"""(?i)((?<![A-Za-z0-9_-])["']?"""
    + _LOG_KV_KEY_NAMES
    + r"""["']?\s*[:=]\s*)"""
    + _LOG_CLEAN_KV_REDACTED_LA
    + _LOG_KV_SCHEME_PREFIX
    + r"""(?:"""
    + _LOG_AUTH_PARAM_LIST
    + r"""|"""
    + _LOG_VAL_KV_EQ
    + r""")"""
)
_LOG_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"gsk[_-][A-Za-z0-9_-]{8,}|"
    r"sk[_-][A-Za-z0-9_-]{8,}|"
    r"ghp_[A-Za-z0-9]{8,}|"
    r"gho_[A-Za-z0-9]{8,}|"
    r"github_pat_[A-Za-z0-9_]{8,}|"
    r"AIza[0-9A-Za-z_-]{8,}|"
    r"xi-[A-Za-z0-9_-]{8,}"
    r")"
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
    """Mask mobile numbers, inline OTPs, auth headers, and API keys in free-form log strings."""
    masked = _LOG_AUTH_HEADER_RE.sub(r"\1[REDACTED]", text)
    masked = _LOG_REDACTED_CRED_AFTER_RE.sub(r"\1", masked)
    masked = _LOG_REDACTED_AUTH_PARAM_AFTER_RE.sub(r"\1", masked)
    masked = _LOG_OTHER_HEADER_RE.sub(r"\1[REDACTED]", masked)
    masked = _LOG_KV_SECRET_RE.sub(r"\1[REDACTED]", masked)
    masked = _LOG_BEARER_RE.sub(r"\1 [REDACTED]", masked)
    masked = _LOG_BARE_CRED_SCHEME_RE.sub(r"\1 [REDACTED]", masked)
    masked = _LOG_TOKEN_PREFIX_RE.sub("[REDACTED]", masked)
    masked = _INDIAN_OR_PLUS_PHONE_RE.sub(lambda m: mask_mobile_number(m.group(0)), masked)
    masked = _GENERIC_10_DIGIT_RE.sub(lambda m: mask_mobile_number(m.group(0)), masked)
    return _INLINE_OTP_RE.sub(r"\1[REDACTED_OTP]", masked)


def sanitize_log_payload(obj: Any) -> Any:
    """Recursively redact sensitive keys, raw bytes, and mobile numbers in structured log data."""
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return f"[REDACTED_BYTES:{len(obj)}]"
    if isinstance(obj, dict):
        sanitized: dict[str, Any] = {}
        for key, val in obj.items():
            raw_key = str(key)
            key_lower = raw_key.lower()
            clean_key = sanitize_log_text(raw_key)
            if key_lower in _SENSITIVE_KEY_NAMES or key_lower.endswith(("_api_key", "-api-key")):
                sanitized[clean_key] = "[REDACTED]"
            elif key_lower in _PHONE_KEY_NAMES and isinstance(val, str):
                sanitized[clean_key] = mask_mobile_number(val)
            else:
                sanitized[clean_key] = sanitize_log_payload(val)
        return sanitized
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [sanitize_log_payload(item) for item in obj]
    if isinstance(obj, str):
        return sanitize_log_text(obj)
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    return sanitize_log_text(str(obj))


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
