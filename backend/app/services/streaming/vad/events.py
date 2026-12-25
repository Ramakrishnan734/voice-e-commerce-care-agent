"""Normalized events, states, and errors for VoiceCare v2 local VAD & endpointing."""

from dataclasses import dataclass
from enum import Enum
from typing import Literal, Union

VADEndReason = Literal["silence", "max_utterance", "manual_eos", "short_utterance_rejected"]


class VADState(str, Enum):
    """Approved endpointing state machine states."""

    IDLE = "IDLE"
    PENDING_SPEECH = "PENDING_SPEECH"
    SPEAKING = "SPEAKING"
    TRAILING_SILENCE = "TRAILING_SILENCE"


@dataclass(frozen=True)
class VADInferenceResult:
    """Single-window output from a local VAD engine."""

    probability: float
    inference_ms: float
    sample_rate: int
    num_samples: int


@dataclass(frozen=True)
class VADSpeechStartEvent:
    """Emitted once speech onset debounce (`min_speech_ms`) is confirmed."""

    probability: float
    frame_seq: int
    vad_onset_ms: float
    preroll_pcm: tuple[bytes, ...]
    inference_ms: float
    event_type: Literal["vad.speech_start"] = "vad.speech_start"
    pending_probabilities: tuple[float, ...] = ()


@dataclass(frozen=True)
class VADSpeechContinueEvent:
    """Emitted for each ordered PCM16 window belonging to an active utterance."""

    pcm_bytes: bytes
    probability: float
    frame_seq: int
    speech_duration_ms: float
    inference_ms: float
    event_type: Literal["vad.speech_continue"] = "vad.speech_continue"


@dataclass(frozen=True)
class VADSpeechEndEvent:
    """Emitted when an utterance endpoints, hits max length, flushes EOS, or is rejected."""

    speech_duration_ms: float
    silence_duration_ms: float
    vad_endpoint_ms: float
    reason: VADEndReason
    is_valid_utterance: bool = True
    trailing_pcm: bytes = b""
    event_type: Literal["vad.speech_end"] = "vad.speech_end"


@dataclass(frozen=True)
class VADAudioRejectedEvent:
    """Emitted when an incoming PCM16 chunk fails framing/format validation."""

    code: str
    message: str
    frame_seq: int
    event_type: Literal["vad.audio_rejected"] = "vad.audio_rejected"


@dataclass(frozen=True)
class VADErrorEvent:
    """Emitted when local VAD inference encounters a recoverable runtime error."""

    code: str
    message: str
    recoverable: bool = True
    event_type: Literal["vad.error"] = "vad.error"


@dataclass(frozen=True)
class VADResetEvent:
    """Emitted when VAD recurrent state and framing buffers are reset."""

    reason: str
    event_type: Literal["vad.reset"] = "vad.reset"


VADEvent = Union[
    VADSpeechStartEvent,
    VADSpeechContinueEvent,
    VADSpeechEndEvent,
    VADAudioRejectedEvent,
    VADErrorEvent,
    VADResetEvent,
]


class VADInitializationError(RuntimeError):
    """Raised when the local ONNX VAD model is missing, corrupt, or incompatible."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class VADAudioError(ValueError):
    """Raised when incoming PCM16 audio violates VAD framing constraints."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class VADInferenceError(RuntimeError):
    """Raised when local VAD inference fails for a single window."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
