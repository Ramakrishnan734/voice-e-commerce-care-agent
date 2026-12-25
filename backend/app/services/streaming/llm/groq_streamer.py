"""Genuine Groq Chat Completions SSE streaming provider over pooled `httpx.AsyncClient`."""

import asyncio
from collections.abc import AsyncIterator, Awaitable
import json
import logging
import sys
import time
from typing import Any, Optional, TypeVar

import httpx

from app.core.live_provider_gate import is_valid_api_key
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import (
    LLMCapabilities,
    ProviderDelta,
    StreamingLLMError,
)
from app.services.streaming.llm.grounding import GroundedStreamRequest, VisibleTextDetector

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_CANCELLED = object()
_SSE_DONE = "[DONE]"


def parse_sse_data_line(raw_line: str) -> Optional[dict[str, Any] | str]:
    """Parse one SSE line into a JSON dict, '[DONE]' marker, or None (ignored line)."""
    line = raw_line.rstrip("\r\n")
    if not line or line.startswith(":"):
        return None
    if not line.startswith("data:"):
        return None
    data_str = line[5:]
    if data_str.startswith(" "):
        data_str = data_str[1:]
    data_str = data_str.strip()
    if not data_str:
        return None
    if data_str == _SSE_DONE:
        return _SSE_DONE
    try:
        parsed = json.loads(data_str)
    except json.JSONDecodeError as exc:
        raise StreamingLLMError(
            "llm_invalid_sse",
            "Provider returned malformed SSE JSON frame.",
            retryable=True,
        ) from exc
    if not isinstance(parsed, dict):
        raise StreamingLLMError(
            "llm_invalid_sse",
            "Provider SSE JSON frame must be an object.",
            retryable=True,
        )
    if "error" in parsed and parsed["error"] is not None:
        raise StreamingLLMError(
            "llm_provider_error",
            "Provider emitted mid-stream error frame.",
            retryable=True,
        )
    return parsed


async def _wait_task_bounded(
    task: asyncio.Task[Any],
    *,
    timeout_seconds: float,
) -> tuple[bool, bool]:
    """Wait for `task` up to `timeout_seconds`, resisting external `Task.cancel()`.

    Returns `(completed, external_cancelled)`.
    """
    deadline = time.perf_counter() + max(0.05, timeout_seconds)
    cur_task = asyncio.current_task()
    base_cancelling = cur_task.cancelling() if cur_task is not None else 0
    external_cancelled = False
    while not task.done():
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return False, external_cancelled
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
        except asyncio.TimeoutError:
            if task.done():
                break
            return False, external_cancelled
        except asyncio.CancelledError:
            if (
                (cur_task is not None and cur_task.cancelling() > base_cancelling)
                or not task.done()
                or not task.cancelled()
            ):
                external_cancelled = True
            if task.done():
                break
            continue
        except Exception:
            break
    return task.done(), external_cancelled


def _retrieve_task_exception(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


async def _await_or_cancel(
    awaitable: Awaitable[_T],
    *,
    cancel_event: asyncio.Event,
    timeout_seconds: float,
) -> _T | object:
    """Await `awaitable` racing against `cancel_event` and `timeout_seconds`."""
    if cancel_event.is_set():
        if asyncio.iscoroutine(awaitable):
            awaitable.close()
        return _CANCELLED
    if timeout_seconds <= 0:
        if asyncio.iscoroutine(awaitable):
            awaitable.close()
        raise asyncio.TimeoutError()

    is_external_task = isinstance(awaitable, asyncio.Task)
    op_task = asyncio.ensure_future(awaitable)
    cancel_task = asyncio.create_task(cancel_event.wait())
    cancel_waited = False
    op_waited = False
    try:
        done, pending = await asyncio.wait(
            {op_task, cancel_task},
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
        ext_cancelled = False
        if cancel_task in pending:
            cancel_task.cancel()
            cancel_waited = True
            completed_cancel, ext = await _wait_task_bounded(cancel_task, timeout_seconds=0.5)
            ext_cancelled = ext_cancelled or ext
            if not completed_cancel:
                cancel_task.add_done_callback(_retrieve_task_exception)
        if op_task in pending:
            op_task.cancel()
            if not is_external_task:
                op_waited = True
                completed_op, ext = await _wait_task_bounded(op_task, timeout_seconds=1.0)
                ext_cancelled = ext_cancelled or ext
                if completed_op and not op_task.cancelled():
                    op_task.exception()
                elif not completed_op:
                    op_task.add_done_callback(_retrieve_task_exception)

        if ext_cancelled:
            raise asyncio.CancelledError
        if not done:
            raise asyncio.TimeoutError()
        if cancel_task in done and cancel_event.is_set():
            if not is_external_task and op_task in done and not op_task.cancelled():
                op_task.exception()
            return _CANCELLED
        return op_task.result()
    except asyncio.CancelledError:
        if not cancel_waited:
            if not cancel_task.done():
                cancel_task.cancel()
            completed_cancel, _ = await _wait_task_bounded(cancel_task, timeout_seconds=0.5)
            if not completed_cancel:
                cancel_task.add_done_callback(_retrieve_task_exception)
        if not op_waited:
            if not op_task.done():
                op_task.cancel()
            if not is_external_task:
                completed_op, _ = await _wait_task_bounded(op_task, timeout_seconds=1.0)
                if completed_op and not op_task.cancelled():
                    op_task.exception()
                elif not completed_op:
                    op_task.add_done_callback(_retrieve_task_exception)
        raise


class GroqResponseStreamer(StreamingLLMProvider):
    """Streams grounded post-DB replies from Groq Chat Completions SSE (`stream=True`).

    Zero tool calling is exposed: outbound payloads never include `tools`,
    `tool_choice`, `functions`, or `function_call`.
    """

    def __init__(
        self,
        *,
        api_key: Optional[str],
        model: str = "llama-3.1-8b-instant",
        base_url: str = "https://api.groq.com/openai/v1",
        connect_timeout_seconds: float = 2.0,
        first_token_timeout_seconds: float = 2.5,
        overall_timeout_seconds: float = 8.0,
        temperature: float = 0.2,
        max_tokens: int = 120,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._api_key = api_key.strip() if isinstance(api_key, str) else None
        self._model = model.strip()
        self._base_url = base_url.rstrip("/")
        self._connect_timeout_seconds = connect_timeout_seconds
        self._first_token_timeout_seconds = first_token_timeout_seconds
        self._overall_timeout_seconds = overall_timeout_seconds
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._http_client = http_client
        self._owns_client = http_client is None
        self._cleanup_tasks: set[asyncio.Task[Any]] = set()
        self._capabilities = LLMCapabilities(
            provider_name="groq",
            model_name=self._model,
            supports_token_streaming=True,
            supports_cancellation=True,
            supports_tool_calling=False,
            max_tokens_limit=512,
        )

    @property
    def provider_name(self) -> str:
        return "groq"

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def capabilities(self) -> LLMCapabilities:
        return self._capabilities

    @property
    def is_configured(self) -> bool:
        return is_valid_api_key(self._api_key)

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                timeout=httpx.Timeout(
                    connect=self._connect_timeout_seconds,
                    read=self._overall_timeout_seconds,
                    write=self._connect_timeout_seconds,
                    pool=self._connect_timeout_seconds,
                ),
            )
        return self._http_client

    @staticmethod
    def _map_http_status_error(status_code: int) -> StreamingLLMError:
        if status_code in (401, 403):
            return StreamingLLMError(
                "llm_auth_error",
                f"Groq streaming authentication failed (HTTP {status_code}).",
                retryable=False,
                status_code=status_code,
            )
        if status_code == 429:
            return StreamingLLMError(
                "llm_rate_limited",
                "Groq streaming rate limit exceeded (HTTP 429).",
                retryable=True,
                status_code=429,
            )
        if status_code >= 500:
            return StreamingLLMError(
                "llm_provider_error",
                f"Groq streaming server error (HTTP {status_code}).",
                retryable=True,
                status_code=status_code,
            )
        return StreamingLLMError(
            "llm_provider_error",
            f"Groq streaming request rejected (HTTP {status_code}).",
            retryable=False,
            status_code=status_code,
        )

    async def stream_response(
        self,
        request: GroundedStreamRequest,
        *,
        cancel_token: TurnCancellationToken,
    ) -> AsyncIterator[ProviderDelta]:
        """Open SSE stream to Groq and yield raw `ProviderDelta` chunks until done or cancelled."""
        if not self.is_configured:
            raise StreamingLLMError(
                "llm_not_configured",
                "Groq API key is not configured for streaming responses.",
                retryable=False,
            )
        if cancel_token.is_cancelled:
            return

        client = self._get_client()
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "text/event-stream",
        }
        # Deliberately omit tools, tool_choice, functions, and function_call.
        body = {
            "model": self._model,
            "stream": True,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_prompt},
            ],
        }

        started = time.perf_counter()
        overall_deadline = started + self._overall_timeout_seconds
        first_token_deadline = started + self._first_token_timeout_seconds
        first_token_seen = False
        visible_detector = VisibleTextDetector()

        stream_cm = client.stream("POST", url, headers=headers, json=body)
        response: Optional[httpx.Response] = None
        enter_task: Optional[asyncio.Task[Any]] = None
        entered = False
        try:
            if cancel_token.is_cancelled:
                return
            open_timeout = min(self._connect_timeout_seconds, overall_deadline - time.perf_counter())
            if open_timeout <= 0:
                raise StreamingLLMError(
                    "llm_connect_timeout",
                    "Timed out connecting to Groq streaming endpoint.",
                    retryable=True,
                )
            enter_task = asyncio.ensure_future(stream_cm.__aenter__())
            try:
                resp_or_cancel = await _await_or_cancel(
                    enter_task,
                    cancel_event=cancel_token.cancel_event,
                    timeout_seconds=open_timeout,
                )
            except (asyncio.TimeoutError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                raise StreamingLLMError(
                    "llm_connect_timeout",
                    "Timed out connecting to Groq streaming endpoint.",
                    retryable=True,
                ) from exc
            except httpx.HTTPError as exc:
                raise StreamingLLMError(
                    "llm_provider_error",
                    f"Groq streaming connection error ({type(exc).__name__}).",
                    retryable=True,
                ) from exc

            if resp_or_cancel is _CANCELLED:
                return
            entered = True
            response = resp_or_cancel  # type: ignore[assignment]

            if response.status_code != 200:
                raise self._map_http_status_error(response.status_code)

            lines_iter = response.aiter_lines()
            while True:
                now = time.perf_counter()
                overall_remaining = overall_deadline - now
                if overall_remaining <= 0:
                    raise StreamingLLMError(
                        "llm_stream_timeout",
                        "Overall Groq streaming timeout exceeded.",
                        retryable=True,
                    )
                if not first_token_seen:
                    ft_remaining = first_token_deadline - now
                    if ft_remaining <= 0:
                        raise StreamingLLMError(
                            "llm_first_token_timeout",
                            "Timed out waiting for first visible Groq token.",
                            retryable=True,
                        )
                    wait_budget = min(overall_remaining, ft_remaining)
                else:
                    wait_budget = overall_remaining

                try:
                    line_or_cancel = await _await_or_cancel(
                        lines_iter.__anext__(),
                        cancel_event=cancel_token.cancel_event,
                        timeout_seconds=wait_budget,
                    )
                except StopAsyncIteration:
                    break
                except (asyncio.TimeoutError, httpx.ReadTimeout) as exc:
                    if not first_token_seen:
                        raise StreamingLLMError(
                            "llm_first_token_timeout",
                            "Timed out waiting for first visible Groq token.",
                            retryable=True,
                        ) from exc
                    raise StreamingLLMError(
                        "llm_stream_timeout",
                        "Overall Groq streaming timeout exceeded.",
                        retryable=True,
                    ) from exc
                except httpx.HTTPError as exc:
                    raise StreamingLLMError(
                        "llm_provider_error",
                        f"Groq streaming read error ({type(exc).__name__}).",
                        retryable=True,
                    ) from exc

                if line_or_cancel is _CANCELLED:
                    return

                parsed = parse_sse_data_line(str(line_or_cancel))
                if parsed is None:
                    continue
                if parsed == _SSE_DONE:
                    break

                choices = parsed.get("choices")
                if not isinstance(choices, list) or not choices:
                    continue
                choice = choices[0]
                if not isinstance(choice, dict):
                    continue
                finish_reason_raw = choice.get("finish_reason")
                finish_reason = (
                    str(finish_reason_raw) if isinstance(finish_reason_raw, str) else None
                )
                delta = choice.get("delta")
                content = delta.get("content") if isinstance(delta, dict) else None
                if isinstance(content, str) and content != "":
                    if not first_token_seen and visible_detector.feed(content):
                        first_token_seen = True
                    yield ProviderDelta(text=content, finish_reason=finish_reason)
                elif finish_reason is not None:
                    yield ProviderDelta(text="", finish_reason=finish_reason)
        finally:
            in_exception = sys.exc_info()[0] is not None
            external_cancelled = False
            cleanup_timeout = min(max(self._connect_timeout_seconds, 0.2), 2.0)

            def _log_late_exit_result(t: asyncio.Task[Any]) -> None:
                if t.cancelled():
                    return
                exc = t.exception()
                if exc is not None:
                    logger.warning(
                        "Failed closing late Groq SSE response stream",
                        extra={
                            "event": "llm.stream_close_error",
                            "data": {"error_type": type(exc).__name__},
                        },
                    )

            def _close_late_stream(done_task: asyncio.Task[Any]) -> None:
                if done_task.cancelled() or done_task.exception() is not None:
                    return
                try:
                    late_exit = asyncio.get_running_loop().create_task(
                        stream_cm.__aexit__(None, None, None)
                    )
                    self._cleanup_tasks.add(late_exit)
                    late_exit.add_done_callback(self._cleanup_tasks.discard)
                    late_exit.add_done_callback(_log_late_exit_result)
                except RuntimeError:
                    pass

            if enter_task is not None:
                if not enter_task.done():
                    enter_task.cancel()
                    completed, ext = await _wait_task_bounded(
                        enter_task, timeout_seconds=cleanup_timeout
                    )
                    external_cancelled = external_cancelled or ext
                    if not completed:
                        self._cleanup_tasks.add(enter_task)
                        enter_task.add_done_callback(self._cleanup_tasks.discard)
                        logger.warning(
                            "Timed out waiting for Groq stream entry cancellation",
                            extra={
                                "event": "llm.enter_cleanup_timeout",
                                "data": {"timeout_seconds": cleanup_timeout},
                            },
                        )
                        enter_task.add_done_callback(_close_late_stream)
                if enter_task.done() and not enter_task.cancelled():
                    enter_exc = enter_task.exception()
                    if not entered and enter_exc is None:
                        entered = True
            if entered:
                exit_task = asyncio.create_task(stream_cm.__aexit__(None, None, None))
                completed, ext = await _wait_task_bounded(
                    exit_task, timeout_seconds=cleanup_timeout
                )
                external_cancelled = external_cancelled or ext
                if not completed:
                    self._cleanup_tasks.add(exit_task)
                    exit_task.add_done_callback(self._cleanup_tasks.discard)
                    exit_task.cancel()
                    exit_task.add_done_callback(_log_late_exit_result)
                    logger.warning(
                        "Timed out closing Groq SSE response stream",
                        extra={
                            "event": "llm.stream_close_timeout",
                            "data": {"timeout_seconds": cleanup_timeout},
                        },
                    )
                elif not exit_task.cancelled():
                    exit_exc = exit_task.exception()
                    if exit_exc is not None:
                        logger.warning(
                            "Failed closing Groq SSE response stream",
                            extra={
                                "event": "llm.stream_close_error",
                                "data": {"error_type": type(exit_exc).__name__},
                            },
                        )
            if external_cancelled and not in_exception:
                raise asyncio.CancelledError

    async def close(self) -> None:
        """Boundedly drain detached SSE entry/exit cleanup tasks, then close owned client."""
        deadline = time.perf_counter() + 2.0
        while self._cleanup_tasks:
            pending = list(self._cleanup_tasks)
            remaining = max(0.0, deadline - time.perf_counter())
            if remaining <= 0.0:
                for task in pending:
                    if not task.done():
                        task.cancel()
                await asyncio.wait(pending, timeout=0.2)
                for task in pending:
                    if task.done():
                        if not task.cancelled():
                            _ = task.exception()
                        self._cleanup_tasks.discard(task)
                break
            done, not_done = await asyncio.wait(pending, timeout=remaining)
            for task in done:
                if not task.cancelled():
                    _ = task.exception()
                self._cleanup_tasks.discard(task)
            if not_done:
                for task in not_done:
                    task.cancel()
                settled, _ = await asyncio.wait(not_done, timeout=0.2)
                for task in settled:
                    if not task.cancelled():
                        _ = task.exception()
                    self._cleanup_tasks.discard(task)
                break
            # Yield once so done callbacks (e.g., _close_late_stream) enqueue before re-checking.
            await asyncio.sleep(0)

        if self._owns_client and self._http_client is not None:
            client = self._http_client
            self._http_client = None
            await client.aclose()
