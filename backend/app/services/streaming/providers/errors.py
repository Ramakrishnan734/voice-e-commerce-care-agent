"""Normalized error taxonomy, secret redaction, and URL SSRF validators for provider adapters."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
import ipaddress
import math
import re
from typing import Any, Literal, Optional
from urllib.parse import urlparse

import httpx

from app.core.logging import sanitize_log_text

ProviderLayer = Literal["stt", "llm", "tts"]

ProviderErrorCategory = Literal[
    "configuration",
    "capability",
    "auth",
    "quota_exhausted",
    "rate_limited",
    "timeout",
    "transient_upstream",
    "protocol",
    "invalid_input",
    "cancelled",
    "circuit_open",
    "unknown",
]

RETRYABLE_CATEGORIES: frozenset[ProviderErrorCategory] = frozenset(
    {"rate_limited", "timeout", "transient_upstream"}
)

NON_RETRYABLE_CATEGORIES: frozenset[ProviderErrorCategory] = frozenset(
    {
        "configuration",
        "capability",
        "auth",
        "quota_exhausted",
        "protocol",
        "invalid_input",
        "cancelled",
        "circuit_open",
        "unknown",
    }
)

_MAX_ERROR_MESSAGE_CHARS = 240
_MAX_RETRY_AFTER_SECONDS = 60.0

_QUOTA_ERROR_CODES: frozenset[str] = frozenset(
    {"llm_quota_exhausted", "tts_quota_exhausted", "insufficient_quota_error"}
)

_PROTOCOL_ERROR_CODES: frozenset[str] = frozenset(
    {
        "llm_invalid_sse",
        "llm_protocol_error",
        "stt_invalid_response",
        "stt_malformed_transcript",
        "tts_protocol_error",
        "tts_invalid_codec",
        "misaligned_pcm_payload",
    }
)

_INVALID_INPUT_ERROR_CODES: frozenset[str] = frozenset(
    {"llm_empty_output", "llm_guardrail_violation", "tts_empty_audio"}
)

_LOCAL_NON_RETRYABLE_CODES: frozenset[str] = frozenset(
    {"llm_downlink_backpressure", "tts_downlink_backpressure"}
)

_TRANSIENT_UPSTREAM_CODES: frozenset[str] = frozenset(
    {"stt_network_error", "tts_upstream_error", "llm_provider_error"}
)

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))"
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_MULTI_WS_RE = re.compile(r"\s+")
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(bearer|basic|token)\s+[^\s,;\"']+")
_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(xi-api-key|api-subscription-key|x-goog-api-key|authorization)\s*([:=])\s*[^\s,;\"']+"
)
_KEY_PREFIX_RE = re.compile(r"\b(?:gsk[_-][A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]+|AIza[0-9A-Za-z_-]+)\b")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:key|api_key|apikey|token|access_token|auth)=)[^&\s#\"']+"
)
_NUMERIC_LABEL_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|[0-9]+)$")
_NAT64_WELL_KNOWN_NET = ipaddress.IPv6Network("64:ff9b::/96")

_DEV_HTTP_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
_FORBIDDEN_PROD_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")


def sanitize_provider_error_message(
    message: Any,
    *,
    secrets: Iterable[str] = (),
) -> str:
    """Sanitize a provider error message with standalone secret/control-char redaction and 240-char cap."""
    text = str(message) if message is not None else ""
    text = _ANSI_ESCAPE_RE.sub("", text)
    text = _CONTROL_CHARS_RE.sub(" ", text)
    text = _MULTI_WS_RE.sub(" ", text).strip()

    cleaned_secrets = sorted(
        {s.strip() for s in secrets if isinstance(s, str) and len(s.strip()) >= 4},
        key=len,
        reverse=True,
    )
    for secret in cleaned_secrets:
        text = text.replace(secret, "[REDACTED]")

    text = _HEADER_SECRET_RE.sub(r"\1\2[REDACTED]", text)
    text = _AUTH_SCHEME_RE.sub(r"\1 [REDACTED]", text)
    text = _KEY_PREFIX_RE.sub("[REDACTED]", text)
    text = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", text)
    text = sanitize_log_text(text)

    if len(text) > _MAX_ERROR_MESSAGE_CHARS:
        cut = text[: _MAX_ERROR_MESSAGE_CHARS - 3]
        last_open = cut.rfind("[")
        if last_open != -1 and "[REDACTED]".startswith(cut[last_open:]):
            cut = cut[:last_open]
        text = cut.rstrip() + "..."
    return text


def parse_retry_after_seconds(value: Any) -> Optional[float]:
    """Parse finite numeric Retry-After seconds clamped to [0.0, 60.0], else return None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            num = float(raw)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(num) or num < 0.0:
        return None
    return min(num, _MAX_RETRY_AFTER_SECONDS)


@dataclass(frozen=True)
class NormalizedProviderError(Exception):
    """Cross-layer immutable normalized error with guaranteed non-secret message and retry invariant."""

    layer: ProviderLayer
    provider: str
    category: ProviderErrorCategory
    code: str
    message: str
    retryable: bool
    status_code: Optional[int] = None
    retry_after_seconds: Optional[float] = None
    partial_output_emitted: bool = False

    def __post_init__(self) -> None:
        safe_msg = sanitize_provider_error_message(self.message)
        enforced_retryable = (
            bool(self.retryable)
            and self.category in RETRYABLE_CATEGORIES
            and not self.partial_output_emitted
        )
        safe_retry_after = parse_retry_after_seconds(self.retry_after_seconds)
        object.__setattr__(self, "message", safe_msg)
        object.__setattr__(self, "retryable", enforced_retryable)
        object.__setattr__(self, "retry_after_seconds", safe_retry_after)
        Exception.__init__(self, safe_msg)

    def to_dict(self) -> dict[str, Any]:
        """Serialize strictly non-secret normalized error metadata."""
        return {
            "layer": self.layer,
            "provider": self.provider,
            "category": self.category,
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "status_code": self.status_code,
            "retry_after_seconds": self.retry_after_seconds,
            "partial_output_emitted": self.partial_output_emitted,
        }


class ProviderCircuitOpenError(NormalizedProviderError):
    """Raised when an enabled circuit breaker is open or has an active half-open probe."""

    def __init__(
        self,
        *,
        layer: ProviderLayer,
        provider: str,
        code: Optional[str] = None,
        message: Optional[str] = None,
    ) -> None:
        default_code = f"{layer}_circuit_open"
        super().__init__(
            layer=layer,
            provider=provider,
            category="circuit_open",
            code=code or default_code,
            message=message or f"{layer.upper()} provider '{provider}' circuit is open.",
            retryable=False,
        )


def _classify_http_status(status_code: int) -> Optional[ProviderErrorCategory]:
    if status_code in (401, 403):
        return "auth"
    if status_code == 402:
        return "quota_exhausted"
    if status_code == 429:
        return "rate_limited"
    if status_code in (408, 504):
        return "timeout"
    if 500 <= status_code <= 599:
        return "transient_upstream"
    if status_code in (400, 422):
        return "invalid_input"
    return None


def _is_config_error(err: Any) -> bool:
    return type(err).__name__ in {
        "STTConfigurationError",
        "LLMConfigurationError",
        "TTSConfigurationError",
    }


def _is_capability_error(err: Any) -> bool:
    return type(err).__name__ in {
        "STTCapabilityError",
        "LLMCapabilityError",
        "TTSCapabilityError",
        "TTSVoiceValidationError",
    }


def normalize_provider_error(
    err: Any,
    *,
    layer: ProviderLayer,
    provider: str,
    partial_output_emitted: bool = False,
    secrets: Iterable[str] = (),
) -> NormalizedProviderError:
    """Normalize any provider exception or STT/TTS error event using strict 8-step precedence.

    NOTE: Callers must still re-raise `asyncio.CancelledError` during normal control flow.
    """
    if isinstance(err, ProviderCircuitOpenError):
        return err

    raw_code = getattr(err, "code", None)
    code_str = str(raw_code).strip().lower() if isinstance(raw_code, str) and raw_code.strip() else ""

    status_code: Optional[int] = None
    retry_after: Optional[float] = parse_retry_after_seconds(
        getattr(err, "retry_after_seconds", None)
    )
    raw_status = getattr(err, "status_code", None)
    if isinstance(raw_status, int) and not isinstance(raw_status, bool):
        status_code = raw_status

    raw_message: Any
    if isinstance(err, httpx.HTTPStatusError):
        status_code = err.response.status_code
        if retry_after is None:
            retry_after = parse_retry_after_seconds(err.response.headers.get("retry-after"))
        raw_message = f"Upstream HTTP {status_code}."
    else:
        raw_message = getattr(err, "message", None)
        if not raw_message:
            raw_message = str(err) if err is not None else "Provider error."

    safe_message = sanitize_provider_error_message(raw_message, secrets=secrets)
    default_code = code_str or f"{layer}_provider_error"

    # Step 1: Circuit open
    if isinstance(err, NormalizedProviderError):
        return NormalizedProviderError(
            layer=layer,
            provider=provider,
            category=err.category,
            code=err.code,
            message=sanitize_provider_error_message(err.message, secrets=secrets),
            retryable=err.category in RETRYABLE_CATEGORIES and not partial_output_emitted,
            status_code=err.status_code,
            retry_after_seconds=err.retry_after_seconds,
            partial_output_emitted=partial_output_emitted or err.partial_output_emitted,
        )

    # Step 2: Cancellation (callers still re-raise CancelledError in control flow)
    if isinstance(err, asyncio.CancelledError):
        return NormalizedProviderError(
            layer=layer,
            provider=provider,
            category="cancelled",
            code=code_str or f"{layer}_cancelled",
            message=safe_message or "Operation cancelled.",
            retryable=False,
            status_code=status_code,
            partial_output_emitted=partial_output_emitted,
        )

    # Step 3: Quota check FIRST (before generic provider error codes)
    if status_code == 402 or code_str in _QUOTA_ERROR_CODES:
        return NormalizedProviderError(
            layer=layer,
            provider=provider,
            category="quota_exhausted",
            code=code_str or f"{layer}_quota_exhausted",
            message=safe_message,
            retryable=False,
            status_code=status_code,
            retry_after_seconds=retry_after,
            partial_output_emitted=partial_output_emitted,
        )

    # Step 4: Typed configuration / capability exceptions
    if _is_config_error(err):
        return NormalizedProviderError(
            layer=layer,
            provider=provider,
            category="configuration",
            code=code_str or f"{layer}_not_configured",
            message=safe_message,
            retryable=False,
            status_code=status_code,
            partial_output_emitted=partial_output_emitted,
        )
    if _is_capability_error(err):
        return NormalizedProviderError(
            layer=layer,
            provider=provider,
            category="capability",
            code=code_str or f"{layer}_capability_error",
            message=safe_message,
            retryable=False,
            status_code=status_code,
            partial_output_emitted=partial_output_emitted,
        )

    # Step 5: Explicit HTTP status_code
    category: Optional[ProviderErrorCategory] = None
    if status_code is not None:
        category = _classify_http_status(status_code)

    # Step 6: Explicit string-code fallback mapping (keep status_code is None only for transient codes)
    if category is None and code_str:
        if code_str.endswith("_timeout"):
            category = "timeout"
        elif code_str.endswith("_rate_limited"):
            category = "rate_limited"
        elif code_str.endswith("_auth_error") or code_str == "invalid_subscription_key":
            category = "auth"
        elif code_str.endswith("_not_configured"):
            category = "configuration"
        elif code_str in _PROTOCOL_ERROR_CODES:
            category = "protocol"
        elif code_str in _INVALID_INPUT_ERROR_CODES:
            category = "invalid_input"
        elif code_str in _LOCAL_NON_RETRYABLE_CODES:
            category = "unknown"
        elif status_code is None and code_str in _TRANSIENT_UPSTREAM_CODES:
            # Gate all three transient upstream codes on err.retryable (M28-ARCH-R3-L2)
            # so elevenlabs.py:721 (retryable=False, status_code=None) stays unknown.
            if getattr(err, "retryable", True) is True:
                category = "transient_upstream"
            else:
                category = "unknown"

    # Step 7: Standard transport exceptions
    if category is None:
        if isinstance(err, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
            category = "timeout"
            default_code = code_str or f"{layer}_timeout"
        elif isinstance(err, (httpx.RequestError, ConnectionError)):
            category = "transient_upstream"
            default_code = code_str or f"{layer}_network_error"
        else:
            category = "unknown"

    # Step 8: Final retryability invariant
    retryable = (category in RETRYABLE_CATEGORIES) and (not partial_output_emitted)
    return NormalizedProviderError(
        layer=layer,
        provider=provider,
        category=category,
        code=default_code,
        message=safe_message,
        retryable=retryable,
        status_code=status_code,
        retry_after_seconds=retry_after,
        partial_output_emitted=partial_output_emitted,
    )


def _is_non_global_or_multicast_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not ip_obj.is_global or ip_obj.is_multicast:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj in _NAT64_WELL_KNOWN_NET:
            return True
        if ip_obj.ipv4_mapped is not None:
            mapped = ip_obj.ipv4_mapped
            if not mapped.is_global or mapped.is_multicast:
                return True
    return False


def _is_non_canonical_numeric_host(host: str) -> bool:
    labels = host.split(".")
    if not labels:
        return False
    return all(bool(_NUMERIC_LABEL_RE.fullmatch(label)) for label in labels)


def validate_openai_compat_base_url(url: str, *, is_production: bool) -> str:
    """Validate an OpenAI-compatible base URL against scheme, injection, and SSRF rules.

    Note: Python URL validation cannot prevent DNS rebinding on attacker-controlled
    hostnames; production deployments must also enforce egress firewall / VPC policies.
    """
    if not isinstance(url, str):
        raise ValueError("OPENAI_COMPAT_BASE_URL must be a string.")
    if not url or _CONTROL_CHARS_RE.search(url):
        raise ValueError("OPENAI_COMPAT_BASE_URL must be non-empty without control characters.")
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("OPENAI_COMPAT_BASE_URL must be non-empty.")

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("OPENAI_COMPAT_BASE_URL must use https:// (or http:// localhost in dev/test).")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("OPENAI_COMPAT_BASE_URL must not contain userinfo credentials.")
    if parsed.query or parsed.fragment or "?" in cleaned or "#" in cleaned:
        raise ValueError("OPENAI_COMPAT_BASE_URL must not contain query strings or fragments.")
    if not parsed.hostname:
        raise ValueError("OPENAI_COMPAT_BASE_URL must include a valid hostname.")

    raw_host = parsed.hostname.lower()
    if "%" in raw_host:
        raise ValueError("OPENAI_COMPAT_BASE_URL must not contain IPv6 zone identifiers ('%').")
    host = raw_host.rstrip(".")
    if not host:
        raise ValueError("OPENAI_COMPAT_BASE_URL must include a valid hostname.")

    parsed_ip: Optional[ipaddress.IPv4Address | ipaddress.IPv6Address] = None
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        if _is_non_canonical_numeric_host(host):
            raise ValueError(
                "OPENAI_COMPAT_BASE_URL must not use non-canonical numeric IPv4 hostnames."
            )

    if is_production:
        if scheme != "https":
            raise ValueError("OPENAI_COMPAT_BASE_URL must use https:// in production.")
        if host == "localhost" or host.endswith(_FORBIDDEN_PROD_SUFFIXES):
            raise ValueError(
                "OPENAI_COMPAT_BASE_URL must not target localhost or internal domains in production."
            )
        if parsed_ip is not None and _is_non_global_or_multicast_ip(parsed_ip):
            raise ValueError(
                "OPENAI_COMPAT_BASE_URL must not target non-global or multicast IP addresses in production."
            )
    else:
        if scheme == "http" and host not in _DEV_HTTP_HOSTS:
            raise ValueError(
                "Non-HTTPS OPENAI_COMPAT_BASE_URL in dev/test is allowed only for localhost, 127.0.0.1, or ::1."
            )

    return cleaned


def validate_sarvam_tts_ws_url(url: str, *, is_production: bool = False) -> str:
    """Validate the Sarvam streaming TTS WebSocket URL (strict wss://, no query/fragment/userinfo)."""
    if not isinstance(url, str):
        raise ValueError("SARVAM_TTS_WS_URL must be a string.")
    if not url or _CONTROL_CHARS_RE.search(url):
        raise ValueError("SARVAM_TTS_WS_URL must be non-empty without control characters.")
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("SARVAM_TTS_WS_URL must be non-empty.")

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "wss":
        raise ValueError("SARVAM_TTS_WS_URL must use the wss:// scheme.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("SARVAM_TTS_WS_URL must not contain userinfo credentials.")
    if parsed.query or parsed.fragment or "?" in cleaned or "#" in cleaned:
        raise ValueError("SARVAM_TTS_WS_URL must not contain query strings or fragments.")
    if not parsed.hostname or "%" in parsed.hostname:
        raise ValueError("SARVAM_TTS_WS_URL must include a valid hostname.")

    host = parsed.hostname.lower().rstrip(".")
    if not host:
        raise ValueError("SARVAM_TTS_WS_URL must include a valid hostname.")

    parsed_ip: Optional[ipaddress.IPv4Address | ipaddress.IPv6Address] = None
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        if is_production and _is_non_canonical_numeric_host(host):
            raise ValueError(
                "SARVAM_TTS_WS_URL must not use non-canonical numeric IPv4 hostnames in production."
            )

    if is_production:
        if host == "localhost" or host.endswith(_FORBIDDEN_PROD_SUFFIXES):
            raise ValueError(
                "SARVAM_TTS_WS_URL must not target localhost or internal domains in production."
            )
        if parsed_ip is not None and _is_non_global_or_multicast_ip(parsed_ip):
            raise ValueError(
                "SARVAM_TTS_WS_URL must not target non-global or multicast IP addresses in production."
            )

    return cleaned
