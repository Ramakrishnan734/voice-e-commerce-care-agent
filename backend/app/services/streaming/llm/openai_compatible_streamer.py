"""Generic zero-SDK OpenAI-compatible Chat Completions SSE streaming LLM adapter."""

import asyncio
from collections.abc import AsyncIterator
import logging
import time
from typing import Any, Optional

import httpx

from app.core.live_provider_gate import is_valid_api_key
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import (
    LLMCapabilities,
    ProviderDelta,
    StreamingLLMError,
)
from app.services.streaming.llm.groq_streamer import (
    _CANCELLED,
    _SSE_DONE,
    _await_or_cancel,
    _wait_task_bounded,
    parse_sse_data_line,
)
from app.services.streaming.llm.grounding import GroundedStreamRequest, VisibleTextDetector
from app.services.streaming.providers.errors import (
    parse_retry_after_seconds,
    sanitize_provider_error_message,
    validate_openai_compat_base_url,
)
from app.services.streaming.providers.resilience import (
    RetryPolicy,
    TimeoutBudget,
    execute_with_retry,
)

logger = logging.getLogger(__name__)

ALLOWED_OPENAI_COMPAT_ALIASES: frozenset[str] = frozenset(
    {"openai_compatible", "openai", "gemini"}
)
MAX_SSE_LINE_BYTES = 65_536
MAX_SSE_TOTAL_BYTES = 1_048_576


def _is_valid_sse_content_type(header_value: Optional[str]) -> bool:
    if not header_value:
        return False
    media_type = header_value.split(";", 1)[0].strip().lower()
    return media_type == "text/event-stream"


class OpenAICompatibleResponseStreamer(StreamingLLMProvider):
    """Pooled `httpx.AsyncClient` SSE verbalizer for OpenAI, Gemini compat, or self-hosted hosts."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        provider_name: str = "openai_compatible",
        is_production: bool = False,
        connect_timeout_seconds: float = 2.0,
        first_token_timeout_seconds: float = 2.5,
        overall_timeout_seconds: float = 8.0,
        temperature: float = 0.2,
        max_tokens: int = 120,
        retry_policy: Optional[RetryPolicy] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        sleep_fn: Any = asyncio.sleep,
    ) -> None:
        norm_provider = (provider_name or "").strip().lower()
        if norm_provider not in ALLOWED_OPENAI_COMPAT_ALIASES:
            raise ValueError(
                f"Unsupported OpenAI-compatible provider alias '{provider_name}'. "
                f"Allowed: {sorted(ALLOWED_OPENAI_COMPAT_ALIASES)}."
            )
        norm_model = (model or "").strip()
        if (
            not norm_model
            or len(norm_model) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in norm_model)
        ):
            raise ValueError("model must be a non-empty string (<= 128 chars, no control chars).")

        self._base_url = validate_openai_compat_base_url(base_url, is_production=is_production)
        self._provider_name = norm_provider
        self._api_key = api_key
        self._model = norm_model
        self._is_production = is_production
        self._connect_timeout_seconds = connect_timeout_seconds
        self._first_token_timeout_seconds = first_token_timeout_seconds
        self._overall_timeout_seconds = overall_timeout_seconds
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._retry_policy = retry_policy or RetryPolicy(max_attempts=1)
        self._http_client = http_client
        self._owns_client = http_client is None
        self._sleep_fn = sleep_fn
        self._cleanup_tasks: set[asyncio.Task[Any]] = set()
        self._capabilities = LLMCapabilities(
            provider_name=self._provider_name,
            model_name=self._model,
            supports_token_streaming=True,
            supports_cancellation=True,
            supports_tool_calling=False,
            max_tokens_limit=512,
        )

    @property
    def provider_name(self) -> str:
        return self._provider_name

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
                follow_redirects=False,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                timeout=httpx.Timeout(
                    connect=self._connect_timeout_seconds,
                    read=self._overall_timeout_seconds,
                    write=self._connect_timeout_seconds,
                    pool=self._connect_timeout_seconds,
                ),
            )
            self._owns_client = True
        return self._http_client

    @staticmethod
    def _map_http_status_error(
        status_code: int,
        *,
        retry_after_header: Optional[str] = None,
    ) -> StreamingLLMError:
        retry_after = parse_retry_after_seconds(retry_after_header)
        if 300 <= status_code <= 399:
            return StreamingLLMError(
                "llm_protocol_error",
                f"OpenAI-compatible endpoint returned disallowed redirect (HTTP {status_code}).",
                retryable=False,
                status_code=status_code,
            )
        if status_code in (401, 403):
            return StreamingLLMError(
                "llm_auth_error",
                f"OpenAI-compatible authentication failed (HTTP {status_code}).",
                retryable=False,
                status_code=status_code,
            )
        if status_code == 402:
            return StreamingLLMError(
                "llm_quota_exhausted",
                "OpenAI-compatible quota exhausted (HTTP 402).",
                retryable=False,
                status_code=402,
            )
        if status_code == 408:
            return StreamingLLMError(
                "llm_connect_timeout",
                "OpenAI-compatible request timed out (HTTP 408).",
                retryable=True,
                status_code=408,
            )
        if status_code == 429:
            return StreamingLLMError(
                "llm_rate_limited",
                "OpenAI-compatible rate limit exceeded (HTTP 429).",
                retryable=True,
                status_code=429,
                retry_after_seconds=retry_after,
            )
        if status_code >= 500:
            return StreamingLLMError(
                "llm_provider_error",
                f"OpenAI-compatible server error (HTTP {status_code}).",
                retryable=True,
                status_code=status_code,
            )
        return StreamingLLMError(
            "llm_provider_error",
            f"OpenAI-compatible request rejected (HTTP {status_code}).",
            retryable=False,
            status_code=status_code,
        )

    def _track_cleanup_task(self, task: asyncio.Task[Any]) -> None:
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)

    async def _close_stream_cm_bounded(self, stream_cm: Any, entered: bool) -> None:
        if not entered:
            return
        try:
            await asyncio.wait_for(stream_cm.__aexit__(None, None, None), timeout=1.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(
                "OpenAI-compatible stream close error",
                extra={
                    "event": "llm.stream_close_error",
                    "data": {"provider": self._provider_name, "error_type": type(exc).__name__},
                },
            )

    async def _iter_bounded_sse_lines(
        self,
        response: httpx.Response,
        *,
        cancel_token: TurnCancellationToken,
        budget: TimeoutBudget,
        first_token_deadline: float,
        first_token_seen_ref: list[bool],
    ) -> AsyncIterator[str]:
        byte_iter = response.aiter_bytes()
        buf = bytearray()
        total_bytes = 0
        try:
            while True:
                if cancel_token.is_cancelled:
                    return
                rem_overall = budget.remaining_overall()
                if rem_overall <= 0.0:
                    raise StreamingLLMError(
                        "llm_stream_timeout" if first_token_seen_ref[0] else "llm_first_token_timeout",
                        "OpenAI-compatible streaming overall timeout exceeded.",
                        retryable=not first_token_seen_ref[0],
                    )
                if not first_token_seen_ref[0]:
                    rem_ft = first_token_deadline - time.perf_counter()
                    if rem_ft <= 0.0:
                        raise StreamingLLMError(
                            "llm_first_token_timeout",
                            "OpenAI-compatible first-token timeout exceeded.",
                            retryable=True,
                        )
                    wait_s = min(rem_overall, rem_ft)
                else:
                    wait_s = rem_overall

                try:
                    chunk = await _await_or_cancel(
                        byte_iter.__anext__(),
                        cancel_event=cancel_token.cancel_event,
                        timeout_seconds=wait_s,
                    )
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError as exc:
                    if not first_token_seen_ref[0]:
                        raise StreamingLLMError(
                            "llm_first_token_timeout",
                            "OpenAI-compatible first-token timeout exceeded.",
                            retryable=True,
                        ) from exc
                    raise StreamingLLMError(
                        "llm_stream_timeout",
                        "OpenAI-compatible streaming read timeout exceeded.",
                        retryable=False,
                    ) from exc

                if chunk is _CANCELLED:
                    return
                assert isinstance(chunk, (bytes, bytearray))
                total_bytes += len(chunk)
                if total_bytes > MAX_SSE_TOTAL_BYTES:
                    raise StreamingLLMError(
                        "llm_protocol_error",
                        "OpenAI-compatible SSE stream exceeded total byte limit.",
                        retryable=False,
                    )
                buf.extend(chunk)
                while True:
                    nl_idx = buf.find(b"\n")
                    if nl_idx == -1:
                        if len(buf) > MAX_SSE_LINE_BYTES:
                            raise StreamingLLMError(
                                "llm_protocol_error",
                                "OpenAI-compatible SSE line exceeded maximum byte limit.",
                                retryable=False,
                            )
                        break
                    raw_line = bytes(buf[: nl_idx + 1])
                    del buf[: nl_idx + 1]
                    if len(raw_line) > MAX_SSE_LINE_BYTES:
                        raise StreamingLLMError(
                            "llm_protocol_error",
                            "OpenAI-compatible SSE line exceeded maximum byte limit.",
                            retryable=False,
                        )
                    yield raw_line.decode("utf-8", errors="replace")

            if buf:
                if len(buf) > MAX_SSE_LINE_BYTES:
                    raise StreamingLLMError(
                        "llm_protocol_error",
                        "OpenAI-compatible SSE trailing line exceeded maximum byte limit.",
                        retryable=False,
                    )
                yield bytes(buf).decode("utf-8", errors="replace")
        finally:
            try:
                await asyncio.wait_for(byte_iter.aclose(), timeout=0.5)
            except Exception:
                pass

    async def stream_response(
        self,
        request: GroundedStreamRequest,
        *,
        cancel_token: TurnCancellationToken,
    ) -> AsyncIterator[ProviderDelta]:
        """Open SSE stream with SSRF, redirect, byte-cap, and pre-output retry protections."""
        if not self.is_configured:
            raise StreamingLLMError(
                "llm_not_configured",
                "OpenAI-compatible API key is not configured.",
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

        budget = TimeoutBudget(
            connect_seconds=min(self._connect_timeout_seconds, self._overall_timeout_seconds),
            first_event_seconds=min(self._first_token_timeout_seconds, self._overall_timeout_seconds),
            overall_seconds=self._overall_timeout_seconds,
        )
        first_token_deadline = time.perf_counter() + self._first_token_timeout_seconds
        first_token_seen_ref = [False]
        visible_detector = VisibleTextDetector()

        stream_cm: Any = None
        response: Optional[httpx.Response] = None
        entered = False

        async def _open_once(_attempt: int, active_budget: TimeoutBudget) -> tuple[Any, httpx.Response]:
            open_timeout = active_budget.remaining_connect()
            if open_timeout <= 0.0:
                raise StreamingLLMError(
                    "llm_connect_timeout",
                    "Timed out connecting to OpenAI-compatible endpoint.",
                    retryable=True,
                )
            cm = client.stream(
                "POST",
                url,
                headers=headers,
                json=body,
                follow_redirects=False,
                timeout=httpx.Timeout(
                    connect=open_timeout,
                    read=active_budget.remaining_overall(),
                    write=open_timeout,
                    pool=open_timeout,
                ),
            )
            cm_entered = False
            try:
                res = await _await_or_cancel(
                    cm.__aenter__(),
                    cancel_event=cancel_token.cancel_event,
                    timeout_seconds=open_timeout,
                )
                if res is _CANCELLED:
                    raise asyncio.CancelledError()
                cm_entered = True
                assert isinstance(res, httpx.Response)
                if res.status_code != 200:
                    err = self._map_http_status_error(
                        res.status_code,
                        retry_after_header=res.headers.get("retry-after"),
                    )
                    await self._close_stream_cm_bounded(cm, True)
                    cm_entered = False
                    raise err
                if not _is_valid_sse_content_type(res.headers.get("content-type")):
                    await self._close_stream_cm_bounded(cm, True)
                    cm_entered = False
                    raise StreamingLLMError(
                        "llm_protocol_error",
                        "OpenAI-compatible endpoint did not return text/event-stream.",
                        retryable=False,
                        status_code=res.status_code,
                    )
                return cm, res
            except asyncio.CancelledError:
                await self._close_stream_cm_bounded(cm, cm_entered)
                raise
            except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
                await self._close_stream_cm_bounded(cm, cm_entered)
                raise StreamingLLMError(
                    "llm_connect_timeout",
                    "Timed out connecting to OpenAI-compatible endpoint.",
                    retryable=True,
                ) from exc
            except StreamingLLMError:
                raise
            except httpx.RequestError as exc:
                await self._close_stream_cm_bounded(cm, cm_entered)
                safe_msg = sanitize_provider_error_message(
                    f"OpenAI-compatible connection failed ({type(exc).__name__}).",
                    secrets=(self._api_key or "",),
                )
                raise StreamingLLMError(
                    "llm_provider_error",
                    safe_msg,
                    retryable=True,
                ) from exc

        cm_closed = False

        async def _close_active_cm_once() -> None:
            nonlocal entered, cm_closed
            if cm_closed or not entered or stream_cm is None:
                return
            cm_closed = True
            entered = False
            await self._close_stream_cm_bounded(stream_cm, True)

        async def _cleanup_on_cancel() -> None:
            if entered and not cm_closed:
                task = asyncio.create_task(_close_active_cm_once())
                self._track_cleanup_task(task)
                await _wait_task_bounded(task, timeout_seconds=1.0)

        cancel_token.register_cleanup(_cleanup_on_cancel)
        try:
            try:
                stream_cm, response = await execute_with_retry(
                    _open_once,
                    policy=self._retry_policy,
                    budget=budget,
                    layer="llm",
                    provider=self._provider_name,
                    cancel_token=cancel_token,
                    has_emitted_output=lambda: first_token_seen_ref[0],
                    sleep_fn=self._sleep_fn,
                )
                entered = True
            except asyncio.CancelledError:
                if cancel_token.is_cancelled:
                    return
                raise

            async for raw_line in self._iter_bounded_sse_lines(
                response,
                cancel_token=cancel_token,
                budget=budget,
                first_token_deadline=first_token_deadline,
                first_token_seen_ref=first_token_seen_ref,
            ):
                if cancel_token.is_cancelled:
                    return
                parsed = parse_sse_data_line(raw_line)
                if parsed is None:
                    continue
                if parsed == _SSE_DONE:
                    return
                assert isinstance(parsed, dict)
                choices = parsed.get("choices")
                if not isinstance(choices, list) or not choices:
                    continue
                first_choice = choices[0]
                if not isinstance(first_choice, dict):
                    continue
                delta = first_choice.get("delta") or {}
                if not isinstance(delta, dict):
                    delta = {}
                content = delta.get("content")
                finish_reason = first_choice.get("finish_reason")
                if isinstance(content, str) and content:
                    if not first_token_seen_ref[0] and visible_detector.feed(content):
                        first_token_seen_ref[0] = True
                    yield ProviderDelta(
                        text=content,
                        finish_reason=finish_reason if isinstance(finish_reason, str) else None,
                    )
                elif isinstance(finish_reason, str) and finish_reason:
                    yield ProviderDelta(text="", finish_reason=finish_reason)
        except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
            raise StreamingLLMError(
                "llm_stream_timeout" if first_token_seen_ref[0] else "llm_first_token_timeout",
                "Timed out reading from OpenAI-compatible stream.",
                retryable=not first_token_seen_ref[0],
            ) from exc
        except httpx.RequestError as exc:
            safe_msg = sanitize_provider_error_message(
                f"OpenAI-compatible stream interrupted ({type(exc).__name__}).",
                secrets=(self._api_key or "",),
            )
            raise StreamingLLMError(
                "llm_provider_error",
                safe_msg,
                retryable=not first_token_seen_ref[0],
            ) from exc
        finally:
            await _close_active_cm_once()

    async def close(self) -> None:
        """Drain tracked cancellation cleanup tasks and close owned HTTP client."""
        if self._cleanup_tasks:
            pending = list(self._cleanup_tasks)
            await asyncio.gather(*pending, return_exceptions=True)
            self._cleanup_tasks.clear()
        if self._owns_client and self._http_client is not None:
            client = self._http_client
            self._http_client = None
            await client.aclose()
