"""Typed events, capability metadata, and error taxonomy for streaming LLM output."""

from dataclasses import dataclass
from typing import Any, Literal, Optional, Union

LLMResponseMode = Literal["llm_stream", "deterministic"]

LLMErrorCode = Literal[
    "llm_not_configured",
    "llm_auth_error",
    "llm_quota_exhausted",
    "llm_rate_limited",
    "llm_provider_error",
    "llm_protocol_error",
    "llm_connect_timeout",
    "llm_first_token_timeout",
    "llm_stream_timeout",
    "llm_invalid_sse",
    "llm_empty_output",
    "llm_guardrail_violation",
    "llm_downlink_backpressure",
]


class StreamingLLMError(Exception):
    """Normalized exception raised by streaming LLM providers."""

    def __init__(
        self,
        code: LLMErrorCode,
        message: str,
        *,
        retryable: bool = True,
        status_code: Optional[int] = None,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class LLMCapabilities:
    """Explicit capability metadata advertised by a streaming LLM adapter."""

    provider_name: str
    model_name: str
    supports_token_streaming: bool
    supports_cancellation: bool
    supports_tool_calling: bool = False
    max_tokens_limit: int = 512

    def to_dict(self) -> dict[str, Any]:
        """Serialize capability metadata to a JSON-safe dictionary without secrets."""
        return {
            "provider_name": self.provider_name,
            "model_name": self.model_name,
            "supports_token_streaming": self.supports_token_streaming,
            "supports_cancellation": self.supports_cancellation,
            "supports_tool_calling": self.supports_tool_calling,
            "max_tokens_limit": self.max_tokens_limit,
        }


@dataclass(frozen=True)
class ProviderDelta:
    """Single raw text delta emitted by a streaming LLM provider prior to sanitization."""

    text: str
    finish_reason: Optional[str] = None


@dataclass(frozen=True)
class LLMStreamStartEvent:
    """Signals start of response generation (deterministic or token-streamed)."""

    mode: LLMResponseMode
    model: Optional[str] = None
    event_type: Literal["llm.response_start"] = "llm.response_start"


@dataclass(frozen=True)
class LLMTokenEvent:
    """Single sanitized visible token delta with contiguous index for the response."""

    delta: str
    index: int
    event_type: Literal["llm.token"] = "llm.token"


@dataclass(frozen=True)
class LLMStreamEndEvent:
    """Terminal response event carrying authoritative text and independent TTFT."""

    full_text: str
    ttft_ms: Optional[float]
    total_ms: float
    grounded: bool = True
    fallback_used: bool = False
    fallback_reason: Optional[str] = None
    finish_reason: Optional[str] = None
    event_type: Literal["llm.response_end"] = "llm.response_end"


@dataclass(frozen=True)
class LLMErrorEvent:
    """Normalized internal error event for streaming LLM failures."""

    code: LLMErrorCode
    message: str
    retryable: bool = True
    status_code: Optional[int] = None
    event_type: Literal["llm.error"] = "llm.error"


LLMStreamEvent = Union[
    LLMStreamStartEvent,
    LLMTokenEvent,
    LLMStreamEndEvent,
    LLMErrorEvent,
]
