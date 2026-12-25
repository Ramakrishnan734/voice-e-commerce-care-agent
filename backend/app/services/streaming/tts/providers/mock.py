"""Deterministic zero-network mock streaming TTS provider for offline unit/integration tests."""

import asyncio
from collections.abc import AsyncIterator
import logging
from typing import Any, Optional

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
)
from app.services.streaming.tts.base import (
    StreamingTTSProvider,
    StreamingTTSSession,
    TTSSessionConfig,
)
from app.services.streaming.tts.events import (
    TTSAlignmentEvent,
    TTSAudioChunkEvent,
    TTSCapabilities,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSSessionStartedEvent,
    TTSStreamEvent,
)

logger = logging.getLogger(__name__)
_SENTINEL = object()


class MockStreamingTTSSession(StreamingTTSSession):
    """Deterministic in-memory streaming TTS session with configurable faults and delays."""

    def __init__(
        self,
        *,
        capabilities: TTSCapabilities,
        config: TTSSessionConfig,
        cancel_token: Optional[TurnCancellationToken] = None,
        chunk_size_bytes: int = 960,
        chunks_per_clause: int = 2,
        chunk_delay_seconds: float = 0.0,
        start_delay_seconds: float = 0.0,
        cancel_delay_seconds: float = 0.0,
        emit_alignment: bool = False,
        alignment_override: Optional[TTSAlignmentEvent] = None,
        empty_audio: bool = False,
        error_on_start: Optional[TTSErrorEvent] = None,
        error_after_chunks: Optional[tuple[int, TTSErrorEvent]] = None,
        hold_before_first_audio_event: Optional[asyncio.Event] = None,
        on_send_text_event: Optional[asyncio.Event] = None,
    ) -> None:
        self._capabilities = capabilities
        self._config = config
        self._cancel_token = cancel_token
        self._chunk_size_bytes = max(1, chunk_size_bytes)
        self._chunks_per_clause = max(1, chunks_per_clause)
        self._chunk_delay_seconds = chunk_delay_seconds
        self._start_delay_seconds = start_delay_seconds
        self._cancel_delay_seconds = cancel_delay_seconds
        self._emit_alignment = emit_alignment and config.emit_alignment
        self._alignment_override = alignment_override
        self._empty_audio = empty_audio
        self._error_on_start = error_on_start
        self._error_after_chunks = error_after_chunks
        self._hold_before_first_audio_event = hold_before_first_audio_event
        self._on_send_text_event = on_send_text_event

        self._event_queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=128)
        self._sentinel_pushed = False
        self._cancelled = False
        self._closed = False
        self._finished_input = False
        self._chunk_index = 0
        self._total_bytes = 0
        self._error_emitted = False

        # Test inspection telemetry
        self.started: bool = False
        self.cancelled: bool = False
        self.closed: bool = False
        self.cancel_reason: Optional[str] = None
        self.finish_input_called: bool = False
        self.received_clauses: list[str] = []
        self.flushed_flags: list[bool] = []
        self.cleanup_completed: bool = False

        if self._cancel_token is not None:
            self._cancel_token.register_cleanup(self.cancel)

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._capabilities

    @property
    def is_closed(self) -> bool:
        return self._closed or self._cancelled

    def _push_sentinel(self) -> None:
        if not self._sentinel_pushed:
            self._sentinel_pushed = True
            try:
                self._event_queue.put_nowait(_SENTINEL)
            except asyncio.QueueFull:
                pass

    async def _emit(self, event: TTSStreamEvent) -> None:
        if self._cancelled:
            return
        await self._event_queue.put(event)

    async def start(self) -> None:
        if self._cancelled or self._closed:
            return
        if self._start_delay_seconds > 0:
            await asyncio.sleep(self._start_delay_seconds)
        if self._cancelled or self._closed:
            return
        self.started = True
        if self._error_on_start is not None:
            self._error_emitted = True
            await self._emit(self._error_on_start)
            self._push_sentinel()
            return
        await self._emit(
            TTSSessionStartedEvent(
                provider=self._capabilities.provider_name,
                model=self._capabilities.model_name,
                codec=self._config.codec,
                sample_rate=self._config.sample_rate,
                voice_id=self._config.voice_id,
            )
        )

    async def send_text(self, text: str, *, flush: bool = False) -> None:
        if self._cancelled or self._closed or self._error_emitted:
            return
        if not text or not text.strip():
            return
        self.received_clauses.append(text)
        self.flushed_flags.append(bool(flush))
        if self._on_send_text_event is not None:
            self._on_send_text_event.set()
        if self._empty_audio:
            return

        if self._chunk_index == 0 and self._hold_before_first_audio_event is not None:
            await self._hold_before_first_audio_event.wait()
            if self._cancelled or self._closed:
                return

        for _ in range(self._chunks_per_clause):
            if self._cancelled or self._closed:
                return
            if (
                self._error_after_chunks is not None
                and self._chunk_index >= self._error_after_chunks[0]
            ):
                self._error_emitted = True
                await self._emit(self._error_after_chunks[1])
                self._push_sentinel()
                return
            if self._chunk_delay_seconds > 0:
                await asyncio.sleep(self._chunk_delay_seconds)
                if self._cancelled or self._closed:
                    return
            if self._config.codec == CODEC_MP3:
                sample = b"\xff\xfb\x90\x00" * max(1, self._chunk_size_bytes // 4)
                chunk_bytes = sample[: self._chunk_size_bytes]
            else:
                pattern_byte = (self._chunk_index + 1) & 0x7F
                chunk_bytes = bytes([pattern_byte, 0x01]) * (self._chunk_size_bytes // 2)
                if self._chunk_size_bytes % 2 == 1:
                    chunk_bytes += bytes([pattern_byte])
            idx = self._chunk_index
            self._chunk_index += 1
            self._total_bytes += len(chunk_bytes)
            await self._emit(
                TTSAudioChunkEvent(
                    audio_bytes=chunk_bytes,
                    codec=self._config.codec,
                    sample_rate=self._config.sample_rate,
                    chunk_index=idx,
                )
            )
            if self._emit_alignment:
                if self._alignment_override is not None:
                    await self._emit(self._alignment_override)
                else:
                    chars = tuple(text[: min(8, len(text))])
                    starts = tuple(i * 20 for i in range(len(chars)))
                    durs = tuple(20 for _ in range(len(chars)))
                    await self._emit(
                        TTSAlignmentEvent(
                            chars=chars,
                            start_times_ms=starts,
                            durations_ms=durs,
                            offset_chars=idx * 8,
                            normalized=False,
                        )
                    )

    async def finish_input(self) -> None:
        if self._finished_input or self._cancelled or self._closed:
            return
        self._finished_input = True
        self.finish_input_called = True
        if self._error_emitted:
            self._push_sentinel()
            return
        await self._emit(
            TTSSessionEndEvent(
                total_bytes=self._total_bytes,
                provider_chunks=self._chunk_index,
                finish_reason="completed",
            )
        )
        self._push_sentinel()

    async def events(self) -> AsyncIterator[TTSStreamEvent]:
        while True:
            item = await self._event_queue.get()
            if item is _SENTINEL:
                return
            yield item

    async def cancel(self, reason: str = "cancelled") -> None:
        if self._cancelled:
            return
        self._cancelled = True
        self.cancelled = True
        self.cancel_reason = reason
        self._push_sentinel()
        if self._cancel_delay_seconds > 0:
            await asyncio.sleep(self._cancel_delay_seconds)
        self.closed = True
        self._closed = True
        self.cleanup_completed = True

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.closed = True
        self._push_sentinel()
        self.cleanup_completed = True


class MockStreamingTTSProvider(StreamingTTSProvider):
    """Factory creating deterministic `MockStreamingTTSSession` instances (zero network)."""

    def __init__(
        self,
        *,
        provider_name: str = "mock",
        model_name: str = "mock-tts-v1",
        is_configured: bool = True,
        supports_alignment: bool = True,
        supported_codecs: tuple[int, ...] = (
            CODEC_PCM_S16LE_24K,
            CODEC_PCM_S16LE_16K,
            CODEC_PCM_S16LE_8K,
            CODEC_MP3,
        ),
        chunk_size_bytes: int = 960,
        chunks_per_clause: int = 2,
        chunk_delay_seconds: float = 0.0,
        start_delay_seconds: float = 0.0,
        cancel_delay_seconds: float = 0.0,
        emit_alignment: bool = False,
        alignment_override: Optional[TTSAlignmentEvent] = None,
        empty_audio: bool = False,
        error_on_start: Optional[TTSErrorEvent] = None,
        error_after_chunks: Optional[tuple[int, TTSErrorEvent]] = None,
        hold_before_first_audio_event: Optional[asyncio.Event] = None,
        on_send_text_event: Optional[asyncio.Event] = None,
    ) -> None:
        self._is_configured = is_configured
        self._chunk_size_bytes = chunk_size_bytes
        self._chunks_per_clause = chunks_per_clause
        self._chunk_delay_seconds = chunk_delay_seconds
        self._start_delay_seconds = start_delay_seconds
        self._cancel_delay_seconds = cancel_delay_seconds
        self._emit_alignment = emit_alignment
        self._alignment_override = alignment_override
        self._empty_audio = empty_audio
        self._error_on_start = error_on_start
        self._error_after_chunks = error_after_chunks
        self._hold_before_first_audio_event = hold_before_first_audio_event
        self._on_send_text_event = on_send_text_event
        self.sessions_created: list[MockStreamingTTSSession] = []
        self.provider_closed: bool = False
        self._capabilities = TTSCapabilities(
            provider_name=provider_name,
            model_name=model_name,
            supports_streaming_input=True,
            supports_streaming_output=True,
            supports_alignment=supports_alignment,
            supports_server_cancel=True,
            supported_codecs=supported_codecs,
            supported_sample_rates=(24000, 16000, 8000, 44100),
            max_chars_per_message=500,
        )

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._capabilities

    @property
    def is_configured(self) -> bool:
        return self._is_configured

    def create_session(
        self,
        config: TTSSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> MockStreamingTTSSession:
        session = MockStreamingTTSSession(
            capabilities=self._capabilities,
            config=config,
            cancel_token=cancel_token,
            chunk_size_bytes=self._chunk_size_bytes,
            chunks_per_clause=self._chunks_per_clause,
            chunk_delay_seconds=self._chunk_delay_seconds,
            start_delay_seconds=self._start_delay_seconds,
            cancel_delay_seconds=self._cancel_delay_seconds,
            emit_alignment=self._emit_alignment,
            alignment_override=self._alignment_override,
            empty_audio=self._empty_audio,
            error_on_start=self._error_on_start,
            error_after_chunks=self._error_after_chunks,
            hold_before_first_audio_event=self._hold_before_first_audio_event,
            on_send_text_event=self._on_send_text_event,
        )
        self.sessions_created.append(session)
        return session

    async def close(self) -> None:
        self.provider_closed = True
