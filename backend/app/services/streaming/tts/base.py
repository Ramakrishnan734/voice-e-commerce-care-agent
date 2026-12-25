"""Provider-independent ABCs and session config for VoiceCare v2 streaming TTS."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Optional

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.protocol import CODEC_PCM_S16LE_24K
from app.services.streaming.tts.events import TTSCapabilities, TTSStreamEvent


@dataclass(frozen=True)
class TTSSessionConfig:
    """Per-turn streaming TTS session configuration."""

    session_id: str
    turn_id: str
    response_id: str
    generation_id: int
    voice_id: str
    language: str = "en"
    codec: int = CODEC_PCM_S16LE_24K
    sample_rate: int = 24000
    emit_alignment: bool = False


class StreamingTTSSession(ABC):
    """Lifecycle contract for one turn-scoped streaming TTS session."""

    @property
    @abstractmethod
    def capabilities(self) -> TTSCapabilities:
        """Return provider capability metadata."""

    @property
    @abstractmethod
    def is_closed(self) -> bool:
        """Return True once the session is cancelled or closed."""

    @abstractmethod
    async def start(self) -> None:
        """Initialize the upstream TTS stream."""

    @abstractmethod
    async def send_text(self, text: str, *, flush: bool = False) -> None:
        """Send one normalized text clause to synthesize incrementally."""

    @abstractmethod
    async def finish_input(self) -> None:
        """Signal end-of-text input and flush remaining audio from provider."""

    @abstractmethod
    def events(self) -> AsyncIterator[TTSStreamEvent]:
        """Yield normalized `TTSStreamEvent` items until completion or error."""

    @abstractmethod
    async def cancel(self, reason: str = "cancelled") -> None:
        """Idempotently abort synthesis and release upstream resources."""

    @abstractmethod
    async def close(self) -> None:
        """Idempotently close the session and release upstream resources."""


class StreamingTTSProvider(ABC):
    """Factory abstraction for pluggable streaming TTS providers."""

    @property
    @abstractmethod
    def capabilities(self) -> TTSCapabilities:
        """Return provider capability metadata."""

    @property
    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when credentials/runtime prerequisites are satisfied."""

    @abstractmethod
    def create_session(
        self,
        config: TTSSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> StreamingTTSSession:
        """Create a new turn-scoped `StreamingTTSSession`."""

    @abstractmethod
    async def close(self) -> None:
        """Close provider-level clients and drain pending cleanup tasks."""
