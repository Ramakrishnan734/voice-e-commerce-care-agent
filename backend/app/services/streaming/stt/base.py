"""Abstract interfaces and PCM16-to-WAV utility for streaming & batch STT adapters."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
import io
from typing import Optional
import wave

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.stt.events import STTCapabilities, STTStreamEvent


@dataclass(frozen=True)
class STTSessionConfig:
    """Per-utterance / per-stream configuration passed to an STT provider adapter."""

    session_id: str
    turn_id: str
    generation_id: int
    sample_rate: int = 16000
    channels: int = 1
    encoding: str = "pcm_s16le"
    language: Optional[str] = None
    mode: Optional[str] = None
    keyterms: tuple[str, ...] = ()


class StreamingSTTSession(ABC):
    """Abstract lifecycle for one cancellation-aware STT recognition session."""

    @property
    @abstractmethod
    def capabilities(self) -> STTCapabilities:
        """Return honest capability metadata for this session's provider."""

    @property
    @abstractmethod
    def is_closed(self) -> bool:
        """Return True once the session has been cancelled or closed."""

    @abstractmethod
    async def start(self) -> None:
        """Open provider resources (socket/state) before sending audio."""

    @abstractmethod
    async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
        """Forward a chunk of PCM16 little-endian audio (and optionally finalize on EOS)."""

    @abstractmethod
    async def finish_input(self) -> None:
        """Signal end of utterance input so the provider finalizes the transcript."""

    @abstractmethod
    def events(self) -> AsyncIterator[STTStreamEvent]:
        """Async iterator yielding normalized `STTStreamEvent` items."""

    @abstractmethod
    async def cancel(self, reason: str = "cancelled") -> None:
        """Immediately cancel in-flight recognition and suppress late transcripts."""

    @abstractmethod
    async def close(self) -> None:
        """Idempotently release all provider tasks, buffers, and network handles."""


class StreamingSTTProvider(ABC):
    """Factory abstraction for a streaming or batch-adapted STT provider."""

    provider_name: str = "base"

    @property
    @abstractmethod
    def capabilities(self) -> STTCapabilities:
        """Return honest capability metadata advertised by this provider."""

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when required credentials are present and non-placeholder."""

    @abstractmethod
    def create_session(
        self,
        config: STTSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> StreamingSTTSession:
        """Create a new per-turn/per-stream recognition session."""


def pcm16_to_wav_bytes(
    pcm_bytes: bytes,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
) -> bytes:
    """Wrap raw little-endian Int16 PCM samples in a valid RIFF/WAVE container."""
    if len(pcm_bytes) % 2 != 0:
        raise ValueError(f"PCM16 byte length must be even, got {len(pcm_bytes)}.")
    if sample_rate <= 0:
        raise ValueError(f"sample_rate must be positive, got {sample_rate}.")
    if channels < 1:
        raise ValueError(f"channels must be >= 1, got {channels}.")

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()
