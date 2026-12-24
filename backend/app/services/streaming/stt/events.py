"""Normalized events, capability metadata, handoff contract, and errors for streaming STT."""

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Optional, Union

STTMode = Literal["streaming", "batch"]
STTModeRequest = Literal["auto", "streaming", "batch"]
STTEventType = Literal[
    "stt.session.started",
    "transcript.partial",
    "transcript.final",
    "stt.error",
    "stt.session.ended",
]


@dataclass(frozen=True)
class AudioFormatSpec:
    """Single audio format supported by an STT provider."""

    encoding: str
    sample_rate: int
    channels: int = 1


@dataclass(frozen=True)
class STTCapabilities:
    """Explicit, honest capability metadata advertised by an STT adapter."""

    provider_name: str
    model_name: str
    tier: STTMode
    supports_streaming_input: bool
    supports_partial_transcripts: bool
    supports_final_transcript: bool
    supports_cancellation: bool
    supports_language_detection: bool
    supported_audio_formats: tuple[AudioFormatSpec, ...]
    supported_languages: tuple[str, ...]
    requires_endpoint_signal: bool
    max_utterance_bytes: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize capability metadata to a JSON-safe dict without any secrets."""
        return {
            "provider_name": self.provider_name,
            "model_name": self.model_name,
            "tier": self.tier,
            "supports_streaming_input": self.supports_streaming_input,
            "supports_partial_transcripts": self.supports_partial_transcripts,
            "supports_final_transcript": self.supports_final_transcript,
            "supports_cancellation": self.supports_cancellation,
            "supports_language_detection": self.supports_language_detection,
            "supported_audio_formats": [asdict(fmt) for fmt in self.supported_audio_formats],
            "supported_languages": list(self.supported_languages),
            "requires_endpoint_signal": self.requires_endpoint_signal,
            "max_utterance_bytes": self.max_utterance_bytes,
        }


@dataclass(frozen=True)
class STTSessionStartedEvent:
    """Emitted once the provider STT session is open and ready for audio."""

    provider: str
    model: str
    mode: STTMode
    provider_request_id: Optional[str] = None
    event_type: Literal["stt.session.started"] = "stt.session.started"


@dataclass(frozen=True)
class STTPartialTranscriptEvent:
    """Interim streaming transcript event (emitted only by true streaming providers)."""

    text: str
    provider: str
    latency_ms: float
    language: Optional[str] = None
    utterance_idx: Optional[int] = None
    is_sanitized: bool = True
    event_type: Literal["transcript.partial"] = "transcript.partial"


@dataclass(frozen=True)
class STTFinalTranscriptEvent:
    """Final normalized transcript for an utterance."""

    text: str
    provider: str
    is_valid: bool
    stt_ms: float
    language: Optional[str] = None
    language_confidence: Optional[float] = None
    duration_seconds: Optional[float] = None
    failure_reason: Optional[str] = None
    utterance_idx: Optional[int] = None
    is_sanitized: bool = True
    raw_text: str = field(default="", repr=False)
    event_type: Literal["transcript.final"] = "transcript.final"


@dataclass(frozen=True)
class STTErrorEvent:
    """Normalized provider or adapter error event."""

    code: str
    message: str
    provider: str
    recoverable: bool = True
    retryable: bool = True
    status_code: Optional[int] = None
    event_type: Literal["stt.error"] = "stt.error"


@dataclass(frozen=True)
class STTSessionEndedEvent:
    """Emitted when a provider STT session finishes or closes cleanly."""

    provider: str
    reason: str = "completed"
    audio_duration_s: Optional[float] = None
    event_type: Literal["stt.session.ended"] = "stt.session.ended"


STTStreamEvent = Union[
    STTSessionStartedEvent,
    STTPartialTranscriptEvent,
    STTFinalTranscriptEvent,
    STTErrorEvent,
    STTSessionEndedEvent,
]


@dataclass(frozen=True)
class STTTranscriptHandoff:
    """Explicit normalized handoff emitted on final transcript for Milestone 23 LLM routing."""

    session_id: str
    turn_id: str
    generation_id: int
    provider: str
    mode: STTMode
    text: str
    is_valid: bool
    language: Optional[str]
    duration_seconds: Optional[float]
    stt_ms: float
    failure_reason: Optional[str] = None
    raw_text: str = field(default="", repr=False)

    @property
    def orchestrator_text(self) -> str:
        """Internal-only unsanitized text for orchestrator/auth extraction (never logged/emitted)."""
        return self.raw_text if self.raw_text else self.text


class STTConfigurationError(ValueError):
    """Raised when a requested STT provider is unknown or missing credentials."""

    def __init__(self, code: str, message: str, *, provider: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.provider = provider


class STTCapabilityError(ValueError):
    """Raised when a requested mode/capability is unsupported by the selected STT provider."""

    def __init__(self, code: str, message: str, *, provider: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.provider = provider
