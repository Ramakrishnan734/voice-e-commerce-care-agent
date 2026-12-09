"""Text-to-Speech service package exports."""

from app.contracts.voice_contracts import TTSProviderError, TTSResult
from app.services.tts.base import TTSService, sanitize_text_for_tts
from app.services.tts.elevenlabs_tts import ElevenLabsTTSService, create_tts_service

__all__ = [
    "ElevenLabsTTSService",
    "TTSProviderError",
    "TTSResult",
    "TTSService",
    "create_tts_service",
    "sanitize_text_for_tts",
]
