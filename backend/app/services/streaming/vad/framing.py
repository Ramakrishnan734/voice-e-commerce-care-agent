"""Bounded PCM16 audio windowing and chronological pre-roll buffer for Silero VAD."""

from collections import deque
from dataclasses import dataclass
import math
from typing import Optional

from app.services.streaming.vad.events import VADAudioError

SUPPORTED_SAMPLE_RATES: tuple[int, ...] = (8000, 16000)
BYTES_PER_SAMPLE = 2
WINDOW_DURATION_MS = 32.0


def window_samples_for_rate(sample_rate: int) -> int:
    """Return Silero VAD v6.3 native window sample count for `sample_rate`."""
    if sample_rate == 16000:
        return 512
    if sample_rate == 8000:
        return 256
    raise VADAudioError(
        "unsupported_sample_rate",
        f"VAD supports sample rates {SUPPORTED_SAMPLE_RATES}, got {sample_rate}.",
    )


def window_bytes_for_rate(sample_rate: int) -> int:
    """Return byte length of one mono Int16 PCM window for `sample_rate`."""
    return window_samples_for_rate(sample_rate) * BYTES_PER_SAMPLE


@dataclass(frozen=True)
class PCM16Window:
    """One exact-size mono little-endian Int16 PCM frame ready for VAD inference."""

    pcm_bytes: bytes
    sample_rate: int
    num_samples: int
    duration_ms: float
    frame_seq: int
    window_index: int


class PCM16WindowFramer:
    """Slices arbitrary PCM16 chunks into exact 32 ms Silero windows with bounded pre-roll.

    Guarantees:
    - Strict sample-rate (`8000`/`16000`), even-byte, and per-chunk size validation.
    - Carry buffer is strictly smaller than one window (`< 1024 B` @ 16 kHz / `< 512 B` @ 8 kHz).
    - Pre-roll deque is bounded by `ceil(preroll_ms / 32)` windows (`8` = `8 KiB` @ 256 ms/16 kHz).
    """

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        preroll_ms: int = 256,
        max_chunk_bytes: int = 65536,
    ) -> None:
        if sample_rate not in SUPPORTED_SAMPLE_RATES:
            raise VADAudioError(
                "unsupported_sample_rate",
                f"VAD supports sample rates {SUPPORTED_SAMPLE_RATES}, got {sample_rate}.",
            )
        if preroll_ms < 0:
            raise ValueError("preroll_ms must be >= 0")
        if max_chunk_bytes < 2 or max_chunk_bytes % 2 != 0:
            raise ValueError("max_chunk_bytes must be an even integer >= 2")

        self._sample_rate = sample_rate
        self._preroll_ms = preroll_ms
        self._max_chunk_bytes = max_chunk_bytes
        self._carry = bytearray()
        self._preroll_max_windows = math.ceil(preroll_ms / WINDOW_DURATION_MS) if preroll_ms > 0 else 0
        self._preroll: deque[PCM16Window] = deque(maxlen=self._preroll_max_windows or 1)
        self._window_index = 0

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def window_samples(self) -> int:
        return window_samples_for_rate(self._sample_rate)

    @property
    def window_bytes(self) -> int:
        return self.window_samples * BYTES_PER_SAMPLE

    @property
    def carry_size_bytes(self) -> int:
        return len(self._carry)

    @property
    def preroll_window_count(self) -> int:
        return len(self._preroll) if self._preroll_max_windows > 0 else 0

    def feed(self, pcm_bytes: bytes, *, sample_rate: Optional[int] = None, frame_seq: int = 0) -> tuple[list[PCM16Window], bool]:
        """Validate and slice `pcm_bytes` into exact 32 ms windows.

        Returns `(windows, sample_rate_changed)`. When `sample_rate_changed` is True,
        prior carry and pre-roll buffers are discarded before framing the new rate.
        """
        target_sr = self._sample_rate if sample_rate is None else sample_rate
        if target_sr not in SUPPORTED_SAMPLE_RATES:
            raise VADAudioError(
                "unsupported_sample_rate",
                f"VAD supports sample rates {SUPPORTED_SAMPLE_RATES}, got {target_sr}.",
            )
        if not isinstance(pcm_bytes, (bytes, bytearray, memoryview)):
            raise VADAudioError("invalid_audio_type", "PCM audio chunk must be bytes-like.")

        raw = pcm_bytes if type(pcm_bytes) is bytes else bytes(pcm_bytes)
        if len(raw) > self._max_chunk_bytes:
            raise VADAudioError(
                "oversized_audio_chunk",
                f"Audio chunk size {len(raw)} exceeds max_chunk_bytes={self._max_chunk_bytes}.",
            )
        if len(raw) % BYTES_PER_SAMPLE != 0:
            raise VADAudioError(
                "misaligned_pcm_payload",
                f"PCM16 byte length must be even, got {len(raw)}.",
            )

        rate_changed = False
        if target_sr != self._sample_rate:
            self._sample_rate = target_sr
            self._carry.clear()
            self._preroll.clear()
            rate_changed = True

        if not raw:
            return [], rate_changed

        win_samples = window_samples_for_rate(self._sample_rate)
        win_bytes = win_samples * BYTES_PER_SAMPLE

        # Fast Path 1: exact single aligned window with empty carry (zero copy).
        if not self._carry and len(raw) == win_bytes:
            self._window_index += 1
            return (
                [
                    PCM16Window(
                        pcm_bytes=raw,
                        sample_rate=self._sample_rate,
                        num_samples=win_samples,
                        duration_ms=WINDOW_DURATION_MS,
                        frame_seq=frame_seq,
                        window_index=self._window_index,
                    )
                ],
                rate_changed,
            )

        # Fast Path 2: multi-window burst with empty carry — slice directly from raw.
        if not self._carry and len(raw) > win_bytes:
            windows: list[PCM16Window] = []
            offset = 0
            total = len(raw)
            while offset + win_bytes <= total:
                self._window_index += 1
                windows.append(
                    PCM16Window(
                        pcm_bytes=raw[offset : offset + win_bytes],
                        sample_rate=self._sample_rate,
                        num_samples=win_samples,
                        duration_ms=WINDOW_DURATION_MS,
                        frame_seq=frame_seq,
                        window_index=self._window_index,
                    )
                )
                offset += win_bytes
            if offset < total:
                self._carry.extend(raw[offset:])
            return windows, rate_changed

        self._carry.extend(raw)
        windows = []
        offset = 0
        total = len(self._carry)
        while offset + win_bytes <= total:
            chunk = bytes(self._carry[offset : offset + win_bytes])
            self._window_index += 1
            windows.append(
                PCM16Window(
                    pcm_bytes=chunk,
                    sample_rate=self._sample_rate,
                    num_samples=win_samples,
                    duration_ms=WINDOW_DURATION_MS,
                    frame_seq=frame_seq,
                    window_index=self._window_index,
                )
            )
            offset += win_bytes

        if offset == total:
            self._carry.clear()
        elif offset > 0:
            del self._carry[:offset]

        return windows, rate_changed

    def push_preroll(self, window: PCM16Window) -> None:
        """Store a non-speech window in the bounded chronological pre-roll ring."""
        if self._preroll_max_windows <= 0:
            return
        self._preroll.append(window)

    def drain_preroll(self) -> list[PCM16Window]:
        """Return and clear buffered pre-roll windows in chronological order."""
        if self._preroll_max_windows <= 0:
            self._preroll.clear()
            return []
        items = list(self._preroll)
        self._preroll.clear()
        return items

    def drain_carry(self) -> bytes:
        """Return and clear any sub-window trailing PCM16 bytes on manual EOS."""
        if not self._carry:
            return b""
        trailing = bytes(self._carry)
        self._carry.clear()
        return trailing

    def reconfigure(self, *, preroll_ms: int) -> None:
        """Resize the pre-roll ring buffer and clear stale audio."""
        if preroll_ms < 0:
            raise ValueError("preroll_ms must be >= 0")
        self._preroll_ms = preroll_ms
        self._preroll_max_windows = math.ceil(preroll_ms / WINDOW_DURATION_MS) if preroll_ms > 0 else 0
        self._preroll = deque(maxlen=self._preroll_max_windows or 1)
        self._carry.clear()

    def clear_preroll(self) -> None:
        """Discard buffered pre-roll windows while preserving unconsumed sub-window carry."""
        self._preroll.clear()

    def reset(self) -> None:
        """Discard carry and pre-roll buffers without changing configured sample rate."""
        self._carry.clear()
        self._preroll.clear()
