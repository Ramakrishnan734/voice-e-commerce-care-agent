"""Deterministic zero-network mock STT provider for offline tests and benchmark harness."""

import asyncio
from collections.abc import AsyncIterator
import time
from typing import Optional

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.stt.base import (
    StreamingSTTProvider,
    StreamingSTTSession,
    STTSessionConfig,
)
from app.services.streaming.stt.events import (
    AudioFormatSpec,
    STTCapabilities,
    STTErrorEvent,
    STTFinalTranscriptEvent,
    STTMode,
    STTPartialTranscriptEvent,
    STTSessionEndedEvent,
    STTSessionStartedEvent,
    STTStreamEvent,
)

_SENTINEL = object()
_QUEUE_MAXSIZE = 64


class MockStreamingSTTSession(StreamingSTTSession):
    """Deterministic in-memory STT session supporting partials, cancellation, and fault injection."""

    def __init__(
        self,
        *,
        capabilities: STTCapabilities,
        config: STTSessionConfig,
        cancel_token: Optional[TurnCancellationToken] = None,
        partial_texts: tuple[str, ...] = ("check my",),
        final_text: str = "check my order",
        language: str = "en-IN",
        start_delay_seconds: float = 0.0,
        final_delay_seconds: float = 0.0,
        error_event: Optional[STTErrorEvent] = None,
    ) -> None:
        self._capabilities = capabilities
        self._config = config
        self._cancel_token = cancel_token
        self._partial_texts = partial_texts
        self._final_text = final_text
        self._language = language
        self._start_delay_seconds = start_delay_seconds
        self._final_delay_seconds = final_delay_seconds
        self._error_event = error_event

        self._queue: asyncio.Queue[object] = asyncio.Queue(maxsize=_QUEUE_MAXSIZE)
        self._started = False
        self._closed = False
        self._finished = False
        self._sentinel_sent = False
        self._audio_bytes = 0
        self._started_at = time.perf_counter()

        if self._cancel_token is not None:
            self._cancel_token.register_cleanup(self.close)

    @property
    def capabilities(self) -> STTCapabilities:
        return self._capabilities

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _push(self, item: object) -> None:
        if self._sentinel_sent and item is _SENTINEL:
            return
        try:
            self._queue.put_nowait(item)
            if item is _SENTINEL:
                self._sentinel_sent = True
        except asyncio.QueueFull:
            pass

    async def start(self) -> None:
        if self._closed:
            return
        if self._start_delay_seconds > 0.0:
            await asyncio.sleep(self._start_delay_seconds)
        if self._closed or (self._cancel_token is not None and self._cancel_token.is_cancelled):
            return
        self._started = True
        self._started_at = time.perf_counter()
        self._push(
            STTSessionStartedEvent(
                provider=self._capabilities.provider_name,
                model=self._capabilities.model_name,
                mode=self._capabilities.tier,
            )
        )
        if self._error_event is not None:
            self._push(self._error_event)
            self._push(_SENTINEL)

    async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
        if self._closed or self._finished:
            return
        self._audio_bytes += len(pcm_bytes)
        if self._capabilities.supports_partial_transcripts and self._partial_texts and self._error_event is None:
            elapsed_ms = round((time.perf_counter() - self._started_at) * 1000.0, 2)
            for partial in self._partial_texts:
                if self._closed or (self._cancel_token is not None and self._cancel_token.is_cancelled):
                    return
                self._push(
                    STTPartialTranscriptEvent(
                        text=partial,
                        provider=self._capabilities.provider_name,
                        latency_ms=elapsed_ms,
                        language=self._language,
                    )
                )
        if is_eos:
            await self.finish_input()

    async def finish_input(self) -> None:
        if self._closed or self._finished:
            return
        self._finished = True
        if self._error_event is not None:
            return
        if self._final_delay_seconds > 0.0:
            await asyncio.sleep(self._final_delay_seconds)
        if self._closed or (self._cancel_token is not None and self._cancel_token.is_cancelled):
            return
        elapsed_ms = round((time.perf_counter() - self._started_at) * 1000.0, 2)
        duration_s = round(self._audio_bytes / float(max(1, self._config.sample_rate * 2)), 3)
        self._push(
            STTFinalTranscriptEvent(
                text=self._final_text,
                provider=self._capabilities.provider_name,
                is_valid=bool(self._final_text.strip()),
                stt_ms=elapsed_ms,
                language=self._language,
                duration_seconds=duration_s,
                raw_text=self._final_text,
            )
        )
        self._push(
            STTSessionEndedEvent(
                provider=self._capabilities.provider_name,
                reason="completed",
                audio_duration_s=duration_s,
            )
        )
        self._push(_SENTINEL)

    async def events(self) -> AsyncIterator[STTStreamEvent]:
        while True:
            item = await self._queue.get()
            if item is _SENTINEL:
                return
            yield item  # type: ignore[misc]

    async def cancel(self, reason: str = "cancelled") -> None:
        del reason
        await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._push(_SENTINEL)


class MockStreamingSTTProvider(StreamingSTTProvider):
    """Non-production mock STT provider implementing the existing `StreamingSTTProvider` ABC."""

    provider_name: str = "mock"

    def __init__(
        self,
        *,
        tier: STTMode = "streaming",
        model_name: str = "mock-stt-v1",
        configured: bool = True,
        partial_texts: tuple[str, ...] = ("check my",),
        final_text: str = "check my order",
        language: str = "en-IN",
        start_delay_seconds: float = 0.0,
        final_delay_seconds: float = 0.0,
        error_event: Optional[STTErrorEvent] = None,
    ) -> None:
        self._configured = configured
        self._partial_texts = partial_texts
        self._final_text = final_text
        self._language = language
        self._start_delay_seconds = start_delay_seconds
        self._final_delay_seconds = final_delay_seconds
        self._error_event = error_event
        self.sessions_created: list[MockStreamingSTTSession] = []
        self._capabilities = STTCapabilities(
            provider_name="mock",
            model_name=model_name,
            tier=tier,
            supports_streaming_input=(tier == "streaming"),
            supports_partial_transcripts=(tier == "streaming"),
            supports_final_transcript=True,
            supports_cancellation=True,
            supports_language_detection=True,
            supported_audio_formats=(
                AudioFormatSpec(encoding="pcm_s16le", sample_rate=16000, channels=1),
                AudioFormatSpec(encoding="pcm_s16le", sample_rate=8000, channels=1),
            ),
            supported_languages=("en-IN", "ta-IN", "hi-IN", "auto"),
            requires_endpoint_signal=True,
        )

    @property
    def capabilities(self) -> STTCapabilities:
        return self._capabilities

    def is_configured(self) -> bool:
        return self._configured

    def create_session(
        self,
        config: STTSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> MockStreamingSTTSession:
        session = MockStreamingSTTSession(
            capabilities=self._capabilities,
            config=config,
            cancel_token=cancel_token,
            partial_texts=self._partial_texts,
            final_text=self._final_text,
            language=self._language,
            start_delay_seconds=self._start_delay_seconds,
            final_delay_seconds=self._final_delay_seconds,
            error_event=self._error_event,
        )
        self.sessions_created.append(session)
        return session
