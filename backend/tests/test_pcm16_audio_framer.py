"""Unit tests for PCM16AudioFramer (even-byte carry, fast first chunk, slicing, MP3)."""

import pytest

from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
    FLAG_FIRST_AUDIO_CHUNK,
)
from app.services.streaming.tts.audio_framer import PCM16AudioFramer


def test_odd_byte_carry_across_first_and_subsequent_chunks() -> None:
    framer = PCM16AudioFramer(
        codec=CODEC_PCM_S16LE_24K,
        sample_rate=24000,
        chunk_ms=40,
        first_chunk_ms=20,
    )
    # 960 B threshold for first 20 ms @ 24 kHz; feed 961 B (odd!)
    c1 = framer.feed(b"\x01\x02" * 480 + b"\xaa")
    assert len(c1) == 1
    assert c1[0].flags == FLAG_FIRST_AUDIO_CHUNK
    assert len(c1[0].payload) == 960
    assert c1[0].chunk_index == 0

    # Next chunk starts with carried byte 0xAA, making steady-state 1920 B even chunk
    c2 = framer.feed(b"\xbb" + b"\x03\x04" * 959 + b"\x05")
    assert len(c2) == 1
    assert c2[0].flags == 0x00
    assert len(c2[0].payload) == 1920
    assert c2[0].payload[:2] == b"\xaa\xbb"
    assert c2[0].chunk_index == 1

    # Flush drops single orphan trailing byte cleanly with count tracked
    flushed = framer.flush_final()
    assert flushed == []
    assert framer.orphan_bytes_dropped == 1
    assert framer.total_bytes_emitted == 2880
    assert framer.audio_duration_ms == 60.0


def test_tiny_single_utterance_under_20ms_flushes_with_first_flag() -> None:
    framer = PCM16AudioFramer(codec=CODEC_PCM_S16LE_16K, sample_rate=16000)
    assert framer.feed(b"\x10\x20" * 10) == []
    flushed = framer.flush_final()
    assert len(flushed) == 1
    assert flushed[0].flags == FLAG_FIRST_AUDIO_CHUNK
    assert len(flushed[0].payload) == 20
    assert framer.audio_duration_ms == round((20 / 32000) * 1000.0, 2)


@pytest.mark.parametrize(
    "codec,sample_rate,first_bytes,steady_bytes",
    [
        (CODEC_PCM_S16LE_24K, 24000, 960, 1920),
        (CODEC_PCM_S16LE_16K, 16000, 640, 1280),
        (CODEC_PCM_S16LE_8K, 8000, 320, 640),
    ],
)
def test_pcm16_steady_state_sizing_and_max_payload_cap(
    codec: int, sample_rate: int, first_bytes: int, steady_bytes: int
) -> None:
    framer = PCM16AudioFramer(codec=codec, sample_rate=sample_rate, chunk_ms=40, first_chunk_ms=20)
    chunks = framer.feed(b"\x00\x01" * (steady_bytes))
    assert chunks[0].flags == FLAG_FIRST_AUDIO_CHUNK
    assert len(chunks[0].payload) == first_bytes
    assert chunks[1].flags == 0x00
    assert len(chunks[1].payload) == steady_bytes

    # Respect strict max_payload_bytes even on huge input
    small_framer = PCM16AudioFramer(
        codec=codec, sample_rate=sample_rate, chunk_ms=200, max_payload_bytes=501
    )
    out = small_framer.feed(b"\x01\x02" * 600)
    out.extend(small_framer.flush_final())
    assert all(len(c.payload) <= 500 and len(c.payload) % 2 == 0 for c in out)
    assert out[0].flags == FLAG_FIRST_AUDIO_CHUNK


def test_mp3_passthrough_slicing_and_none_duration() -> None:
    framer = PCM16AudioFramer(codec=CODEC_MP3, sample_rate=44100, max_payload_bytes=100)
    chunks = framer.feed(b"\xff" * 250)
    assert [len(c.payload) for c in chunks] == [100, 100, 50]
    assert chunks[0].flags == FLAG_FIRST_AUDIO_CHUNK
    assert chunks[1].flags == 0x00
    assert framer.flush_final() == []
    assert framer.audio_duration_ms is None
