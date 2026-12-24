"""Deterministic mock streaming LLM provider for unit and WebSocket integration tests."""

import asyncio
from collections.abc import AsyncIterator
from typing import Optional

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import (
    LLMCapabilities,
    LLMErrorCode,
    ProviderDelta,
    StreamingLLMError,
)
from app.services.streaming.llm.grounding import GroundedStreamRequest


class MockResponseStreamer(StreamingLLMProvider):
    """Configurable deterministic streaming provider with zero external network calls."""

    def __init__(
        self,
        *,
        tokens: Optional[list[str]] = None,
        chunk_delay_seconds: float = 0.0,
        fail_after_tokens: Optional[int] = None,
        error_code: LLMErrorCode = "llm_provider_error",
        configured: bool = True,
        model_name: str = "mock-llm",
        inject_think_prefix: Optional[str] = None,
        emit_empty: bool = False,
        finish_reason: str = "stop",
    ) -> None:
        self._tokens = list(tokens) if tokens is not None else ["Your ", "order ", "is shipped."]
        self._chunk_delay_seconds = chunk_delay_seconds
        self._fail_after_tokens = fail_after_tokens
        self._error_code = error_code
        self._configured = configured
        self._model_name = model_name
        self._inject_think_prefix = inject_think_prefix
        self._emit_empty = emit_empty
        self._finish_reason = finish_reason
        self.calls: list[GroundedStreamRequest] = []
        self.closed: bool = False
        self.stream_aborted_on_cancel: bool = False
        self._capabilities = LLMCapabilities(
            provider_name="mock",
            model_name=self._model_name,
            supports_token_streaming=True,
            supports_cancellation=True,
            supports_tool_calling=False,
            max_tokens_limit=512,
        )

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def capabilities(self) -> LLMCapabilities:
        return self._capabilities

    @property
    def is_configured(self) -> bool:
        return self._configured

    async def stream_response(
        self,
        request: GroundedStreamRequest,
        *,
        cancel_token: TurnCancellationToken,
    ) -> AsyncIterator[ProviderDelta]:
        if not self._configured:
            raise StreamingLLMError(
                "llm_not_configured",
                "Mock LLM provider is marked unconfigured.",
                retryable=False,
            )
        self.calls.append(request)

        if self._emit_empty:
            yield ProviderDelta(text="", finish_reason=self._finish_reason)
            return

        if self._inject_think_prefix is not None:
            if cancel_token.is_cancelled:
                self.stream_aborted_on_cancel = True
                return
            yield ProviderDelta(text=self._inject_think_prefix)

        emitted = 0
        for idx, tok in enumerate(self._tokens):
            if cancel_token.is_cancelled:
                self.stream_aborted_on_cancel = True
                return
            if self._fail_after_tokens is not None and emitted >= self._fail_after_tokens:
                raise StreamingLLMError(
                    self._error_code,
                    f"Simulated mock failure ({self._error_code}).",
                    retryable=True,
                )
            if self._chunk_delay_seconds > 0:
                try:
                    await asyncio.wait_for(
                        cancel_token.cancel_event.wait(),
                        timeout=self._chunk_delay_seconds,
                    )
                    self.stream_aborted_on_cancel = True
                    return
                except asyncio.TimeoutError:
                    pass
            is_last = idx == len(self._tokens) - 1
            yield ProviderDelta(
                text=tok,
                finish_reason=self._finish_reason if is_last else None,
            )
            emitted += 1

        if self._fail_after_tokens is not None and emitted >= self._fail_after_tokens:
            raise StreamingLLMError(
                self._error_code,
                f"Simulated mock failure ({self._error_code}).",
                retryable=True,
            )

    async def close(self) -> None:
        self.closed = True
