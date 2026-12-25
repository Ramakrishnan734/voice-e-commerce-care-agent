"""PCM16 even-byte carry framer and MP3 passthrough slicer for binary 0x02 downlink."""

from dataclasses import dataclass
import logging
from typing import Optional

from app.services.streaming.protocol import (
    CODEC_MP3,
    FLAG_FIRST_AUDIO_CHUNK,
    MAX_BINARY_PAYLOAD_BYTES,
    PCM16_CODECS,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FramedAudioChunk:
    """One validated downlink binary audio payload ready for 16-byte v2.0 framing."""

    payload: bytes
    flags: int
    chunk_index: int


class PCM16AudioFramer:
    """Frames arbitrary provider audio chunks into aligned `<= max_payload_bytes` frames.

    - PCM16 codecs (`0x01`, `0x02`, `0x04`):
      - Maintains a 1-byte odd-length carry buffer so `misaligned_pcm_payload` never fires.
      - Fast-flushes chunk 0 (`FLAG_FIRST_AUDIO_CHUNK`) as soon as `>= first_chunk_ms` (20 ms)
        is buffered (or on `flush_final()` if total utterance is shorter than 20 ms).
      - Steady-state chunk sizing uses `chunk_ms` (default 40 ms), capped at even `<= max_payload_bytes`.
    - MP3 (`0x03`): passthrough sliced strictly `<= max_payload_bytes`.
    """

    def __init__(
        self,
        *,
        codec: int,
        sample_rate: int,
        chunk_ms: int = 40,
        first_chunk_ms: int = 20,
        max_payload_bytes: int = MAX_BINARY_PAYLOAD_BYTES,
    ) -> None:
        if max_payload_bytes < 2:
            raise ValueError("max_payload_bytes must be >= 2")
        self.codec = codec
        self.sample_rate = sample_rate
        self.chunk_ms = chunk_ms
        self.first_chunk_ms = first_chunk_ms
        self._is_pcm16 = codec in PCM16_CODECS
        self._max_payload_bytes = (
            max_payload_bytes - (max_payload_bytes % 2)
            if self._is_pcm16
            else max_payload_bytes
        )
        if self._is_pcm16:
            first_bytes = (sample_rate * 2 * first_chunk_ms) // 1000
            steady_bytes = (sample_rate * 2 * chunk_ms) // 1000
            first_bytes = max(2, first_bytes - (first_bytes % 2))
            steady_bytes = max(2, steady_bytes - (steady_bytes % 2))
            self._first_chunk_bytes = min(first_bytes, self._max_payload_bytes)
            self._steady_chunk_bytes = min(steady_bytes, self._max_payload_bytes)
        else:
            self._first_chunk_bytes = self._max_payload_bytes
            self._steady_chunk_bytes = self._max_payload_bytes

        self._buffer: bytearray = bytearray()
        self._carry: bytes = b""
        self.chunks_emitted: int = 0
        self.total_bytes_emitted: int = 0
        self.orphan_bytes_dropped: int = 0

    @property
    def audio_duration_ms(self) -> Optional[float]:
        """Return exact PCM16 duration in ms, or None for compressed codecs like MP3."""
        if not self._is_pcm16 or self.sample_rate <= 0:
            return None
        return round((self.total_bytes_emitted / (self.sample_rate * 2)) * 1000.0, 2)

    def _make_chunk(self, payload: bytes) -> FramedAudioChunk:
        idx = self.chunks_emitted
        flags = FLAG_FIRST_AUDIO_CHUNK if idx == 0 else 0x00
        self.chunks_emitted += 1
        self.total_bytes_emitted += len(payload)
        return FramedAudioChunk(payload=payload, flags=flags, chunk_index=idx)

    def feed(self, audio_bytes: bytes) -> list[FramedAudioChunk]:
        """Ingest raw provider audio bytes and return ready aligned frames."""
        if not audio_bytes:
            return []

        if self.codec == CODEC_MP3:
            out: list[FramedAudioChunk] = []
            offset = 0
            total = len(audio_bytes)
            while offset < total:
                piece = audio_bytes[offset : offset + self._max_payload_bytes]
                out.append(self._make_chunk(piece))
                offset += len(piece)
            return out

        data = self._carry + audio_bytes if self._carry else audio_bytes
        self._carry = b""
        if len(data) % 2 != 0:
            self._carry = data[-1:]
            data = data[:-1]
        if data:
            self._buffer.extend(data)

        out = []
        while True:
            target = (
                self._first_chunk_bytes
                if self.chunks_emitted == 0
                else self._steady_chunk_bytes
            )
            if len(self._buffer) < target:
                break
            piece = bytes(self._buffer[:target])
            del self._buffer[:target]
            out.append(self._make_chunk(piece))
        return out

    def flush_final(self) -> list[FramedAudioChunk]:
        """Flush remaining buffered audio at provider EOS (drops orphan 1-byte PCM tail)."""
        out: list[FramedAudioChunk] = []
        if self._is_pcm16:
            if self._carry:
                self.orphan_bytes_dropped += len(self._carry)
                logger.warning(
                    "Dropped orphan odd PCM16 trailing byte at TTS EOS",
                    extra={
                        "event": "tts.orphan_pcm_byte_dropped",
                        "data": {"codec": self.codec, "dropped_bytes": len(self._carry)},
                    },
                )
                self._carry = b""
            while self._buffer:
                take = min(len(self._buffer), self._max_payload_bytes)
                take -= take % 2
                if take < 2:
                    break
                piece = bytes(self._buffer[:take])
                del self._buffer[:take]
                out.append(self._make_chunk(piece))
        return out
