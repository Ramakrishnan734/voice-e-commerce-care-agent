"""Public exports for VoiceCare v2 streaming TTS subsystem."""

from app.services.streaming.tts.audio_framer import FramedAudioChunk, PCM16AudioFramer
from app.services.streaming.tts.base import (
    StreamingTTSProvider,
    StreamingTTSSession,
    TTSSessionConfig,
)
from app.services.streaming.tts.clause_buffer import SentenceClauseBuffer
from app.services.streaming.tts.events import (
    CODEC_ID_TO_NAME,
    CODEC_ID_TO_SAMPLE_RATE,
    CODEC_NAME_TO_ID,
    VOICE_ID_RE,
    TTSAlignmentEvent,
    TTSAudioChunkEvent,
    TTSCapabilities,
    TTSCapabilityError,
    TTSConfigurationError,
    TTSErrorCode,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSSessionStartedEvent,
    TTSStreamEvent,
    TTSVoiceValidationError,
    validate_voice_id,
)
from app.services.streaming.tts.providers import (
    ElevenLabsStreamingTTSProvider,
    ElevenLabsStreamingTTSSession,
    MockStreamingTTSProvider,
    MockStreamingTTSSession,
)
from app.services.streaming.tts.router import (
    TTSProviderRouter,
    TTSRouteDecision,
    create_tts_provider_router,
)

__all__ = [
    "CODEC_ID_TO_NAME",
    "CODEC_ID_TO_SAMPLE_RATE",
    "CODEC_NAME_TO_ID",
    "VOICE_ID_RE",
    "ElevenLabsStreamingTTSProvider",
    "ElevenLabsStreamingTTSSession",
    "FramedAudioChunk",
    "MockStreamingTTSProvider",
    "MockStreamingTTSSession",
    "PCM16AudioFramer",
    "SentenceClauseBuffer",
    "StreamingTTSProvider",
    "StreamingTTSSession",
    "TTSAlignmentEvent",
    "TTSAudioChunkEvent",
    "TTSCapabilities",
    "TTSCapabilityError",
    "TTSConfigurationError",
    "TTSErrorCode",
    "TTSErrorEvent",
    "TTSProviderRouter",
    "TTSRouteDecision",
    "TTSSessionConfig",
    "TTSSessionEndEvent",
    "TTSSessionStartedEvent",
    "TTSStreamEvent",
    "TTSVoiceValidationError",
    "create_tts_provider_router",
    "validate_voice_id",
]
