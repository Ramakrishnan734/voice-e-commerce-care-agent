"""Cancellation, bounded backpressure queues, heartbeat, and stream registry primitives."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum
import inspect
import logging
import time
from typing import Any, Optional
import weakref

from app.services.streaming.protocol import FLAG_EOS, BinaryAudioFrame, GenerationFence

logger = logging.getLogger(__name__)

_KWARG_ACCEPTANCE_CACHE: "weakref.WeakKeyDictionary[Any, dict[tuple[str, bool], bool]]" = (
    weakref.WeakKeyDictionary()
)


def _callable_accepts_kwarg(fn: Any, kwarg: str) -> bool:
    """Return whether `fn` accepts keyword argument `kwarg` (weak-ref cached for functions/methods)."""
    is_bound = inspect.ismethod(fn) and inspect.isfunction(fn.__func__)
    target = fn.__func__ if is_bound else (fn if inspect.isfunction(fn) else None)
    if target is not None:
        cache_key = (kwarg, is_bound)
        per_fn = _KWARG_ACCEPTANCE_CACHE.get(target)
        if per_fn is not None and cache_key in per_fn:
            return per_fn[cache_key]
        try:
            params = list(inspect.signature(target).parameters.values())
            if is_bound:
                params = params[1:]
            result = any(
                p.name == kwarg or p.kind == inspect.Parameter.VAR_KEYWORD
                for p in params
            )
        except (TypeError, ValueError):
            result = False
        if per_fn is None:
            per_fn = {}
            _KWARG_ACCEPTANCE_CACHE[target] = per_fn
        per_fn[cache_key] = result
        return result

    try:
        params_map = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return kwarg in params_map or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params_map.values()
    )


class StreamLifecycleState(str, Enum):
    """Canonical session/stream lifecycle states (docs/STREAMING_PROTOCOL.md Section 4.2)."""

    CONNECTING = "CONNECTING"
    READY = "READY"
    LISTENING = "LISTENING"
    PROCESSING = "PROCESSING"
    SPEAKING = "SPEAKING"
    INTERRUPTING = "INTERRUPTING"
    ENDED = "ENDED"
    CLOSED = "CLOSED"


@dataclass
class ResponseHistoryContext:
    """Turn-scoped history metadata used to format D1 interruption patches accurately."""

    response_id: str
    is_tier1_policy: bool
    is_otp_pending_guard: bool = False
    deterministic_text: str = ""
    session_ended: bool = False
    emitted_parts: list[str] = field(default_factory=list)
    tts_clauses_sent: int = 0
    audio_chunks_sent: int = 0
    llm_completed: bool = False
    response_completed: bool = False


def _retrieve_cleanup_exception(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        try:
            _ = task.exception()
        except Exception:
            pass


class TurnCancellationToken:
    """Per-generation cancellation coordinator tracking tasks and async cleanup hooks."""

    def __init__(self, generation_id: int) -> None:
        self.generation_id = generation_id
        self.cancel_event = asyncio.Event()
        self.reason: Optional[str] = None
        self.cancelled_at: Optional[float] = None
        self.phase2_committed: bool = False
        self.history_patch_scheduled: bool = False
        self.history_context: Optional[ResponseHistoryContext] = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._cleanups: list[Callable[[], Awaitable[None]]] = []
        self._children: list[TurnCancellationToken] = []

    @property
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    @property
    def tracked_task_count(self) -> int:
        return len(self._tasks)

    @property
    def has_pending_cleanups(self) -> bool:
        """Return True if this token or any descendant child still has unrun cleanups."""
        return bool(self._cleanups) or any(
            child.has_pending_cleanups for child in self._children
        )

    def create_child(self) -> "TurnCancellationToken":
        """Create a linked child token cancelled automatically when this parent cancels."""
        child = TurnCancellationToken(generation_id=self.generation_id)
        if self.is_cancelled:
            child.cancel(reason=self.reason or "cancelled")
        else:
            self._children.append(child)
        return child

    def detach_child(self, child: "TurnCancellationToken") -> None:
        """Detach a completed child token from this parent."""
        try:
            self._children.remove(child)
        except ValueError:
            pass

    def register_cleanup(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Register an async cleanup coroutine executed when the token completes/cancels."""
        self._cleanups.append(callback)

    def attach_task(self, task: asyncio.Task[Any]) -> None:
        """Track an asyncio.Task so cancellation propagates; auto-removes on completion."""
        if task.done():
            return
        if self.is_cancelled:
            task.cancel()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def cancel(self, reason: str = "cancelled") -> bool:
        """Idempotently mark cancelled, cancel attached tasks, and cascade to child tokens.

        Returns True only on the first cancellation call.
        """
        if self.cancel_event.is_set():
            return False
        self.reason = reason
        self.cancelled_at = time.perf_counter()
        self.cancel_event.set()
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        for child in list(self._children):
            child.cancel(reason=reason)
        return True

    async def run_cleanups(self, *, per_callback_timeout: Optional[float] = None) -> None:
        """Await all registered cleanup hooks and child cleanups independently.

        Callbacks are popped one-by-one and children are retained until their pending
        cleanups finish, so external `asyncio.CancelledError` preserves unstarted sibling
        callbacks and child tokens for a later harvest (M25-G3-M1).
        When `per_callback_timeout` is set, each callback runs under a bounded `asyncio.wait`
        so one slow or raising callback/child never skips sibling cleanups.
        """
        while self._cleanups:
            cb = self._cleanups.pop(0)
            if per_callback_timeout is None:
                try:
                    await cb()
                except Exception as exc:
                    logger.warning(
                        "Turn cleanup callback failed",
                        extra={
                            "event": "stream.cleanup_error",
                            "data": {
                                "generation_id": self.generation_id,
                                "error_type": type(exc).__name__,
                            },
                        },
                    )
                continue

            try:
                coro = cb()
            except Exception as exc:
                logger.warning(
                    "Turn cleanup callback failed",
                    extra={
                        "event": "stream.cleanup_error",
                        "data": {
                            "generation_id": self.generation_id,
                            "error_type": type(exc).__name__,
                        },
                    },
                )
                continue

            cb_task = asyncio.create_task(coro)
            try:
                done, pending = await asyncio.wait(
                    {cb_task},
                    timeout=max(0.0, per_callback_timeout),
                )
            except asyncio.CancelledError:
                if not cb_task.done():
                    cb_task.cancel()
                cb_task.add_done_callback(_retrieve_cleanup_exception)
                raise

            if pending:
                cb_task.cancel()
                try:
                    settled, _ = await asyncio.wait({cb_task}, timeout=0.1)
                except asyncio.CancelledError:
                    cb_task.add_done_callback(_retrieve_cleanup_exception)
                    raise
                for finished in settled:
                    _retrieve_cleanup_exception(finished)
                if not cb_task.done():
                    cb_task.add_done_callback(_retrieve_cleanup_exception)
                logger.warning(
                    "Turn cleanup callback timed out",
                    extra={
                        "event": "ws.response_cleanup_timeout",
                        "data": {
                            "generation_id": self.generation_id,
                            "timeout_seconds": per_callback_timeout,
                        },
                    },
                )
                continue

            for finished in done:
                if not finished.cancelled():
                    exc = finished.exception()
                    if exc is not None:
                        logger.warning(
                            "Turn cleanup callback failed",
                            extra={
                                "event": "stream.cleanup_error",
                                "data": {
                                    "generation_id": self.generation_id,
                                    "error_type": type(exc).__name__,
                                },
                            },
                        )

        for child in list(self._children):
            try:
                await child.run_cleanups(per_callback_timeout=per_callback_timeout)
            except Exception as exc:
                logger.warning(
                    "Child turn cleanup failed",
                    extra={
                        "event": "stream.cleanup_error",
                        "data": {
                            "generation_id": child.generation_id,
                            "error_type": type(exc).__name__,
                        },
                    },
                )
            if not child.has_pending_cleanups:
                try:
                    self._children.remove(child)
                except ValueError:
                    pass


@dataclass(frozen=True)
class DownlinkItem:
    """Single queued outbound WebSocket item (fenced audio or critical control JSON)."""

    generation_id: Optional[int]  # None means unfenced critical control frame
    is_binary: bool
    data: bytes | str
    cancel_token: Optional[TurnCancellationToken] = None


class BoundedAudioQueue:
    """Bounded uplink PCM16 queue applying drop-oldest backpressure while preserving EOS."""

    def __init__(self, maxsize: int = 64) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._maxsize = maxsize
        self._deque: deque[BinaryAudioFrame] = deque()
        self._not_empty = asyncio.Event()
        self.dropped_backpressure_count: int = 0

    @property
    def maxsize(self) -> int:
        return self._maxsize

    @property
    def size(self) -> int:
        return len(self._deque)

    def push_uplink(self, frame: BinaryAudioFrame) -> tuple[bool, bool]:
        """Enqueue an uplink frame. Returns `(accepted, dropped_oldest)`."""
        dropped_oldest = False
        if len(self._deque) >= self._maxsize:
            self.dropped_backpressure_count += 1
            evict_idx: Optional[int] = None
            for idx, existing in enumerate(self._deque):
                if not (existing.flags & FLAG_EOS):
                    evict_idx = idx
                    break
            if evict_idx is not None:
                del self._deque[evict_idx]
                dropped_oldest = True
            elif frame.flags & FLAG_EOS:
                # Queue contains only EOS frames; keep incoming EOS by evicting oldest EOS.
                self._deque.popleft()
                dropped_oldest = True
            else:
                # Preserve existing EOS frames over new non-EOS frame.
                return False, False

        self._deque.append(frame)
        self._not_empty.set()
        return True, dropped_oldest

    async def pop_uplink(self) -> BinaryAudioFrame:
        """Wait for and return the oldest queued uplink frame."""
        while not self._deque:
            self._not_empty.clear()
            await self._not_empty.wait()
        item = self._deque.popleft()
        if not self._deque:
            self._not_empty.clear()
        return item

    def clear(self) -> int:
        """Discard all queued uplink frames and return how many were removed."""
        count = len(self._deque)
        self._deque.clear()
        self._not_empty.clear()
        return count


class BoundedDownlinkQueue:
    """Bounded outbound WS queue enforcing generation fencing and control priority."""

    def __init__(
        self,
        maxsize: int = 128,
        *,
        audio_high_watermark: Optional[int] = None,
    ) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        if audio_high_watermark is None:
            resolved_hw = max(1, maxsize - 16)
        else:
            if not (1 <= audio_high_watermark <= maxsize):
                raise ValueError("audio_high_watermark must satisfy 1 <= watermark <= maxsize")
            resolved_hw = audio_high_watermark
        self._maxsize = maxsize
        self._audio_high_watermark = resolved_hw
        self._deque: deque[DownlinkItem] = deque()
        self._not_empty = asyncio.Event()
        self._has_space = asyncio.Event()
        self._has_space.set()
        self.stale_dropped_count: int = 0
        self.overflow_dropped_count: int = 0

    @property
    def maxsize(self) -> int:
        return self._maxsize

    @property
    def audio_high_watermark(self) -> int:
        return self._audio_high_watermark

    @property
    def size(self) -> int:
        return len(self._deque)

    def _sync_space_event(self) -> None:
        if len(self._deque) < self._audio_high_watermark:
            self._has_space.set()
        else:
            self._has_space.clear()

    def enqueue(self, item: DownlinkItem, fence: GenerationFence) -> bool:
        """Enqueue outbound item if allowed by `fence` and active cancel token."""
        if item.cancel_token is not None and item.cancel_token.is_cancelled:
            self.stale_dropped_count += 1
            return False
        if item.generation_id is not None and not fence.allows(item.generation_id):
            self.stale_dropped_count += 1
            return False

        if len(self._deque) >= self._maxsize:
            if item.generation_id is None:
                # Critical control frame: evict one stale item first, else oldest fenced item.
                evict_idx: Optional[int] = None
                for idx, existing in enumerate(self._deque):
                    if (
                        existing.cancel_token is not None and existing.cancel_token.is_cancelled
                    ) or (
                        existing.generation_id is not None and not fence.allows(existing.generation_id)
                    ):
                        evict_idx = idx
                        break
                if evict_idx is None:
                    for idx, existing in enumerate(self._deque):
                        if existing.generation_id is not None:
                            evict_idx = idx
                            break
                if evict_idx is not None:
                    del self._deque[evict_idx]
                    self.overflow_dropped_count += 1
                else:
                    # Queue is 100% critical control frames; evict oldest control frame.
                    self._deque.popleft()
                    self.overflow_dropped_count += 1
            else:
                self.overflow_dropped_count += 1
                return False

        self._deque.append(item)
        self._not_empty.set()
        self._sync_space_event()
        return True

    async def wait_for_space(
        self,
        *,
        fence: GenerationFence,
        generation_id: int,
        cancel_token: Optional[TurnCancellationToken] = None,
        close_event: Optional[asyncio.Event] = None,
        timeout_seconds: float = 3.0,
    ) -> tuple[bool, str]:
        """Cooperatively wait until queue drops below `audio_high_watermark`.

        Reserves headroom for unfenced control frames so normal TTS pacing never evicts chunk 0.
        Returns `(ok, reason)` where reason is `"ok"`, `"cancelled"`, `"session_closed"`,
        `"stale_generation"`, or `"backpressure_timeout"`.
        """
        deadline = time.perf_counter() + max(0.0, timeout_seconds)
        while True:
            if cancel_token is not None and cancel_token.is_cancelled:
                return False, "cancelled"
            if close_event is not None and close_event.is_set():
                return False, "session_closed"
            if not fence.allows(generation_id):
                return False, "stale_generation"
            if len(self._deque) < self._audio_high_watermark:
                return True, "ok"

            self._has_space.clear()
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return False, "backpressure_timeout"

            wait_tasks: list[asyncio.Task[Any]] = [
                asyncio.create_task(self._has_space.wait()),
            ]
            if cancel_token is not None:
                wait_tasks.append(asyncio.create_task(cancel_token.cancel_event.wait()))
            if close_event is not None:
                wait_tasks.append(asyncio.create_task(close_event.wait()))
            try:
                done, pending = await asyncio.wait(
                    wait_tasks,
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                unfinished = [t for t in wait_tasks if not t.done()]
                for task in unfinished:
                    task.cancel()
                if unfinished:
                    await asyncio.gather(*unfinished, return_exceptions=True)

            if not done:
                return False, "backpressure_timeout"

    async def pop(self) -> DownlinkItem:
        """Wait for and return the next outbound item."""
        while not self._deque:
            self._not_empty.clear()
            await self._not_empty.wait()
        item = self._deque.popleft()
        if not self._deque:
            self._not_empty.clear()
        self._sync_space_event()
        return item

    def purge_stale_with_bytes(self, fence: GenerationFence) -> tuple[int, int]:
        """Remove all queued items disallowed by `fence` or cancelled token, with byte accounting."""
        kept: deque[DownlinkItem] = deque()
        removed = 0
        purged_bytes = 0
        for item in self._deque:
            token_cancelled = item.cancel_token is not None and item.cancel_token.is_cancelled
            fence_blocked = item.generation_id is not None and not fence.allows(item.generation_id)
            if token_cancelled or fence_blocked:
                removed += 1
                if item.is_binary:
                    purged_bytes += len(bytes(item.data))
                else:
                    purged_bytes += len(str(item.data).encode("utf-8"))
                self.stale_dropped_count += 1
            else:
                kept.append(item)
        self._deque = kept
        if not self._deque:
            self._not_empty.clear()
        self._sync_space_event()
        return removed, purged_bytes

    def purge_stale(self, fence: GenerationFence) -> int:
        """Immediately remove all queued items disallowed by `fence` or cancelled token."""
        removed, _ = self.purge_stale_with_bytes(fence)
        return removed

    def clear(self) -> int:
        """Clear all queued items and return count removed."""
        count = len(self._deque)
        self._deque.clear()
        self._not_empty.clear()
        self._sync_space_event()
        return count


class CancelRateLimiter:
    """Sliding-window rate limiter guarding against `response.cancel` spam."""

    def __init__(self, max_cancels: int = 10, window_seconds: float = 5.0) -> None:
        self._max_cancels = max_cancels
        self._window_seconds = window_seconds
        self._timestamps: deque[float] = deque()

    def allow(self, now: Optional[float] = None) -> bool:
        """Record a cancel request and return True if within the sliding-window budget."""
        current = time.monotonic() if now is None else now
        cutoff = current - self._window_seconds
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) >= self._max_cancels:
            return False
        self._timestamps.append(current)
        return True


class HeartbeatTracker:
    """Tracks WebSocket activity, keepalive ping intervals, and RTT measurements."""

    def __init__(
        self,
        *,
        interval_seconds: float = 15.0,
        idle_timeout_seconds: float = 120.0,
    ) -> None:
        self.interval_seconds = interval_seconds
        self.idle_timeout_seconds = idle_timeout_seconds
        self.last_activity_monotonic: float = time.monotonic()
        self.last_ping_sent_monotonic: float = self.last_activity_monotonic
        self.last_pong_rtt_ms: Optional[float] = None

    def touch(self, now: Optional[float] = None) -> None:
        self.last_activity_monotonic = time.monotonic() if now is None else now

    def mark_ping_sent(self, now: Optional[float] = None) -> None:
        self.last_ping_sent_monotonic = time.monotonic() if now is None else now

    def record_pong(self, client_ts_ms: int, now_ms: int) -> None:
        self.touch()
        rtt = float(now_ms - client_ts_ms)
        if rtt >= 0.0:
            self.last_pong_rtt_ms = round(rtt, 2)

    def should_send_ping(self, now: Optional[float] = None) -> bool:
        current = time.monotonic() if now is None else now
        return (current - self.last_ping_sent_monotonic) >= self.interval_seconds

    def is_idle_expired(self, now: Optional[float] = None) -> bool:
        current = time.monotonic() if now is None else now
        return (current - self.last_activity_monotonic) >= self.idle_timeout_seconds


class ActiveStreamRegistry:
    """In-process registry enforcing per-session exclusivity and global WS concurrency cap.

    NOTE: Designed as the single-worker cancellation hook called by REST OTP endpoints
    (`POST /auth/otp/verify` & `/resend`) and `DELETE /sessions/{id}`. Multi-worker
    deployments extend `cancel_session()` to publish on Redis Pub/Sub `ws:ctrl:{session_id}`.
    """

    def __init__(self, max_concurrent_sessions: int = 50) -> None:
        if max_concurrent_sessions < 1:
            raise ValueError("max_concurrent_sessions must be >= 1")
        self._max_concurrent_sessions = max_concurrent_sessions
        self._lock = asyncio.Lock()
        self._streams: dict[str, Any] = {}

    @property
    def max_concurrent_sessions(self) -> int:
        return self._max_concurrent_sessions

    @property
    def active_count(self) -> int:
        return len(self._streams)

    def has_session(self, session_id: str) -> bool:
        return session_id in self._streams

    async def try_register(self, session_id: str, handle: Any) -> tuple[bool, str]:
        """Atomically register an active stream handle.

        Returns `(True, "ok")` or `(False, "session_already_connected" | "concurrency_limit_exceeded")`.
        """
        async with self._lock:
            if session_id in self._streams:
                return False, "session_already_connected"
            if len(self._streams) >= self._max_concurrent_sessions:
                return False, "concurrency_limit_exceeded"
            self._streams[session_id] = handle
            return True, "ok"

    def unregister_nowait(self, session_id: str, handle: Any) -> bool:
        """Synchronously remove `session_id` if strictly bound to `handle` (cancellation-safe)."""
        current = self._streams.get(session_id)
        if current is handle:
            del self._streams[session_id]
            return True
        return False

    async def unregister(self, session_id: str, handle: Any) -> bool:
        """Remove `session_id` only if the registered object is strictly `handle`."""
        async with self._lock:
            return self.unregister_nowait(session_id, handle)

    async def cancel_session(
        self,
        session_id: str,
        *,
        reason: str,
        wait_cleanup: bool = False,
    ) -> bool:
        """Cancel the active response on `session_id` if connected locally."""
        async with self._lock:
            handle = self._streams.get(session_id)
        if handle is None:
            return False
        cancel_fn = getattr(handle, "cancel_active_response", None)
        if callable(cancel_fn):
            accepts_wait_cleanup = _callable_accepts_kwarg(cancel_fn, "wait_cleanup")
            if accepts_wait_cleanup:
                result = cancel_fn(reason=reason, wait_cleanup=wait_cleanup)
            else:
                result = cancel_fn(reason=reason)
            if asyncio.iscoroutine(result):
                await result
            return True
        return False

    async def close_session(self, session_id: str, *, reason: str) -> bool:
        """Request graceful close (with session.ended) on `session_id` if connected locally."""
        async with self._lock:
            handle = self._streams.get(session_id)
        if handle is None:
            return False
        close_fn = getattr(handle, "request_close", None)
        if callable(close_fn):
            result = close_fn(code=1000, reason=reason, emit_ended=True)
            if asyncio.iscoroutine(result):
                await result
            return True
        return await self.cancel_session(session_id, reason=reason)

    async def close_all(self, reason: str = "server_shutdown") -> int:
        """Deterministically clean up all active stream handles (used on app shutdown)."""
        async with self._lock:
            handles = list(self._streams.values())
            self._streams.clear()
        closed = 0
        for handle in handles:
            cleanup_fn = getattr(handle, "cleanup", None)
            if callable(cleanup_fn):
                try:
                    result = cleanup_fn(reason=reason)
                    if asyncio.iscoroutine(result):
                        await result
                    closed += 1
                except Exception as exc:
                    logger.warning(
                        "Failed cleaning up active stream handle during shutdown",
                        extra={
                            "event": "ws.shutdown_cleanup_error",
                            "data": {"error_type": type(exc).__name__},
                        },
                    )
        return closed
