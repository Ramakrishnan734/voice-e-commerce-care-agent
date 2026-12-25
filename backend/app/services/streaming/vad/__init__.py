"""Local CPU Silero VAD v6.3 ONNX & endpointing package for VoiceCare v2."""

from app.services.streaming.vad.barge_in import (
    BargeInConfig,
    BargeInDecision,
    BargeInGate,
)
from app.services.streaming.vad.base import (
    MockVADEngine,
    MockVADSessionState,
    VADEngine,
    VADSessionState,
)
from app.services.streaming.vad.endpointing import EndpointingConfig, EndpointingStateMachine
from app.services.streaming.vad.events import (
    VADAudioError,
    VADAudioRejectedEvent,
    VADEndReason,
    VADErrorEvent,
    VADEvent,
    VADInferenceError,
    VADInferenceResult,
    VADInitializationError,
    VADResetEvent,
    VADSpeechContinueEvent,
    VADSpeechEndEvent,
    VADSpeechStartEvent,
    VADState,
)
from app.services.streaming.vad.framing import (
    PCM16Window,
    PCM16WindowFramer,
    SUPPORTED_SAMPLE_RATES,
    WINDOW_DURATION_MS,
    window_bytes_for_rate,
    window_samples_for_rate,
)
from app.services.streaming.vad.silero_onnx import (
    SILERO_VAD_V6_3_SHA256,
    SileroONNXVADEngine,
    SileroVADSessionState,
    resolve_vad_model_path,
    verify_model_file,
)

__all__ = [
    "BargeInConfig",
    "BargeInDecision",
    "BargeInGate",
    "EndpointingConfig",
    "EndpointingStateMachine",
    "MockVADEngine",
    "MockVADSessionState",
    "PCM16Window",
    "PCM16WindowFramer",
    "SILERO_VAD_V6_3_SHA256",
    "SUPPORTED_SAMPLE_RATES",
    "SileroONNXVADEngine",
    "SileroVADSessionState",
    "VADAudioError",
    "VADAudioRejectedEvent",
    "VADEndReason",
    "VADEngine",
    "VADErrorEvent",
    "VADEvent",
    "VADInferenceError",
    "VADInferenceResult",
    "VADInitializationError",
    "VADResetEvent",
    "VADSessionState",
    "VADSpeechContinueEvent",
    "VADSpeechEndEvent",
    "VADSpeechStartEvent",
    "VADState",
    "WINDOW_DURATION_MS",
    "resolve_vad_model_path",
    "verify_model_file",
    "window_bytes_for_rate",
    "window_samples_for_rate",
]
