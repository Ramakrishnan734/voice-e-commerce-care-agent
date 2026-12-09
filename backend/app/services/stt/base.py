"""Abstract Speech-to-Text service interface for swappable STT providers."""

from abc import ABC, abstractmethod
from typing import Optional

from app.contracts.stt_contracts import (
    AudioValidationError,
    STTProviderError,
    STTResult,
    ValidatedAudio,
)

__all__ = [
    "AudioValidationError",
    "STTProviderError",
    "STTResult",
    "STTService",
    "ValidatedAudio",
]


class STTService(ABC):
    """Abstract interface implemented by all speech-to-text providers."""

    provider_name: str = "base"

    @abstractmethod
    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "audio.webm",
        content_type: Optional[str] = None,
    ) -> STTResult:
        """Validate and transcribe an audio clip into an `STTResult`."""
