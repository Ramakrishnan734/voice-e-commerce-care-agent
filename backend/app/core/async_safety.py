"""Cancellation-proof bounded cleanup helpers for pure-asyncio and AnyIO contexts."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Sequence
import time
from typing import Any, Optional, TypeVar

import anyio

T = TypeVar("T")


def _retrieve_task_exception(task: asyncio.Task[Any]) -> None:
    """Consume terminal exceptions on detached/timed-out tasks to prevent loop warnings."""
    if not task.cancelled():
        try:
            _ = task.exception()
        except Exception:
            pass


async def run_shielded_cleanup(
    coro: Awaitable[T],
    *,
    timeout: float,
    suppress_exceptions: bool = False,
) -> tuple[bool, Optional[T]]:
    """Run `coro` in an isolated task shielded from repeated raw `Task.cancel()` calls.

    Unlike bare `anyio.CancelScope(shield=True)` — which can be penetrated by a second raw
    `asyncio.Task.cancel()` — this loop catches repeated external `CancelledError` interrupts
    until `coro` completes or the monotonic `timeout` expires, and then re-raises
    `asyncio.CancelledError` so upstream cancellation is never swallowed.

    Returns `(completed_ok, result)`.
    """
    task = asyncio.ensure_future(coro)
    deadline = time.monotonic() + max(0.0, timeout)
    external_cancel = False
    timed_out = False

    try:
        with anyio.CancelScope(shield=True):
            while not task.done():
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    timed_out = True
                    break
                try:
                    done, _ = await asyncio.wait({task}, timeout=remaining)
                except asyncio.CancelledError:
                    external_cancel = True
                    continue
                if not done:
                    timed_out = True
                    break
    finally:
        if not task.done():
            task.cancel()
            task.add_done_callback(_retrieve_task_exception)

    if external_cancel:
        if task.done() and not task.cancelled():
            _retrieve_task_exception(task)
        raise asyncio.CancelledError()

    if timed_out or task.cancelled():
        return False, None

    if suppress_exceptions:
        try:
            exc = task.exception()
        except Exception:
            return False, None
        if exc is not None:
            return False, None
        return True, task.result()

    return True, task.result()


async def drain_tasks_shielded(
    tasks: Sequence[asyncio.Task[Any]],
    *,
    timeout: float,
) -> bool:
    """Await completion of `tasks` within a bounded cancellation-proof deadline.

    Attaches exception retrievers to already-done and timed-out tasks so asyncio never
    reports unretrieved exceptions. Re-raises `asyncio.CancelledError` after the bounded
    drain finishes if external cancellation occurred while draining.
    """
    pending: list[asyncio.Task[Any]] = []
    for task in tasks:
        if task.done():
            _retrieve_task_exception(task)
        else:
            pending.append(task)

    if not pending:
        return True

    try:
        completed, _ = await run_shielded_cleanup(
            asyncio.gather(*pending, return_exceptions=True),
            timeout=timeout,
            suppress_exceptions=True,
        )
    finally:
        for task in pending:
            if not task.done():
                task.add_done_callback(_retrieve_task_exception)
            else:
                _retrieve_task_exception(task)
    return completed
