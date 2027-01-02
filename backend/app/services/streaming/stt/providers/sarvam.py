"""Sarvam AI Saaras Realtime WebSocket STT adapter (Tier A — true streaming STT).

Official endpoint (verified Dec 2026): `wss://api.sarvam.ai/speech-to-text-realtime/ws`.
Default model: `saaras:v4`. Authentication header: `Api-Subscription-Key` (never in URL).
"""

import asyncio
import base64
from collections.abc import AsyncIterator, Callable
import json
import logging
import time
from typing import Any, Optional
from urllib.parse import urlencode

import websockets

from app.core.async_safety import _retrieve_task_exception, run_shielded_cleanup
from app.core.live_provider_gate import is_valid_api_key
from app.core.logging import sanitize_log_text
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
    STTPartialTranscriptEvent,
    STTSessionEndedEvent,
    STTSessionStartedEvent,
    STTStreamEvent,
)

logger = logging.getLogger(__name__)

SARVAM_DEFAULT_WS_URL = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
SARVAM_MAX_FRAME_BYTES = 16_000  # 500 ms @ 16 kHz mono Int16 PCM (Sarvam fast-mode frame cap)

_SARVAM_SUPPORTED_LANGUAGES: tuple[str, ...] = (
    "auto",
    "en-IN",
    "hi-IN",
    "bn-IN",
    "kn-IN",
    "ml-IN",
    "mr-IN",
    "or-IN",
    "pa-IN",
    "ta-IN",
    "te-IN",
    "gu-IN",
    "as-IN",
    "ur-IN",
    "ne-IN",
    "kok-IN",
    "ks-IN",
    "sd-IN",
    "sa-IN",
    "sat-IN",
    "mni-IN",
    "brx-IN",
    "mai-IN",
    "doi-IN",
)

_NON_RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "invalid_subscription_key",
        "invalid_request",
        "invalid_model",
        "beta_access_required",
    }
)

_SENTINEL = object()
_EVENT_QUEUE_MAXSIZE = 128


def _chunk_pcm_even(pcm_bytes: bytes, max_bytes: int = SARVAM_MAX_FRAME_BYTES) -> list[bytes]:
    """Slice PCM16 bytes into even-length chunks not exceeding `max_bytes`."""
    safe_cap = max_bytes - (max_bytes % 2)
    if safe_cap < 2:
        raise ValueError("max_bytes must be >= 2")
    if len(pcm_bytes) <= safe_cap:
        return [pcm_bytes]
    return [pcm_bytes[i : i + safe_cap] for i in range(0, len(pcm_bytes), safe_cap)]


class SarvamSaarasStreamingSession(StreamingSTTSession):
    """One live WebSocket session against Sarvam Saaras Realtime (`saaras:v4`)."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        ws_url: str,
        model: str,
        default_language: str,
        default_mode: str,
        stream_type: str,
        endpointing: str,
        connect_timeout_seconds: float,
        final_timeout_seconds: float,
        capabilities: STTCapabilities,
        config: STTSessionConfig,
        cancel_token: Optional[TurnCancellationToken] = None,
        ws_connect_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._api_key = api_key
        self._ws_url = ws_url
        self._model = model
        self._default_language = default_language
        self._default_mode = default_mode
        self._stream_type = stream_type
        self._endpointing = endpointing
        self._connect_timeout_seconds = connect_timeout_seconds
        self._final_timeout_seconds = final_timeout_seconds
        self._capabilities = capabilities
        self._config = config
        self._cancel_token = cancel_token
        self._ws_connect_factory = ws_connect_factory or websockets.connect

        self._ws_cm: Any = None
        self._ws: Any = None
        self._recv_task: Optional[asyncio.Task[None]] = None
        self._final_timer_task: Optional[asyncio.Task[None]] = None
        self._event_queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)

        self._started_at: float = 0.0
        self._finished_at: Optional[float] = None
        self._speech_started: bool = False
        self._input_finished: bool = False
        self._final_emitted: bool = False
        self._cancelled: bool = False
        self._closed: bool = False
        self._seen_final_indices: set[int] = set()
        self._seen_final_no_idx: bool = False
        self._sentinel_pushed: bool = False

        if self._cancel_token is not None:
            self._cancel_token.register_cleanup(self.cancel)

    @property
    def capabilities(self) -> STTCapabilities:
        return self._capabilities

    @property
    def is_closed(self) -> bool:
        return self._closed or self._cancelled

    def build_ws_url(self) -> str:
        """Build the Sarvam Realtime WSS URL with query params (never includes API key)."""
        language = (self._config.language or self._default_language).strip()
        mode = (self._config.mode or self._default_mode).strip().lower()
        params: dict[str, str] = {
            "language_code": language,
            "model": self._model,
            "stream_type": self._stream_type,
            "mode": mode,
            "endpointing": self._endpointing,
            "encoding": "linear16",
            "sample_rate": str(self._config.sample_rate),
        }
        if self._config.keyterms:
            params["keyterms"] = json.dumps(list(self._config.keyterms)[:50])
        separator = "&" if "?" in self._ws_url else "?"
        return f"{self._ws_url}{separator}{urlencode(params)}"

    def _enqueue_event(self, item: Any) -> None:
        if self._cancelled and item is not _SENTINEL:
            return
        if self._event_queue.full():
            if item is _SENTINEL:
                try:
                    self._event_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            elif isinstance(item, STTPartialTranscriptEvent):
                # Drop oldest partial under backpressure to protect finals/errors.
                try:
                    self._event_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            else:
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
        """Open the Sarvam WebSocket connection and spawn the event receiver task."""
        if self._cancelled or self._closed:
            return
        if not is_valid_api_key(self._api_key):
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_not_configured",
                    message="SARVAM_API_KEY is not configured.",
                    provider="sarvam",
                    recoverable=True,
                    retryable=False,
                )
            )
            self._push_sentinel()
            return
        if self._config.sample_rate not in (8000, 16000):
            self._enqueue_event(
                STTErrorEvent(
                    code="unsupported_sample_rate",
                    message="Sarvam Realtime STT supports only 8000 Hz or 16000 Hz mono PCM16.",
                    provider="sarvam",
                    recoverable=True,
                    retryable=False,
                )
            )
            self._push_sentinel()
            return

        url = self.build_ws_url()
        headers = {"Api-Subscription-Key": str(self._api_key)}
        self._started_at = time.perf_counter()

        try:
            conn_obj = self._ws_connect_factory(
                url,
                additional_headers=headers,
                open_timeout=self._connect_timeout_seconds,
            )
            if hasattr(conn_obj, "__aenter__"):
                self._ws_cm = conn_obj
                self._ws = await asyncio.wait_for(
                    conn_obj.__aenter__(),
                    timeout=self._connect_timeout_seconds,
                )
            else:
                self._ws = await asyncio.wait_for(
                    conn_obj,
                    timeout=self._connect_timeout_seconds,
                )
        except asyncio.CancelledError:
            await self.cancel("cancelled_during_connect")
            raise
        except (TimeoutError, asyncio.TimeoutError):
            logger.warning(
                "Sarvam Realtime STT connection timed out",
                extra={"event": "stt.connect_timeout", "data": {"provider": "sarvam"}},
            )
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_connect_timeout",
                    message="Sarvam Realtime STT connection timed out.",
                    provider="sarvam",
                    recoverable=True,
                    retryable=True,
                    status_code=504,
                )
            )
            self._push_sentinel()
            return
        except Exception as exc:
            logger.warning(
                "Sarvam Realtime STT connection failed",
                extra={
                    "event": "stt.connect_failed",
                    "data": {"provider": "sarvam", "error_type": type(exc).__name__},
                },
            )
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_network_error",
                    message=f"Sarvam Realtime STT connection error: {type(exc).__name__}",
                    provider="sarvam",
                    recoverable=True,
                    retryable=True,
                )
            )
            self._push_sentinel()
            return

        if self._cancelled:
            await self.close()
            return

        self._recv_task = asyncio.create_task(
            self._receive_loop(),
            name=f"sarvam-stt-recv-{self._config.session_id}-{self._config.turn_id}",
        )
        if self._cancel_token is not None:
            self._cancel_token.attach_task(self._recv_task)

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._ws is None or self._cancelled or self._closed:
            return
        await self._ws.send(json.dumps(payload, separators=(",", ":")))

    async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
        """Forward raw PCM16 chunks as base64 `audio_input` events within Sarvam's frame cap."""
        if self._cancelled or self._closed or self._input_finished:
            return
        if self._ws is None:
            if is_eos:
                self._input_finished = True
            return

        try:
            if pcm_bytes:
                if len(pcm_bytes) % 2 != 0:
                    self._enqueue_event(
                        STTErrorEvent(
                            code="misaligned_pcm_payload",
                            message="PCM16 audio chunk length must be even.",
                            provider="sarvam",
                            recoverable=True,
                            retryable=False,
                        )
                    )
                    return
                if self._endpointing == "manual" and not self._speech_started:
                    await self._send_json({"event": "speech_start"})
                    self._speech_started = True

                for chunk in _chunk_pcm_even(pcm_bytes, SARVAM_MAX_FRAME_BYTES):
                    if self._cancelled or self._closed:
                        return
                    b64 = base64.b64encode(chunk).decode("ascii")
                    await self._send_json({"event": "audio_input", "audio": b64})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Sarvam Realtime STT audio send failed",
                extra={
                    "event": "stt.send_failed",
                    "data": {"provider": "sarvam", "error_type": type(exc).__name__},
                },
            )
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_network_error",
                    message=f"Failed to send audio to Sarvam: {type(exc).__name__}",
                    provider="sarvam",
                    recoverable=True,
                    retryable=True,
                )
            )
            await self.close()
            return

        if is_eos:
            await self.finish_input()

    async def finish_input(self) -> None:
        """Finalize the current utterance input and arm the final-transcript timeout."""
        if self._input_finished or self._cancelled or self._closed:
            return
        self._input_finished = True
        self._finished_at = time.perf_counter()

        if self._ws is None:
            self._push_sentinel()
            return

        if self._endpointing == "manual" and not self._speech_started:
            self._final_emitted = True
            self._enqueue_event(
                STTFinalTranscriptEvent(
                    text="",
                    provider="sarvam",
                    is_valid=False,
                    stt_ms=0.0,
                    failure_reason="empty_audio",
                )
            )
            self._enqueue_event(STTSessionEndedEvent(provider="sarvam", reason="empty_audio"))
            self._push_sentinel()
            return

        try:
            event_name = "speech_end" if self._endpointing == "manual" else "flush"
            await self._send_json({"event": event_name})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_network_error",
                    message=f"Failed to finalize Sarvam utterance: {type(exc).__name__}",
                    provider="sarvam",
                    recoverable=True,
                    retryable=True,
                )
            )
            await self.close()
            return

        if not self._final_emitted and not self._cancelled:
            self._final_timer_task = asyncio.create_task(
                self._final_timeout_watchdog(),
                name=f"sarvam-stt-timeout-{self._config.session_id}-{self._config.turn_id}",
            )
            if self._cancel_token is not None:
                self._cancel_token.attach_task(self._final_timer_task)

    async def _final_timeout_watchdog(self) -> None:
        try:
            await asyncio.sleep(self._final_timeout_seconds)
            if not self._final_emitted and not self._cancelled and not self._closed:
                logger.warning(
                    "Sarvam Realtime STT final transcript timed out",
                    extra={"event": "stt.final_timeout", "data": {"provider": "sarvam"}},
                )
                self._enqueue_event(
                    STTErrorEvent(
                        code="stt_timeout",
                        message="Sarvam Realtime STT timed out waiting for final transcript.",
                        provider="sarvam",
                        recoverable=True,
                        retryable=True,
                        status_code=504,
                    )
                )
                await self.close()
        except asyncio.CancelledError:
            return

    def _cancel_final_timer(self) -> None:
        if self._final_timer_task is not None and not self._final_timer_task.done():
            self._final_timer_task.cancel()
        self._final_timer_task = None

    def _handle_provider_message(self, raw_msg: Any) -> bool:
        """Normalize one raw Sarvam WS message. Returns False when stream should terminate."""
        if self._cancelled:
            return False
        if isinstance(raw_msg, (bytes, bytearray)):
            try:
                raw_text = raw_msg.decode("utf-8")
            except UnicodeDecodeError:
                self._enqueue_event(
                    STTErrorEvent(
                        code="stt_invalid_response",
                        message="Sarvam emitted non-UTF8 binary frame.",
                        provider="sarvam",
                        recoverable=True,
                        retryable=True,
                    )
                )
                return True
        else:
            raw_text = str(raw_msg)

        try:
            msg = json.loads(raw_text)
        except json.JSONDecodeError:
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_invalid_response",
                    message="Sarvam emitted malformed JSON event.",
                    provider="sarvam",
                    recoverable=True,
                    retryable=True,
                )
            )
            return True

        if not isinstance(msg, dict):
            self._enqueue_event(
                STTErrorEvent(
                    code="stt_invalid_response",
                    message="Sarvam event payload must be a JSON object.",
                    provider="sarvam",
                    recoverable=True,
                    retryable=True,
                )
            )
            return True

        ev = msg.get("event")
        if ev == "session.begin":
            req_id = msg.get("request_id")
            self._enqueue_event(
                STTSessionStartedEvent(
                    provider="sarvam",
                    model=self._model,
                    mode="streaming",
                    provider_request_id=str(req_id) if req_id is not None else None,
                )
            )
            return True

        if ev == "transcript.partial":
            if self._final_emitted:
                return True
            raw_t = msg.get("text")
            if not isinstance(raw_t, str):
                self._enqueue_event(
                    STTErrorEvent(
                        code="stt_malformed_transcript",
                        message="Sarvam transcript.partial text must be a string.",
                        provider="sarvam",
                        recoverable=True,
                        retryable=False,
                    )
                )
                return True
            cleaned = sanitize_log_text(raw_t.strip())
            if not cleaned:
                return True
            latency_ms = round((time.perf_counter() - self._started_at) * 1000.0, 2)
            lang = msg.get("language")
            u_idx = msg.get("utterance_idx")
            self._enqueue_event(
                STTPartialTranscriptEvent(
                    text=cleaned,
                    provider="sarvam",
                    latency_ms=latency_ms,
                    language=str(lang) if isinstance(lang, str) else None,
                    utterance_idx=u_idx if isinstance(u_idx, int) and not isinstance(u_idx, bool) else None,
                    is_sanitized=True,
                )
            )
            return True

        if ev == "transcript.final":
            u_idx_raw = msg.get("utterance_idx")
            u_idx = u_idx_raw if isinstance(u_idx_raw, int) and not isinstance(u_idx_raw, bool) else None
            if u_idx is not None:
                if u_idx in self._seen_final_indices:
                    return True
                self._seen_final_indices.add(u_idx)
            else:
                if self._seen_final_no_idx:
                    return True
                self._seen_final_no_idx = True

            raw_t = msg.get("text")
            if not isinstance(raw_t, str):
                self._cancel_final_timer()
                self._enqueue_event(
                    STTErrorEvent(
                        code="stt_malformed_transcript",
                        message="Sarvam transcript.final text must be a string.",
                        provider="sarvam",
                        recoverable=True,
                        retryable=False,
                    )
                )
                return False

            self._cancel_final_timer()
            self._final_emitted = True
            raw_stripped = raw_t.strip()
            cleaned = sanitize_log_text(raw_stripped)
            alnum_count = sum(1 for ch in cleaned if ch.isalnum())
            anchor = self._finished_at if self._finished_at is not None else self._started_at
            stt_ms = round((time.perf_counter() - anchor) * 1000.0, 2)
            lang = msg.get("language")
            lang_conf = msg.get("language_confidence")
            start_s = msg.get("start_s")
            end_s = msg.get("end_s")
            dur = (
                round(float(end_s) - float(start_s), 3)
                if isinstance(start_s, (int, float))
                and isinstance(end_s, (int, float))
                and end_s >= start_s
                else None
            )

            self._enqueue_event(
                STTFinalTranscriptEvent(
                    text=cleaned if alnum_count >= 2 else "",
                    provider="sarvam",
                    is_valid=(alnum_count >= 2),
                    stt_ms=stt_ms,
                    language=str(lang) if isinstance(lang, str) else None,
                    language_confidence=float(lang_conf) if isinstance(lang_conf, (int, float)) else None,
                    duration_seconds=dur,
                    failure_reason=None if alnum_count >= 2 else "empty_transcript",
                    utterance_idx=u_idx,
                    is_sanitized=True,
                    raw_text=raw_stripped if alnum_count >= 2 else "",
                )
            )
            return True

        if ev == "error":
            err_code = str(msg.get("code") or "stt_provider_error")
            err_msg = sanitize_log_text(str(msg.get("message") or "Sarvam streaming STT error."))
            is_fatal = bool(msg.get("is_fatal", False))
            status_code = msg.get("status_code")
            self._enqueue_event(
                STTErrorEvent(
                    code=err_code,
                    message=err_msg,
                    provider="sarvam",
                    recoverable=True,
                    retryable=(err_code not in _NON_RETRYABLE_ERROR_CODES),
                    status_code=status_code if isinstance(status_code, int) else None,
                )
            )
            if is_fatal:
                self._cancel_final_timer()
                return False
            return True

        if ev == "session.end":
            self._cancel_final_timer()
            dur_s = msg.get("audio_duration_s")
            self._enqueue_event(
                STTSessionEndedEvent(
                    provider="sarvam",
                    reason="provider_session_end",
                    audio_duration_s=float(dur_s) if isinstance(dur_s, (int, float)) else None,
                )
            )
            return False

        # Ignore vad.speech_start, vad.speech_end, pong, config.updated cleanly.
        return True

    async def _receive_loop(self) -> None:
        try:
            async for raw_msg in self._ws:
                if self._cancelled:
                    return
                keep_going = self._handle_provider_message(raw_msg)
                if not keep_going:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._cancelled and not self._closed:
                logger.warning(
                    "Sarvam Realtime STT receive loop interrupted",
                    extra={
                        "event": "stt.receive_failed",
                        "data": {"provider": "sarvam", "error_type": type(exc).__name__},
                    },
                )
                self._enqueue_event(
                    STTErrorEvent(
                        code="stt_network_error",
                        message=f"Sarvam Realtime STT disconnected: {type(exc).__name__}",
                        provider="sarvam",
                        recoverable=True,
                        retryable=True,
                    )
                )
        finally:
            self._cancel_final_timer()
            self._push_sentinel()

    async def events(self) -> AsyncIterator[STTStreamEvent]:
        """Yield normalized `STTStreamEvent` items until session ends or is cancelled."""
        while True:
            item = await self._event_queue.get()
            if item is _SENTINEL:
                return
            if self._cancelled:
                return
            yield item

    async def cancel(self, reason: str = "cancelled") -> None:
        """Immediately cancel stream, purge queued events, and close provider socket."""
        if self._cancelled:
            return
        self._cancelled = True
        self._cancel_final_timer()
        while not self._event_queue.empty():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._push_sentinel()
        logger.info(
            "Sarvam Realtime STT session cancelled",
            extra={
                "event": "stt.cancelled",
                "data": {"provider": "sarvam", "reason": reason},
            },
        )
        await self.close()

    async def close(self) -> None:
        """Idempotently close receiver task and underlying WebSocket under shielded scope."""
        if self._closed:
            return
        self._closed = True
        self._cancel_final_timer()

        current = asyncio.current_task()
        recv_task = self._recv_task
        self._recv_task = None
        if recv_task is not None and recv_task is not current and not recv_task.done():
            recv_task.cancel()
            recv_task.add_done_callback(_retrieve_task_exception)

        ws = self._ws
        ws_cm = self._ws_cm
        self._ws = None
        self._ws_cm = None

        async def _close_inner() -> None:
            if ws_cm is not None:
                try:
                    await ws_cm.__aexit__(None, None, None)
                except Exception:
                    pass
            elif ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass
            if recv_task is not None and recv_task is not current:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(recv_task, return_exceptions=True),
                        timeout=1.0,
                    )
                except asyncio.TimeoutError:
                    recv_task.add_done_callback(_retrieve_task_exception)

        try:
            await run_shielded_cleanup(_close_inner(), timeout=1.5, suppress_exceptions=True)
        finally:
            self._push_sentinel()


class SarvamSaarasStreamingProvider(StreamingSTTProvider):
    """Tier A genuine streaming STT provider using Sarvam AI Saaras Realtime (`saaras:v4`)."""

    provider_name: str = "sarvam"

    def __init__(
        self,
        *,
        api_key: Optional[str],
        ws_url: str = SARVAM_DEFAULT_WS_URL,
        model: str = "saaras:v4",
        language: str = "auto",
        mode: str = "codemix",
        stream_type: str = "fast",
        endpointing: str = "manual",
        connect_timeout_seconds: float = 5.0,
        final_timeout_seconds: float = 8.0,
        ws_connect_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._api_key = api_key
        self._ws_url = ws_url
        self._model = model
        self._language = language
        self._mode = mode
        self._stream_type = stream_type
        self._endpointing = endpointing
        self._connect_timeout_seconds = connect_timeout_seconds
        self._final_timeout_seconds = final_timeout_seconds
        self._ws_connect_factory = ws_connect_factory
        self._capabilities = STTCapabilities(
            provider_name="sarvam",
            model_name=model,
            tier="streaming",
            supports_streaming_input=True,
            supports_partial_transcripts=(stream_type != "simulated"),
            supports_final_transcript=True,
            supports_cancellation=True,
            supports_language_detection=True,
            supported_audio_formats=(
                AudioFormatSpec(encoding="pcm_s16le", sample_rate=16000, channels=1),
                AudioFormatSpec(encoding="pcm_s16le", sample_rate=8000, channels=1),
            ),
            supported_languages=_SARVAM_SUPPORTED_LANGUAGES,
            requires_endpoint_signal=(endpointing == "manual"),
            max_utterance_bytes=None,
        )

    @property
    def capabilities(self) -> STTCapabilities:
        return self._capabilities

    def is_configured(self) -> bool:
        return is_valid_api_key(self._api_key)

    def create_session(
        self,
        config: STTSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> StreamingSTTSession:
        return SarvamSaarasStreamingSession(
            api_key=self._api_key,
            ws_url=self._ws_url,
            model=self._model,
            default_language=self._language,
            default_mode=self._mode,
            stream_type=self._stream_type,
            endpointing=self._endpointing,
            connect_timeout_seconds=self._connect_timeout_seconds,
            final_timeout_seconds=self._final_timeout_seconds,
            capabilities=self._capabilities,
            config=config,
            cancel_token=cancel_token,
            ws_connect_factory=self._ws_connect_factory,
        )
