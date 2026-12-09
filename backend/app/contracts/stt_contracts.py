"""Pydantic contracts and domain exceptions for the Speech-to-Text (STT) pipeline."""

from typing import Literal, Optional

from pydantic import BaseModel

STTFailureReason = Literal[
    "empty_audio",
    "audio_too_small",
    "audio_too_large",
    "unsupported_mime_type",
    "empty_transcript",
    "silence_detected",
    "low_confidence",
    "hallucination_filtered",
    "provider_error",
]

DEFAULT_STT_RETRY_PROMPT = "I didn't catch that clearly. Could you please speak again?"


class STTResult(BaseModel):
    """Normalized transcription result returned by any `STTService` implementation."""

    text: str = ""
    is_valid: bool
    failure_reason: Optional[STTFailureReason] = None
    retry_prompt: Optional[str] = None
    avg_logprob: Optional[float] = None
    no_speech_prob: Optional[float] = None
    language: Optional[str] = None
    duration_seconds: Optional[float] = None
    latency_ms: float = 0.0


class ValidatedAudio(BaseModel):
    """Pre-STT validated audio payload ready for provider submission."""

    audio_bytes: bytes
    filename: str
    content_type: str
    size_bytes: int
    validation_latency_ms: float


class AudioValidationError(Exception):
    """Raised when uploaded audio fails pre-STT size or MIME validation."""

    def __init__(
        self,
        code: STTFailureReason,
        message: str,
        retry_prompt: str = DEFAULT_STT_RETRY_PROMPT,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_prompt = retry_prompt


class STTProviderError(Exception):
    """Raised when the external STT provider fails, times out, or returns invalid output."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: Optional[int] = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
