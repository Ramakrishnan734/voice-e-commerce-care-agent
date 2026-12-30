"""Normalized events, capability metadata, codec maps, and error types for streaming TTS."""

from dataclasses import dataclass
import re
from typing import Any, Literal, Optional, Union

from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
)

VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

CODEC_NAME_TO_ID: dict[str, int] = {
    "pcm_s16le_24k": CODEC_PCM_S16LE_24K,
    "pcm_s16le_16k": CODEC_PCM_S16LE_16K,
    "pcm_s16le_8k": CODEC_PCM_S16LE_8K,
    "mp3": CODEC_MP3,
}
CODEC_ID_TO_NAME: dict[int, str] = {v: k for k, v in CODEC_NAME_TO_ID.items()}
CODEC_ID_TO_SAMPLE_RATE: dict[int, int] = {
    CODEC_PCM_S16LE_24K: 24000,
    CODEC_PCM_S16LE_16K: 16000,
    CODEC_PCM_S16LE_8K: 8000,
    CODEC_MP3: 44100,
}

TTSErrorCode = Literal[
    "tts_not_configured",
    "tts_connect_timeout",
    "tts_first_audio_timeout",
    "tts_stream_timeout",
    "tts_auth_error",
    "tts_quota_exhausted",
    "tts_rate_limited",
    "tts_upstream_error",
    "tts_invalid_codec",
    "tts_protocol_error",
    "tts_empty_audio",
    "tts_downlink_backpressure",
    "tts_cancelled",
]


class TTSConfigurationError(ValueError):
    """Raised when a requested TTS provider is unknown or missing configuration."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TTSCapabilityError(ValueError):
    """Raised when a requested TTS codec or capability is invalid or unsupported."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TTSVoiceValidationError(ValueError):
    """Raised when a TTS voice identifier violates the strict safe allowlist pattern."""

    def __init__(
        self,
        message: str = "tts_voice_id must match ^[A-Za-z0-9_-]{1,64}$.",
        code: str = "invalid_tts_voice_id",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_voice_id(voice_id: Any) -> str:
    """Validate and return a safe TTS voice identifier (prevents URL path injection)."""
    if not isinstance(voice_id, str) or not VOICE_ID_RE.fullmatch(voice_id):
        raise TTSVoiceValidationError()
    return voice_id


@dataclass(frozen=True)
class TTSCapabilities:
    """Explicit capability metadata exposed by a streaming TTS adapter."""

    provider_name: str
    model_name: str
    supports_streaming_input: bool
    supports_streaming_output: bool
    supports_alignment: bool
    supports_server_cancel: bool
    supported_codecs: tuple[int, ...]
    supported_sample_rates: tuple[int, ...]
    max_chars_per_message: int
    sample_rate_by_codec: tuple[tuple[int, int], ...] = ()

    def sample_rate_for_codec(self, codec_id: int) -> int:
        """Return provider-specific sample rate for `codec_id`, else global codec default."""
        for mapped_codec, mapped_rate in self.sample_rate_by_codec:
            if mapped_codec == codec_id:
                return mapped_rate
        return CODEC_ID_TO_SAMPLE_RATE[codec_id]

    def to_dict(self) -> dict[str, Any]:
        """Serialize safe public capability metadata (zero secrets or URLs)."""
        return {
            "provider_name": self.provider_name,
            "model_name": self.model_name,
            "supports_streaming_input": self.supports_streaming_input,
            "supports_streaming_output": self.supports_streaming_output,
            "supports_alignment": self.supports_alignment,
            "supports_server_cancel": self.supports_server_cancel,
            "supported_codecs": [
                CODEC_ID_TO_NAME.get(c, str(c)) for c in self.supported_codecs
            ],
            "supported_sample_rates": list(self.supported_sample_rates),
            "max_chars_per_message": self.max_chars_per_message,
        }


@dataclass(frozen=True)
class TTSSessionStartedEvent:
    """Emitted once when a streaming TTS provider session initializes."""

    provider: str
    model: str
    codec: int
    sample_rate: int
    voice_id: Optional[str]
    event_type: str = "tts.session_started"


@dataclass(frozen=True)
class TTSAudioChunkEvent:
    """One raw audio chunk emitted by a streaming TTS provider."""

    audio_bytes: bytes
    codec: int
    sample_rate: int
    chunk_index: int
    is_final_chunk: bool = False
    event_type: str = "tts.audio_chunk"


@dataclass(frozen=True)
class TTSAlignmentEvent:
    """Optional character-level timing metadata synchronized with audio."""

    chars: tuple[str, ...]
    start_times_ms: tuple[int, ...]
    durations_ms: tuple[int, ...]
    offset_chars: int = 0
    normalized: bool = False
    event_type: str = "tts.alignment"


@dataclass(frozen=True)
class TTSSessionEndEvent:
    """Terminal marker emitted when the TTS provider completes audio output."""

    total_bytes: int
    provider_chunks: int
    finish_reason: str = "completed"
    event_type: str = "tts.session_end"


@dataclass(frozen=True)
class TTSErrorEvent:
    """Normalized non-secret error emitted by a streaming TTS session."""

    code: TTSErrorCode
    message: str
    retryable: bool
    status_code: Optional[int] = None
    retry_after_seconds: Optional[float] = None
    event_type: str = "tts.error"


TTSStreamEvent = Union[
    TTSSessionStartedEvent,
    TTSAudioChunkEvent,
    TTSAlignmentEvent,
    TTSSessionEndEvent,
    TTSErrorEvent,
]
