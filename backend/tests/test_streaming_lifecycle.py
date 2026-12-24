"""Unit tests for streaming lifecycle primitives (cancellation, queues, heartbeat, registry)."""

import asyncio

import pytest

from app.services.streaming.lifecycle import (
    ActiveStreamRegistry,
    BoundedAudioQueue,
    BoundedDownlinkQueue,
    CancelRateLimiter,
    DownlinkItem,
    HeartbeatTracker,
    TurnCancellationToken,
)
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_16K,
    FLAG_EOS,
    FRAME_UPLINK,
    BinaryAudioFrame,
    GenerationFence,
)


def _frame(seq: int, *, flags: int = 0) -> BinaryAudioFrame:
    return BinaryAudioFrame(
        version=0x02,
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        flags=flags,
        generation_id=0,
        seq=seq,
        ts_ms=seq * 32,
        payload=b"" if (flags & FLAG_EOS) else b"\x00\x01",
    )


@pytest.mark.asyncio
async def test_turn_cancellation_token_cancels_tasks_and_runs_cleanups() -> None:
    token = TurnCancellationToken(generation_id=3)
    cleanup_called: list[str] = []

    async def slow_worker() -> None:
        await asyncio.sleep(10)

    async def cleanup_ok() -> None:
        cleanup_called.append("closed")

    async def cleanup_fail() -> None:
        cleanup_called.append("boom")
        raise RuntimeError("ignore me")

    task = asyncio.create_task(slow_worker())
    token.attach_task(task)
    token.register_cleanup(cleanup_fail)
    token.register_cleanup(cleanup_ok)
    assert token.tracked_task_count == 1

    assert token.cancel("barge_in") is True
    assert token.cancel("duplicate") is False
    assert token.is_cancelled is True
    assert token.reason == "barge_in"

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert token.tracked_task_count == 0

    # Late task attached after cancel is immediately cancelled
    late_task = asyncio.create_task(slow_worker())
    token.attach_task(late_task)
    with pytest.raises(asyncio.CancelledError):
        await late_task

    await token.run_cleanups()
    assert cleanup_called == ["boom", "closed"]


@pytest.mark.asyncio
async def test_bounded_audio_queue_drops_oldest_non_eos_and_preserves_eos() -> None:
    q = BoundedAudioQueue(maxsize=3)
    assert q.push_uplink(_frame(1)) == (True, False)
    assert q.push_uplink(_frame(2, flags=FLAG_EOS)) == (True, False)
    assert q.push_uplink(_frame(3)) == (True, False)
    assert q.size == 3

    # Full queue evicts frame 1 (oldest non-EOS), preserving EOS frame 2
    assert q.push_uplink(_frame(4)) == (True, True)
    assert q.dropped_backpressure_count == 1
    assert (await q.pop_uplink()).seq == 2
    assert (await q.pop_uplink()).seq == 3
    assert (await q.pop_uplink()).seq == 4
    assert q.clear() == 0

    # All-EOS queue rejects incoming non-EOS to protect EOS markers
    q_eos = BoundedAudioQueue(maxsize=2)
    q_eos.push_uplink(_frame(10, flags=FLAG_EOS))
    q_eos.push_uplink(_frame(11, flags=FLAG_EOS))
    assert q_eos.push_uplink(_frame(12)) == (False, False)
    assert q_eos.dropped_backpressure_count == 1
    assert (await q_eos.pop_uplink()).seq == 10


@pytest.mark.asyncio
async def test_bounded_downlink_queue_fencing_purge_and_control_priority() -> None:
    fence = GenerationFence()
    gen1 = fence.advance()
    q = BoundedDownlinkQueue(maxsize=2)

    # Stale/future generation rejected immediately
    assert q.enqueue(DownlinkItem(generation_id=gen1 + 1, is_binary=True, data=b"x"), fence) is False
    assert q.stale_dropped_count == 1

    # Fill queue with gen1 audio
    assert q.enqueue(DownlinkItem(generation_id=gen1, is_binary=True, data=b"a1"), fence) is True
    assert q.enqueue(DownlinkItem(generation_id=gen1, is_binary=True, data=b"a2"), fence) is True

    # Overflow audio chunk is rejected
    assert q.enqueue(DownlinkItem(generation_id=gen1, is_binary=True, data=b"a3"), fence) is False
    assert q.overflow_dropped_count == 1

    # Critical control frame (gen=None) evicts oldest audio item instead of being dropped
    assert q.enqueue(DownlinkItem(generation_id=None, is_binary=False, data='{"ctrl":1}'), fence) is True
    assert q.size == 2

    # Advance generation -> purge removes remaining gen1 audio but keeps control frame
    fence.advance()
    removed = q.purge_stale(fence)
    assert removed == 1
    item = await q.pop()
    assert item.generation_id is None
    assert item.data == '{"ctrl":1}'


def test_cancel_rate_limiter_sliding_window() -> None:
    limiter = CancelRateLimiter(max_cancels=2, window_seconds=5.0)
    assert limiter.allow(now=1.0) is True
    assert limiter.allow(now=2.0) is True
    assert limiter.allow(now=3.0) is False
    # After 1.0 expires past 5s window, allow again
    assert limiter.allow(now=6.1) is True


def test_heartbeat_tracker_intervals_rtt_and_idle_expiry() -> None:
    hb = HeartbeatTracker(interval_seconds=15.0, idle_timeout_seconds=120.0)
    hb.touch(now=100.0)
    hb.mark_ping_sent(now=100.0)
    assert hb.should_send_ping(now=110.0) is False
    assert hb.should_send_ping(now=115.0) is True
    assert hb.is_idle_expired(now=219.9) is False
    assert hb.is_idle_expired(now=220.0) is True

    hb.record_pong(client_ts_ms=500, now_ms=523)
    assert hb.last_pong_rtt_ms == 23.0


@pytest.mark.asyncio
async def test_active_stream_registry_exclusivity_cap_identity_and_close_all() -> None:
    class _FakeHandle:
        def __init__(self) -> None:
            self.cancelled: list[str] = []
            self.cleaned: list[str] = []

        async def cancel_active_response(self, *, reason: str) -> None:
            self.cancelled.append(reason)

        async def cleanup(self, *, reason: str) -> None:
            self.cleaned.append(reason)

    reg = ActiveStreamRegistry(max_concurrent_sessions=2)
    h1, h1_dup, h2, h3 = _FakeHandle(), _FakeHandle(), _FakeHandle(), _FakeHandle()

    assert await reg.try_register("s1", h1) == (True, "ok")
    assert await reg.try_register("s1", h1_dup) == (False, "session_already_connected")
    assert await reg.try_register("s2", h2) == (True, "ok")
    assert await reg.try_register("s3", h3) == (False, "concurrency_limit_exceeded")
    assert reg.active_count == 2

    # Wrong handle cannot unregister s1
    assert await reg.unregister("s1", h1_dup) is False
    assert reg.has_session("s1") is True

    assert await reg.cancel_session("s1", reason="otp_submitted") is True
    assert h1.cancelled == ["otp_submitted"]
    assert await reg.cancel_session("missing", reason="otp_submitted") is False

    assert await reg.unregister("s1", h1) is True
    assert reg.active_count == 1
    assert await reg.close_all("server_shutdown") == 1
    assert h2.cleaned == ["server_shutdown"]
    assert reg.active_count == 0
