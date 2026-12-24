"""Provider-independent streaming STT abstraction, events, and router."""

from app.services.streaming.stt.base import (
    StreamingSTTProvider,
    StreamingSTTSession,
    STTSessionConfig,
    pcm16_to_wav_bytes,
)
from app.services.streaming.stt.events import (
    AudioFormatSpec,
    STTCapabilities,
    STTCapabilityError,
    STTConfigurationError,
    STTErrorEvent,
    STTEventType,
    STTFinalTranscriptEvent,
    STTMode,
    STTModeRequest,
    STTPartialTranscriptEvent,
    STTSessionEndedEvent,
    STTSessionStartedEvent,
    STTStreamEvent,
    STTTranscriptHandoff,
)
from app.services.streaming.stt.router import (
    STTProviderRouter,
    STTRouteDecision,
    create_stt_provider_router,
)

__all__ = [
    "AudioFormatSpec",
    "STTCapabilities",
    "STTCapabilityError",
    "STTConfigurationError",
    "STTErrorEvent",
    "STTEventType",
    "STTFinalTranscriptEvent",
    "STTMode",
    "STTModeRequest",
    "STTPartialTranscriptEvent",
    "STTProviderRouter",
    "STTRouteDecision",
    "STTSessionConfig",
    "STTSessionEndedEvent",
    "STTSessionStartedEvent",
    "STTStreamEvent",
    "STTTranscriptHandoff",
    "StreamingSTTProvider",
    "StreamingSTTSession",
    "create_stt_provider_router",
    "pcm16_to_wav_bytes",
]
