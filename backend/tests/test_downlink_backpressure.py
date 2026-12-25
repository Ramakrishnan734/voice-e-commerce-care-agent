"""Unit tests for BoundedDownlinkQueue control headroom and cooperative audio pacing."""

import asyncio

import pytest

from app.services.streaming.lifecycle import (
    ActiveStreamRegistry,
    BoundedDownlinkQueue,
    DownlinkItem,
    StreamLifecycleState,
    TurnCancellationToken,
)
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_24K,
    FLAG_FIRST_AUDIO_CHUNK,
    GenerationFence,
    ProtocolValidationError,
    unpack_binary_frame,
)
from app.services.streaming.session_manager import StreamingSessionManager


class _FakeSessionStore:
    pass


class _FakeWS:
    def __init__(self) -> None:
        self.sent_bytes: list[bytes] = []
        self.sent_text: list[str] = []

    async def receive(self):
        await asyncio.sleep(3600)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def send_text(self, data: str) -> None:
        self.sent_text.append(data)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        _ = (code, reason)


@pytest.mark.asyncio
async def test_watermark_reserves_control_headroom_and_never_evicts_chunk0() -> None:
    fence = GenerationFence()
    gen1 = fence.advance()
    q = BoundedDownlinkQueue(maxsize=20)
    assert q.audio_high_watermark == 4  # max(1, 20 - 16)

    # Fill up to watermark with audio chunks (chunk 0 marked with FIRST flag marker)
    for i in range(4):
        assert q.enqueue(DownlinkItem(gen1, True, f"audio-{i}".encode()), fence) is True

    waiter = asyncio.create_task(
        q.wait_for_space(fence=fence, generation_id=gen1, timeout_seconds=1.0)
    )
    await asyncio.sleep(0.02)
    assert not waiter.done()

    # Enqueue 16 unfenced control frames (pong, llm.response_end, tts.audio_end, etc.)
    for i in range(16):
        assert q.enqueue(DownlinkItem(None, False, f'{{"ctrl":{i}}}'), fence) is True
    assert q.size == 20
    assert q.overflow_dropped_count == 0

    # Pop 17 items -> drops below watermark (4) and wakes waiter; audio-0 was NEVER evicted!
    first = await q.pop()
    assert first.data == b"audio-0"
    for _ in range(16):
        await q.pop()
    ok, reason = await asyncio.wait_for(waiter, timeout=0.5)
    assert (ok, reason) == (True, "ok")


@pytest.mark.asyncio
async def test_wait_for_space_wakes_on_cancel_close_purge_clear_and_timeout() -> None:
    fence = GenerationFence()
    gen1 = fence.advance()
    q = BoundedDownlinkQueue(maxsize=4, audio_high_watermark=2)
    assert q.enqueue(DownlinkItem(gen1, True, b"a0"), fence) is True
    assert q.enqueue(DownlinkItem(gen1, True, b"a1"), fence) is True

    # Cancel wakes immediately
    tok = TurnCancellationToken(gen1)
    cancel_waiter = asyncio.create_task(
        q.wait_for_space(fence=fence, generation_id=gen1, cancel_token=tok, timeout_seconds=2.0)
    )
    await asyncio.sleep(0.01)
    tok.cancel("barge_in")
    assert await asyncio.wait_for(cancel_waiter, timeout=0.5) == (False, "cancelled")

    # close_event wakes immediately (catches downlink_send_error / idle_timeout)
    close_ev = asyncio.Event()
    close_waiter = asyncio.create_task(
        q.wait_for_space(fence=fence, generation_id=gen1, close_event=close_ev, timeout_seconds=2.0)
    )
    await asyncio.sleep(0.01)
    close_ev.set()
    assert await asyncio.wait_for(close_waiter, timeout=0.5) == (False, "session_closed")

    # Timeout returns cleanly
    assert await q.wait_for_space(fence=fence, generation_id=gen1, timeout_seconds=0.05) == (
        False,
        "backpressure_timeout",
    )

    # purge_stale wakes waiter
    purge_waiter = asyncio.create_task(
        q.wait_for_space(fence=fence, generation_id=gen1, timeout_seconds=2.0)
    )
    await asyncio.sleep(0.01)
    fence.advance()
    assert q.purge_stale(fence) == 2
    assert await asyncio.wait_for(purge_waiter, timeout=0.5) == (False, "stale_generation")

    # clear wakes waiter for active gen
    gen2 = fence.active_generation_id
    assert q.enqueue(DownlinkItem(gen2, True, b"b0"), fence) is True
    assert q.enqueue(DownlinkItem(gen2, True, b"b1"), fence) is True
    clear_waiter = asyncio.create_task(
        q.wait_for_space(fence=fence, generation_id=gen2, timeout_seconds=2.0)
    )
    await asyncio.sleep(0.01)
    q.clear()
    assert await asyncio.wait_for(clear_waiter, timeout=0.5) == (True, "ok")


@pytest.mark.asyncio
async def test_send_audio_chunk_paced_zero_phantom_seq_gaps_and_idle_flag() -> None:
    reg = ActiveStreamRegistry()
    ws = _FakeWS()
    mgr = StreamingSessionManager(
        session_store=_FakeSessionStore(),  # type: ignore[arg-type]
        registry=reg,
        downlink_queue_size=18,  # audio_high_watermark = 2
        tts_backpressure_timeout_seconds=0.1,
    )
    stream = mgr.create_session(session_id="sess-bp-1", websocket=ws)
    stream.state = StreamLifecycleState.LISTENING
    tok = stream.begin_response_generation(turn_id="t1", response_id="r1")

    # Validation happens BEFORE waiting: odd PCM16 raises immediately without touching seq
    with pytest.raises(ProtocolValidationError):
        await stream.send_audio_chunk_paced(
            codec=CODEC_PCM_S16LE_24K,
            payload=b"\x01\x02\x03",
            generation_id=tok.generation_id,
            cancel_token=tok,
        )
    assert stream._downlink_audio_seq == 0

    ok1, _ = await stream.send_audio_chunk_paced(
        codec=CODEC_PCM_S16LE_24K,
        payload=b"\x01\x00" * 4,
        generation_id=tok.generation_id,
        flags=FLAG_FIRST_AUDIO_CHUNK,
        cancel_token=tok,
    )
    ok2, _ = await stream.send_audio_chunk_paced(
        codec=CODEC_PCM_S16LE_24K,
        payload=b"\x02\x00" * 4,
        generation_id=tok.generation_id,
        cancel_token=tok,
    )
    assert ok1 is True and ok2 is True
    assert not stream._downlink_idle.is_set()
    assert stream._downlink_audio_seq == 2

    # Queue at watermark (2): timed-out send must NOT advance _downlink_audio_seq
    ok3, reason3 = await stream.send_audio_chunk_paced(
        codec=CODEC_PCM_S16LE_24K,
        payload=b"\x03\x00" * 4,
        generation_id=tok.generation_id,
        cancel_token=tok,
        timeout_seconds=0.05,
    )
    assert (ok3, reason3) == (False, "backpressure_timeout")
    assert stream._downlink_audio_seq == 2

    # Pop one and enqueue chunk 3 -> seq is strictly 3 (no gap!)
    await stream.downlink_queue.pop()
    ok4, reason4 = await stream.send_audio_chunk_paced(
        codec=CODEC_PCM_S16LE_24K,
        payload=b"\x04\x00" * 4,
        generation_id=tok.generation_id,
        cancel_token=tok,
    )
    assert (ok4, reason4) == (True, "ok")
    assert stream._downlink_audio_seq == 3
    item2 = await stream.downlink_queue.pop()
    item3 = await stream.downlink_queue.pop()
    assert unpack_binary_frame(bytes(item2.data)).seq == 2
    assert unpack_binary_frame(bytes(item3.data)).seq == 3
    await stream.cleanup()
