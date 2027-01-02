"""Groq Whisper batch REST STT adapter (Tier B — honestly advertises batch-only capability).

Wraps the existing v1 `GroqWhisperSTTService` without modifying or duplicating its HTTP/quality
logic. Buffers bounded PCM16 audio for one utterance, wraps as WAV on `finish_input()`, and emits
one normalized `STTFinalTranscriptEvent` (never fakes partial transcripts).
"""

import asyncio
from collections.abc import AsyncIterator
import logging
from typing import Optional

from app.contracts.stt_contracts import AudioValidationError, STTProviderError
from app.core.async_safety import _retrieve_task_exception, run_shielded_cleanup
from app.core.live_provider_gate import is_valid_api_key
from app.core.logging import sanitize_log_text
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.stt.base import (
    StreamingSTTProvider,
    StreamingSTTSession,
    STTSessionConfig,
    pcm16_to_wav_bytes,
)
from app.services.streaming.stt.events import (
    AudioFormatSpec,
    STTCapabilities,
    STTErrorEvent,
    STTFinalTranscriptEvent,
    STTSessionEndedEvent,
    STTSessionStartedEvent,
    STTStreamEvent,
)
from app.services.stt.groq_whisper import GroqWhisperSTTService

logger = logging.getLogger(__name__)

_SENTINEL = object()
_DEFAULT_MAX_UTTERANCE_BYTES = 960_000  # 30 s @ 16 kHz mono Int16 PCM


class GroqWhisperBatchSTTSession(StreamingSTTSession):
    """Bounded-buffer utterance session adapting batch Groq Whisper REST into `STTStreamEvent`."""

    def __init__(
        self,
        *,
        groq_service: GroqWhisperSTTService,
        model_name: str,
        max_utterance_bytes: int,
        capabilities: STTCapabilities,
        config: STTSessionConfig,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> None:
        self._groq_service = groq_service
        self._model_name = model_name
        self._max_utterance_bytes = max_utterance_bytes
        self._capabilities = capabilities
        self._config = config
        self._cancel_token = cancel_token

        self._buffer = bytearray()
        self._event_queue: asyncio.Queue[object] = asyncio.Queue(maxsize=16)
        self._transcribe_task: Optional[asyncio.Task[None]] = None
        self._input_finished: bool = False
        self._cap_hit: bool = False
        self._cancelled: bool = False
        self._closed: bool = False
        self._sentinel_pushed: bool = False

        if self._cancel_token is not None:
            self._cancel_token.register_cleanup(self.cancel)

    @property
    def capabilities(self) -> STTCapabilities:
        return self._capabilities

    @property
    def is_closed(self) -> bool:
        return self._closed or self._cancelled

    def _enqueue_event(self, item: object) -> None:
        if self._cancelled and item is not _SENTINEL:
            return
        if self._event_queue.full():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._event_queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def _push_sentinel(self) -> None:
        if not self._sentinel_pushed:
            self._sentinel_pushed = True
            self._enqueue_event(_SENTINEL)

    async def start(self) -> None:
        if self._cancelled or self._closed:
            return
        if not is_valid_api_key(self._groq_service._api_key):
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_not_configured",
                    message="GROQ_API_KEY is not configured.",
                    provider="groq",
                    recoverable=True,
                    retryable=False,
                )
            )
            self._push_sentinel()
            return
        self._enqueue_event(
            STTSessionStartedEvent(
                provider="groq",
                model=self._model_name,
                mode="batch",
            )
        )

    async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
        if self._cancelled or self._closed or self._input_finished:
            return

        if pcm_bytes:
            remaining = self._max_utterance_bytes - len(self._buffer)
            if remaining > 0:
                allowed = min(remaining, len(pcm_bytes))
                # Preserve Int16 sample alignment.
                allowed -= allowed % 2
                if allowed > 0:
                    self._buffer.extend(pcm_bytes[:allowed])
                if allowed < len(pcm_bytes) and not self._cap_hit:
                    self._cap_hit = True
                    self._enqueue_event(
                        STTErrorEvent(
                            code="stt_buffer_limit_reached",
                            message=(
                                f"Batch STT utterance buffer capped at "
                                f"{self._max_utterance_bytes} bytes."
                            ),
                            provider="groq",
                            recoverable=True,
                            retryable=False,
                        )
                    )
            elif not self._cap_hit:
                self._cap_hit = True
                self._enqueue_event(
                    STTErrorEvent(
                        code="stt_buffer_limit_reached",
                        message=(
                            f"Batch STT utterance buffer capped at "
                            f"{self._max_utterance_bytes} bytes."
                        ),
                        provider="groq",
                        recoverable=True,
                        retryable=False,
                    )
                )

        if is_eos:
            await self.finish_input()

    async def finish_input(self) -> None:
        if self._input_finished or self._cancelled or self._closed:
            return
        self._input_finished = True

        pcm_snapshot = bytes(self._buffer)
        self._buffer.clear()

        if not pcm_snapshot:
            self._enqueue_event(
                STTFinalTranscriptEvent(
                    text="",
                    provider="groq",
                    is_valid=False,
                    stt_ms=0.0,
                    failure_reason="empty_audio",
                )
            )
            self._enqueue_event(STTSessionEndedEvent(provider="groq", reason="empty_audio"))
            self._push_sentinel()
            return

        if len(pcm_snapshot) % 2 != 0:
            pcm_snapshot = pcm_snapshot[:-1]

        self._transcribe_task = asyncio.create_task(
            self._run_batch_transcription(pcm_snapshot),
            name=f"groq-batch-stt-{self._config.session_id}-{self._config.turn_id}",
        )
        if self._cancel_token is not None:
            self._cancel_token.attach_task(self._transcribe_task)

    async def _run_batch_transcription(self, pcm_snapshot: bytes) -> None:
        try:
            wav_bytes = pcm16_to_wav_bytes(
                pcm_snapshot,
                sample_rate=self._config.sample_rate,
                channels=self._config.channels,
            )
            result = await self._groq_service.transcribe(
                wav_bytes,
                filename="utterance.wav",
                content_type="audio/wav",
            )
            if not self._cancelled:
                raw_stripped = result.text.strip() if result.is_valid else ""
                cleaned = sanitize_log_text(raw_stripped) if result.is_valid else ""
                self._enqueue_event(
                    STTFinalTranscriptEvent(
                        text=cleaned,
                        provider="groq",
                        is_valid=result.is_valid,
                        stt_ms=result.latency_ms,
                        language=result.language,
                        duration_seconds=result.duration_seconds,
                        failure_reason=result.failure_reason,
                        is_sanitized=True,
                        raw_text=raw_stripped,
                    )
                )
                self._enqueue_event(STTSessionEndedEvent(provider="groq", reason="completed"))
        except asyncio.CancelledError:
            raise
        except AudioValidationError as exc:
            if not self._cancelled:
                self._enqueue_event(
                    STTFinalTranscriptEvent(
                        text="",
                        provider="groq",
                        is_valid=False,
                        stt_ms=0.0,
                        failure_reason=exc.code,
                    )
                )
                self._enqueue_event(STTSessionEndedEvent(provider="groq", reason="validation_error"))
            return
        except STTProviderError as exc:
            if not self._cancelled:
                self._enqueue_event(
                    STTErrorEvent(
                        code=exc.code,
                        message=sanitize_log_text(exc.message),
                        provider="groq",
                        recoverable=True,
                        retryable=exc.retryable,
                        status_code=exc.status_code,
                    )
                )
                self._enqueue_event(STTSessionEndedEvent(provider="groq", reason="provider_error"))
            return
        except Exception as exc:
            if not self._cancelled:
                logger.warning(
                    "Groq Whisper batch adapter failed unexpectedly",
                    extra={
                        "event": "stt.batch_adapter_error",
                        "data": {"provider": "groq", "error_type": type(exc).__name__},
                    },
                )
                self._enqueue_event(
                    STTErrorEvent(
                        code="stt_provider_error",
                        message=f"Batch STT failure: {type(exc).__name__}",
                        provider="groq",
                        recoverable=True,
                        retryable=True,
                    )
                )
                self._enqueue_event(STTSessionEndedEvent(provider="groq", reason="error"))
            return
        finally:
            self._push_sentinel()

    async def events(self) -> AsyncIterator[STTStreamEvent]:
        while True:
            item = await self._event_queue.get()
            if item is _SENTINEL:
                return
            if self._cancelled:
                return
            yield item  # type: ignore[misc]

    async def cancel(self, reason: str = "cancelled") -> None:
        if self._cancelled:
            return
        self._cancelled = True
        self._buffer.clear()
        while not self._event_queue.empty():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._push_sentinel()
        logger.info(
            "Groq batch STT session cancelled",
            extra={
                "event": "stt.cancelled",
                "data": {"provider": "groq", "reason": reason},
            },
        )
        await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._buffer.clear()
        current = asyncio.current_task()
        task = self._transcribe_task
        self._transcribe_task = None
        if task is not None and task is not current and not task.done():
            task.cancel()
            task.add_done_callback(_retrieve_task_exception)
        async def _close_inner() -> None:
            if task is not None and task is not current:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(task, return_exceptions=True),
                        timeout=1.0,
                    )
                except asyncio.TimeoutError:
                    task.add_done_callback(_retrieve_task_exception)

        try:
            await run_shielded_cleanup(_close_inner(), timeout=1.5, suppress_exceptions=True)
        finally:
            self._push_sentinel()


class GroqWhisperBatchSTTProvider(StreamingSTTProvider):
    """Tier B batch-compatibility adapter wrapping existing v1 `GroqWhisperSTTService`."""

    provider_name: str = "groq"

    def __init__(
        self,
        *,
        groq_service: GroqWhisperSTTService,
        model_name: str = "whisper-large-v3-turbo",
        max_utterance_bytes: int = _DEFAULT_MAX_UTTERANCE_BYTES,
    ) -> None:
        if max_utterance_bytes < 1024:
            raise ValueError("max_utterance_bytes must be >= 1024")
        self._groq_service = groq_service
        self._model_name = model_name
        self._max_utterance_bytes = max_utterance_bytes
        self._capabilities = STTCapabilities(
            provider_name="groq",
            model_name=model_name,
            tier="batch",
            supports_streaming_input=False,
            supports_partial_transcripts=False,
            supports_final_transcript=True,
            supports_cancellation=True,
            supports_language_detection=True,
            supported_audio_formats=(
                AudioFormatSpec(encoding="pcm_s16le", sample_rate=16000, channels=1),
                AudioFormatSpec(encoding="pcm_s16le", sample_rate=8000, channels=1),
            ),
            supported_languages=("en", "ta", "hi", "auto"),
            requires_endpoint_signal=True,
            max_utterance_bytes=max_utterance_bytes,
        )

    @property
    def capabilities(self) -> STTCapabilities:
        return self._capabilities

    def is_configured(self) -> bool:
        return is_valid_api_key(self._groq_service._api_key)

    def create_session(
        self,
        config: STTSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> StreamingSTTSession:
        return GroqWhisperBatchSTTSession(
            groq_service=self._groq_service,
            model_name=self._model_name,
            max_utterance_bytes=self._max_utterance_bytes,
            capabilities=self._capabilities,
            config=config,
            cancel_token=cancel_token,
        )
