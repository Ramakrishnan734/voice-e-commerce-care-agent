"""ElevenLabs single-context WebSocket streaming TTS adapter (`/stream-input`)."""

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator, Callable
import json
import logging
import math
import time
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.core.live_provider_gate import is_valid_api_key
from app.core.logging import sanitize_log_text
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.protocol import (
    CODEC_MP3,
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
    TTSErrorCode,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSSessionStartedEvent,
    TTSStreamEvent,
    TTSVoiceValidationError,
    validate_voice_id,
)

logger = logging.getLogger(__name__)

_SENTINEL = object()
_EVENT_QUEUE_MAXSIZE = 64
_WS_MAX_MESSAGE_BYTES = 262_144  # 256 KiB (M24-M2)
_DEFAULT_CHUNK_LENGTH_SCHEDULE = [50, 90, 140, 200]
_ELEVENLABS_SUPPORTED_CODECS: tuple[int, ...] = (
    CODEC_PCM_S16LE_24K,
    CODEC_PCM_S16LE_16K,
    CODEC_MP3,
)
_ELEVENLABS_SUPPORTED_RATES: tuple[int, ...] = (24000, 16000, 44100)
_CODEC_TO_OUTPUT_FORMAT: dict[int, str] = {
    CODEC_PCM_S16LE_24K: "pcm_24000",
    CODEC_PCM_S16LE_16K: "pcm_16000",
    CODEC_MP3: "mp3_44100_128",
}


async def _await_task_bounded_cancelable(
    task: asyncio.Task[Any],
    *,
    timeout_seconds: float,
    consume_exception: bool = True,
) -> bool:
    """Wait up to `timeout_seconds` for `task`, honoring external CancelledError.

    Uses `asyncio.wait` instead of `asyncio.wait_for(asyncio.shield(...))` so
    cancelling `task` itself returns normally while cancelling the caller
    propagates `CancelledError` immediately without cancelling `task`.
    """
    if task.done():
        if consume_exception and not task.cancelled():
            _ = task.exception()
        return True
    if timeout_seconds <= 0.0:
        return False
    done, _ = await asyncio.wait({task}, timeout=timeout_seconds)
    if task in done:
        if consume_exception and not task.cancelled():
            _ = task.exception()
        return True
    return False


async def _run_ws_close_bounded(ws_cm: Any, ws: Any, *, timeout_seconds: float) -> None:
    """Close an ElevenLabs WS or context manager under an explicit <= 1.0 s bound."""
    if ws_cm is not None:
        coro = ws_cm.__aexit__(None, None, None)
    elif ws is not None and hasattr(ws, "close"):
        coro = ws.close()
    else:
        return
    bound = max(0.05, min(timeout_seconds, 1.0))
    try:
        await asyncio.wait_for(coro, timeout=bound)
    except asyncio.CancelledError:
        raise
    except asyncio.TimeoutError:
        logger.warning(
            "ElevenLabs WS close timed out",
            extra={"event": "tts.ws_close_timeout", "data": {"provider": "elevenlabs"}},
        )
    except Exception as exc:
        logger.warning(
            "ElevenLabs WS close failed",
            extra={
                "event": "tts.ws_close_error",
                "data": {"provider": "elevenlabs", "error_type": type(exc).__name__},
            },
        )


def _derive_wss_base_url(base_url: str) -> str:
    """Convert an `https://` or `wss://` ElevenLabs base URL to strict `wss://`."""
    raw = (base_url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        return "wss://" + raw[len("https://") :]
    if scheme == "wss":
        return raw
    raise ValueError("ElevenLabs streaming TTS requires an https:// or wss:// base URL.")


def _parse_alignment_payload(raw_align: Any, *, normalized: bool) -> Optional[TTSAlignmentEvent]:
    """Validate and normalize ElevenLabs character alignment metadata."""
    if not isinstance(raw_align, dict):
        return None
    chars = raw_align.get("chars")
    starts = raw_align.get("charStartTimesMs")
    if starts is None:
        starts = raw_align.get("char_start_times_ms")
    durations = raw_align.get("charDurationsMs")
    if durations is None:
        durations = raw_align.get("char_durations_ms")
    if not (
        isinstance(chars, list)
        and isinstance(starts, list)
        and isinstance(durations, list)
        and len(chars) == len(starts) == len(durations)
        and len(chars) > 0
    ):
        return None
    if not all(isinstance(c, str) for c in chars):
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in starts):
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in durations):
        return None
    return TTSAlignmentEvent(
        chars=tuple(chars),
        start_times_ms=tuple(starts),
        durations_ms=tuple(durations),
        offset_chars=0,
        normalized=normalized,
    )


def _map_invalid_status(status_code: int) -> tuple[TTSErrorCode, str, bool]:
    if status_code in (401, 403):
        return (
            "tts_auth_error",
            f"ElevenLabs authentication failed (HTTP {status_code}).",
            False,
        )
    if status_code == 429:
        return (
            "tts_rate_limited",
            "ElevenLabs rate limit exceeded (HTTP 429).",
            True,
        )
    if status_code >= 500:
        return (
            "tts_upstream_error",
            f"ElevenLabs server error (HTTP {status_code}).",
            True,
        )
    return (
        "tts_upstream_error",
        f"ElevenLabs rejected WebSocket upgrade (HTTP {status_code}).",
        False,
    )


class ElevenLabsStreamingTTSSession(StreamingTTSSession):
    """Turn-scoped bidirectional WebSocket session against ElevenLabs `/stream-input`."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        base_url: str,
        model_id: str,
        connect_timeout_seconds: float,
        first_audio_timeout_seconds: float,
        stream_timeout_seconds: float,
        capabilities: TTSCapabilities,
        config: TTSSessionConfig,
        cleanup_tasks: set[asyncio.Task[Any]],
        cancel_token: Optional[TurnCancellationToken] = None,
        ws_connect_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._api_key = api_key.strip() if isinstance(api_key, str) else None
        self._base_url = base_url
        self._model_id = model_id
        self._connect_timeout_seconds = connect_timeout_seconds
        self._first_audio_timeout_seconds = first_audio_timeout_seconds
        self._stream_timeout_seconds = stream_timeout_seconds
        self._capabilities = capabilities
        self._config = config
        self._cleanup_tasks = cleanup_tasks
        self._cancel_token = cancel_token
        self._ws_connect_factory = ws_connect_factory or websockets.connect

        self._ws_cm: Any = None
        self._ws: Any = None
        self._recv_task: Optional[asyncio.Task[None]] = None
        self._event_queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
        self._sentinel_pushed = False
        self._cancelled = False
        self._closed = False
        self._sent_any_text = False
        self._finished_input = False
        self._started_at: float = 0.0
        self._first_text_sent_at: Optional[float] = None
        self._first_text_sent_event = asyncio.Event()
        self._chunk_index: int = 0
        self._total_bytes: int = 0

        if self._cancel_token is not None:
            self._cancel_token.register_cleanup(self.cancel)

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._capabilities

    @property
    def is_closed(self) -> bool:
        return self._closed or self._cancelled

    def build_ws_url(self) -> str:
        """Build ElevenLabs WSS `/stream-input` URL (never contains API key)."""
        voice_id = validate_voice_id(self._config.voice_id)
        output_format = _CODEC_TO_OUTPUT_FORMAT.get(self._config.codec)
        if output_format is None:
            raise ValueError(f"Unsupported ElevenLabs streaming codec: {self._config.codec}")
        wss_base = _derive_wss_base_url(self._base_url)
        inactivity_timeout = max(20, min(180, math.ceil(self._stream_timeout_seconds) + 5))
        params: dict[str, str] = {
            "model_id": self._model_id,
            "output_format": output_format,
            "inactivity_timeout": str(inactivity_timeout),
        }
        if self._config.emit_alignment:
            params["sync_alignment"] = "true"
        return f"{wss_base}/text-to-speech/{voice_id}/stream-input?{urlencode(params)}"

    def _track_cleanup_task(self, task: asyncio.Task[Any]) -> None:
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)

        def _log_exc(done: asyncio.Task[Any]) -> None:
            if done.cancelled():
                return
            exc = done.exception()
            if exc is not None:
                logger.warning(
                    "Background ElevenLabs WS cleanup failed",
                    extra={
                        "event": "tts.cleanup_error",
                        "data": {"provider": "elevenlabs", "error_type": type(exc).__name__},
                    },
                )

        task.add_done_callback(_log_exc)

    def _push_sentinel(self) -> None:
        if self._sentinel_pushed:
            return
        self._sentinel_pushed = True
        if self._event_queue.full():
            # Make room only for terminal sentinel so consumer cannot hang.
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._event_queue.put_nowait(_SENTINEL)
        except asyncio.QueueFull:
            pass

    def _enqueue_error_and_end(
        self,
        code: TTSErrorCode,
        message: str,
        *,
        retryable: bool,
        status_code: Optional[int] = None,
    ) -> None:
        if self._cancelled:
            self._push_sentinel()
            return
        err = TTSErrorEvent(
            code=code,
            message=sanitize_log_text(message),
            retryable=retryable,
            status_code=status_code,
        )
        if self._event_queue.full():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._event_queue.put_nowait(err)
        except asyncio.QueueFull:
            pass
        self._push_sentinel()

    async def start(self) -> None:
        """Open ElevenLabs WS, send BOS frame, and spawn receiver loop."""
        if self._cancelled or self._closed:
            return
        if not is_valid_api_key(self._api_key):
            self._enqueue_error_and_end(
                "tts_not_configured",
                "ELEVENLABS_API_KEY is not configured.",
                retryable=False,
            )
            return
        if self._config.codec not in _CODEC_TO_OUTPUT_FORMAT:
            self._enqueue_error_and_end(
                "tts_invalid_codec",
                f"ElevenLabs streaming TTS does not support codec {self._config.codec}.",
                retryable=False,
            )
            return
        try:
            url = self.build_ws_url()
        except (TTSVoiceValidationError, ValueError) as exc:
            self._enqueue_error_and_end(
                "tts_protocol_error",
                str(exc),
                retryable=False,
            )
            return

        headers = {"xi-api-key": str(self._api_key)}
        self._started_at = time.perf_counter()
        cleanup_timeout = min(max(self._connect_timeout_seconds, 0.2), 1.0)

        connect_obj = self._ws_connect_factory(
            url,
            additional_headers=headers,
            open_timeout=self._connect_timeout_seconds,
            max_size=_WS_MAX_MESSAGE_BYTES,
        )
        is_cm = hasattr(connect_obj, "__aenter__")
        ws_cm = connect_obj if is_cm else None
        if is_cm:
            enter_task: asyncio.Task[Any] = asyncio.create_task(connect_obj.__aenter__())
        else:
            enter_task = asyncio.create_task(connect_obj)

        def _close_late_connect(done: asyncio.Task[Any]) -> None:
            if done.cancelled() or done.exception() is not None:
                return
            ws_obj = done.result()
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            t = loop.create_task(
                _run_ws_close_bounded(ws_cm, ws_obj, timeout_seconds=cleanup_timeout),
                name=f"el-tts-late-close-{self._config.response_id}",
            )
            self._track_cleanup_task(t)

        try:
            ws = await asyncio.wait_for(
                asyncio.shield(enter_task),
                timeout=self._connect_timeout_seconds,
            )
        except asyncio.CancelledError:
            if not enter_task.done():
                enter_task.cancel()
                try:
                    await _await_task_bounded_cancelable(
                        enter_task,
                        timeout_seconds=cleanup_timeout,
                        consume_exception=False,
                    )
                except asyncio.CancelledError:
                    self._cancelled = True
                    self._closed = True
                    self._push_sentinel()
                    if not enter_task.done():
                        self._track_cleanup_task(enter_task)
                        enter_task.add_done_callback(_close_late_connect)
                    elif not enter_task.cancelled() and enter_task.exception() is None:
                        self._ws = enter_task.result()
                        self._ws_cm = ws_cm
                        self._detach_and_spawn_close_task(close_timeout=cleanup_timeout)
                    raise
            if not enter_task.done():
                self._track_cleanup_task(enter_task)
                enter_task.add_done_callback(_close_late_connect)
            elif not enter_task.cancelled() and enter_task.exception() is None:
                self._ws = enter_task.result()
                self._ws_cm = ws_cm
            await self._finalize_cancelled_start(cleanup_timeout)
            raise
        except (TimeoutError, asyncio.TimeoutError):
            if not enter_task.done():
                enter_task.cancel()
                try:
                    await _await_task_bounded_cancelable(
                        enter_task,
                        timeout_seconds=cleanup_timeout,
                        consume_exception=False,
                    )
                except asyncio.CancelledError:
                    self._cancelled = True
                    self._closed = True
                    self._push_sentinel()
                    if not enter_task.done():
                        self._track_cleanup_task(enter_task)
                        enter_task.add_done_callback(_close_late_connect)
                    elif not enter_task.cancelled() and enter_task.exception() is None:
                        self._ws = enter_task.result()
                        self._ws_cm = ws_cm
                        self._detach_and_spawn_close_task(close_timeout=cleanup_timeout)
                    raise
            if not enter_task.done():
                self._track_cleanup_task(enter_task)
                enter_task.add_done_callback(_close_late_connect)
            elif not enter_task.cancelled() and enter_task.exception() is None:
                self._ws = enter_task.result()
                self._ws_cm = ws_cm
                await self._close_ws_bounded(cleanup_timeout)
            logger.warning(
                "ElevenLabs streaming TTS connect timed out",
                extra={"event": "tts.connect_timeout", "data": {"provider": "elevenlabs"}},
            )
            self._enqueue_error_and_end(
                "tts_connect_timeout",
                "Timed out connecting to ElevenLabs streaming TTS.",
                retryable=True,
            )
            return
        except InvalidStatus as exc:
            status_code = exc.response.status_code
            err_code, err_msg, retryable = _map_invalid_status(status_code)
            logger.warning(
                "ElevenLabs streaming TTS handshake rejected",
                extra={
                    "event": "tts.handshake_rejected",
                    "data": {"provider": "elevenlabs", "status_code": status_code},
                },
            )
            self._enqueue_error_and_end(
                err_code, err_msg, retryable=retryable, status_code=status_code
            )
            return
        except Exception as exc:
            logger.warning(
                "ElevenLabs streaming TTS connection error",
                extra={
                    "event": "tts.connect_error",
                    "data": {"provider": "elevenlabs", "error_type": type(exc).__name__},
                },
            )
            self._enqueue_error_and_end(
                "tts_upstream_error",
                f"ElevenLabs connection failed ({type(exc).__name__}).",
                retryable=True,
            )
            return

        self._ws = ws
        self._ws_cm = ws_cm
        if self._cancelled or self._closed:
            await self._close_ws_bounded(cleanup_timeout)
            self._push_sentinel()
            return

        # Send BOS initialization frame (never include xi_api_key in JSON body).
        bos = {
            "text": " ",
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
            },
            "generation_config": {
                "chunk_length_schedule": list(_DEFAULT_CHUNK_LENGTH_SCHEDULE),
            },
        }
        try:
            await asyncio.wait_for(
                self._ws.send(json.dumps(bos)),
                timeout=self._connect_timeout_seconds,
            )
        except asyncio.CancelledError:
            await self._finalize_cancelled_start(cleanup_timeout)
            raise
        except Exception as exc:
            logger.warning(
                "ElevenLabs BOS frame send failed",
                extra={
                    "event": "tts.bos_send_error",
                    "data": {"provider": "elevenlabs", "error_type": type(exc).__name__},
                },
            )
            await self._close_ws_bounded(cleanup_timeout)
            self._enqueue_error_and_end(
                "tts_upstream_error",
                f"ElevenLabs initialization failed ({type(exc).__name__}).",
                retryable=True,
            )
            return

        if self._cancelled or self._closed:
            await self._close_ws_bounded(cleanup_timeout)
            self._push_sentinel()
            return

        await self._event_queue.put(
            TTSSessionStartedEvent(
                provider=self._capabilities.provider_name,
                model=self._model_id,
                codec=self._config.codec,
                sample_rate=self._config.sample_rate,
                voice_id=self._config.voice_id,
            )
        )
        self._recv_task = asyncio.create_task(
            self._recv_loop(),
            name=f"el-tts-recv-{self._config.response_id}",
        )

    async def send_text(self, text: str, *, flush: bool = False) -> None:
        if self._cancelled or self._closed or self._ws is None or self._finished_input:
            return
        if not text or not text.strip():
            return
        is_first = not self._sent_any_text
        self._sent_any_text = True
        payload = {
            "text": text if text.endswith(" ") else text + " ",
            "try_trigger_generation": True,
            "flush": bool(is_first or flush),
        }
        try:
            await self._ws.send(json.dumps(payload))
            if self._first_text_sent_at is None:
                self._first_text_sent_at = time.perf_counter()
                self._first_text_sent_event.set()
        except ConnectionClosed:
            pass
        except Exception as exc:
            logger.warning(
                "ElevenLabs send_text failed",
                extra={
                    "event": "tts.send_error",
                    "data": {"provider": "elevenlabs", "error_type": type(exc).__name__},
                },
            )
            self._enqueue_error_and_end(
                "tts_upstream_error",
                f"ElevenLabs text send failed ({type(exc).__name__}).",
                retryable=True,
            )
            if self._recv_task is not None and not self._recv_task.done():
                self._recv_task.cancel()

    async def finish_input(self) -> None:
        if self._finished_input or self._cancelled or self._closed or self._ws is None:
            return
        self._finished_input = True
        try:
            await self._ws.send(json.dumps({"text": ""}))
        except ConnectionClosed:
            pass
        except Exception:
            pass

    async def _recv_loop(self) -> None:
        overall_deadline = self._started_at + self._stream_timeout_seconds
        saw_is_final = False
        pending_recv_task: Optional[asyncio.Task[Any]] = None
        first_text_wait_task: Optional[asyncio.Task[Any]] = None
        try:
            while not self._cancelled and not self._closed and self._ws is not None:
                now = time.perf_counter()
                overall_remaining = overall_deadline - now
                if overall_remaining <= 0:
                    self._enqueue_error_and_end(
                        "tts_stream_timeout",
                        "ElevenLabs streaming TTS overall timeout exceeded.",
                        retryable=True,
                    )
                    return

                if pending_recv_task is None:
                    pending_recv_task = asyncio.create_task(self._ws.recv())

                if self._chunk_index == 0 and self._first_text_sent_at is None:
                    if self._first_text_sent_event.is_set():
                        continue
                    if first_text_wait_task is None:
                        first_text_wait_task = asyncio.create_task(
                            self._first_text_sent_event.wait()
                        )
                    done, _ = await asyncio.wait(
                        {pending_recv_task, first_text_wait_task},
                        timeout=overall_remaining,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        self._enqueue_error_and_end(
                            "tts_stream_timeout",
                            "ElevenLabs streaming TTS overall timeout exceeded.",
                            retryable=True,
                        )
                        return
                    if first_text_wait_task in done:
                        first_text_wait_task = None
                    if pending_recv_task not in done:
                        continue
                else:
                    if first_text_wait_task is not None:
                        if not first_text_wait_task.done():
                            first_text_wait_task.cancel()
                        await asyncio.wait({first_text_wait_task}, timeout=0.05)
                        first_text_wait_task = None
                    wait_budget = overall_remaining
                    using_first_audio_deadline = False
                    if self._chunk_index == 0 and self._first_text_sent_at is not None:
                        ft_remaining = (
                            self._first_text_sent_at + self._first_audio_timeout_seconds
                        ) - now
                        if ft_remaining <= 0:
                            self._enqueue_error_and_end(
                                "tts_first_audio_timeout",
                                "Timed out waiting for first ElevenLabs audio chunk.",
                                retryable=True,
                            )
                            return
                        if ft_remaining <= overall_remaining:
                            wait_budget = ft_remaining
                            using_first_audio_deadline = True
                    done, _ = await asyncio.wait(
                        {pending_recv_task},
                        timeout=wait_budget,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        if using_first_audio_deadline:
                            self._enqueue_error_and_end(
                                "tts_first_audio_timeout",
                                "Timed out waiting for first ElevenLabs audio chunk.",
                                retryable=True,
                            )
                        else:
                            self._enqueue_error_and_end(
                                "tts_stream_timeout",
                                "ElevenLabs streaming TTS overall timeout exceeded.",
                                retryable=True,
                            )
                        return

                if first_text_wait_task is not None:
                    if not first_text_wait_task.done():
                        first_text_wait_task.cancel()
                    await asyncio.wait({first_text_wait_task}, timeout=0.05)
                    first_text_wait_task = None

                recv_done = pending_recv_task
                pending_recv_task = None
                try:
                    raw_msg = recv_done.result()
                except ConnectionClosed:
                    break

                if isinstance(raw_msg, bytes):
                    self._enqueue_error_and_end(
                        "tts_protocol_error",
                        "Unexpected binary frame from ElevenLabs JSON WebSocket.",
                        retryable=False,
                    )
                    return
                try:
                    msg = json.loads(raw_msg)
                except json.JSONDecodeError:
                    self._enqueue_error_and_end(
                        "tts_protocol_error",
                        "Malformed JSON frame from ElevenLabs streaming TTS.",
                        retryable=False,
                    )
                    return
                if not isinstance(msg, dict):
                    self._enqueue_error_and_end(
                        "tts_protocol_error",
                        "ElevenLabs JSON frame must be an object.",
                        retryable=False,
                    )
                    return

                if msg.get("error"):
                    err_code_str = str(msg.get("code") or "upstream_error")
                    logger.warning(
                        "ElevenLabs in-band error received",
                        extra={
                            "event": "tts.upstream_error",
                            "data": {"provider": "elevenlabs", "code": err_code_str},
                        },
                    )
                    self._enqueue_error_and_end(
                        "tts_upstream_error",
                        f"ElevenLabs returned error ({err_code_str}).",
                        retryable=False,
                    )
                    return

                audio_b64 = msg.get("audio")
                if isinstance(audio_b64, str) and audio_b64:
                    try:
                        audio_bytes = base64.b64decode(audio_b64, validate=True)
                    except (binascii.Error, ValueError):
                        self._enqueue_error_and_end(
                            "tts_protocol_error",
                            "Invalid base64 audio payload from ElevenLabs.",
                            retryable=False,
                        )
                        return
                    if audio_bytes:
                        idx = self._chunk_index
                        self._chunk_index += 1
                        self._total_bytes += len(audio_bytes)
                        # Never drop PCM16 audio chunks: await put applies TCP backpressure (M24-M2).
                        await self._event_queue.put(
                            TTSAudioChunkEvent(
                                audio_bytes=audio_bytes,
                                codec=self._config.codec,
                                sample_rate=self._config.sample_rate,
                                chunk_index=idx,
                            )
                        )

                if self._config.emit_alignment:
                    for key, is_norm in (
                        ("alignment", False),
                        ("normalizedAlignment", True),
                    ):
                        align_ev = _parse_alignment_payload(msg.get(key), normalized=is_norm)
                        if align_ev is not None:
                            try:
                                self._event_queue.put_nowait(align_ev)
                            except asyncio.QueueFull:
                                pass
                            break

                if msg.get("isFinal") is True or msg.get("is_final") is True:
                    saw_is_final = True
                    await self._event_queue.put(
                        TTSSessionEndEvent(
                            total_bytes=self._total_bytes,
                            provider_chunks=self._chunk_index,
                            finish_reason="completed",
                        )
                    )
                    return

            if not saw_is_final and not self._cancelled and not self._closed:
                self._enqueue_error_and_end(
                    "tts_upstream_error",
                    "ElevenLabs WebSocket closed unexpectedly before final marker.",
                    retryable=True,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "ElevenLabs receiver loop failed",
                extra={
                    "event": "tts.recv_error",
                    "data": {"provider": "elevenlabs", "error_type": type(exc).__name__},
                },
            )
            self._enqueue_error_and_end(
                "tts_upstream_error",
                f"ElevenLabs stream interrupted ({type(exc).__name__}).",
                retryable=True,
            )
        finally:
            for orphan in (pending_recv_task, first_text_wait_task):
                if orphan is None:
                    continue
                if not orphan.done():
                    orphan.cancel()
                    try:
                        await asyncio.wait({orphan}, timeout=0.05)
                    except asyncio.CancelledError:
                        pass
                if orphan.done():
                    if not orphan.cancelled():
                        _ = orphan.exception()
                else:
                    self._track_cleanup_task(orphan)
            self._push_sentinel()

    async def events(self) -> AsyncIterator[TTSStreamEvent]:
        while True:
            item = await self._event_queue.get()
            if item is _SENTINEL:
                return
            yield item

    def _detach_and_spawn_close_task(
        self,
        *,
        close_timeout: float,
    ) -> Optional[asyncio.Task[Any]]:
        ws = self._ws
        ws_cm = self._ws_cm
        self._ws = None
        self._ws_cm = None
        if ws_cm is None and (ws is None or not hasattr(ws, "close")):
            return None
        task = asyncio.create_task(
            _run_ws_close_bounded(ws_cm, ws, timeout_seconds=close_timeout),
            name=f"el-tts-close-{self._config.response_id}",
        )
        # Never cancel a freshly created close task before its first event-loop step (G3-H1).
        self._track_cleanup_task(task)
        return task

    async def _close_ws_bounded(self, cleanup_timeout: float) -> None:
        max_close_bound = min(max(self._connect_timeout_seconds, 0.2), 1.0)
        close_task = self._detach_and_spawn_close_task(close_timeout=max_close_bound)
        if close_task is None or cleanup_timeout <= 0.0:
            return
        await _await_task_bounded_cancelable(
            close_task, timeout_seconds=cleanup_timeout
        )

    async def _finalize_cancelled_start(self, cleanup_timeout: float) -> None:
        """Close any WS opened during cancelled start() even if self._cancelled is already True (G3-M1)."""
        self._cancelled = True
        self._closed = True
        self._push_sentinel()
        await self._close_ws_bounded(cleanup_timeout)

    async def cancel(self, reason: str = "cancelled") -> None:
        if self._cancelled:
            return
        self._cancelled = True
        self._closed = True
        self._push_sentinel()
        max_close_bound = min(max(self._connect_timeout_seconds, 0.2), 1.0)
        deadline = time.perf_counter() + max_close_bound
        recv_task = self._recv_task
        self._recv_task = None
        if recv_task is not None and not recv_task.done():
            recv_task.cancel()
            remaining = max(0.0, deadline - time.perf_counter())
            try:
                completed = await _await_task_bounded_cancelable(
                    recv_task, timeout_seconds=remaining
                )
            except asyncio.CancelledError:
                if not recv_task.done():
                    self._track_cleanup_task(recv_task)
                self._detach_and_spawn_close_task(close_timeout=max_close_bound)
                raise
            if not completed:
                self._track_cleanup_task(recv_task)
        await self._close_ws_bounded(max(0.0, deadline - time.perf_counter()))
        _ = reason

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._push_sentinel()
        max_close_bound = min(max(self._connect_timeout_seconds, 0.2), 1.0)
        deadline = time.perf_counter() + max_close_bound
        recv_task = self._recv_task
        self._recv_task = None
        if recv_task is not None and not recv_task.done():
            recv_task.cancel()
            remaining = max(0.0, deadline - time.perf_counter())
            try:
                completed = await _await_task_bounded_cancelable(
                    recv_task, timeout_seconds=remaining
                )
            except asyncio.CancelledError:
                if not recv_task.done():
                    self._track_cleanup_task(recv_task)
                self._detach_and_spawn_close_task(close_timeout=max_close_bound)
                raise
            if not completed:
                self._track_cleanup_task(recv_task)
        await self._close_ws_bounded(max(0.0, deadline - time.perf_counter()))


class ElevenLabsStreamingTTSProvider(StreamingTTSProvider):
    """Streaming TTS provider factory for ElevenLabs single-context WebSocket."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        base_url: str = "https://api.elevenlabs.io/v1",
        model_id: str = "eleven_flash_v2_5",
        connect_timeout_seconds: float = 2.0,
        first_audio_timeout_seconds: float = 3.0,
        stream_timeout_seconds: float = 15.0,
        ws_connect_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._api_key = api_key.strip() if isinstance(api_key, str) else None
        self._base_url = base_url
        self._model_id = model_id
        self._connect_timeout_seconds = connect_timeout_seconds
        self._first_audio_timeout_seconds = first_audio_timeout_seconds
        self._stream_timeout_seconds = stream_timeout_seconds
        self._ws_connect_factory = ws_connect_factory
        self._cleanup_tasks: set[asyncio.Task[Any]] = set()
        self._capabilities = TTSCapabilities(
            provider_name="elevenlabs",
            model_name=model_id,
            supports_streaming_input=True,
            supports_streaming_output=True,
            supports_alignment=True,
            supports_server_cancel=False,
            supported_codecs=_ELEVENLABS_SUPPORTED_CODECS,
            supported_sample_rates=_ELEVENLABS_SUPPORTED_RATES,
            max_chars_per_message=500,
        )

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._capabilities

    @property
    def is_configured(self) -> bool:
        return is_valid_api_key(self._api_key)

    def create_session(
        self,
        config: TTSSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> ElevenLabsStreamingTTSSession:
        return ElevenLabsStreamingTTSSession(
            api_key=self._api_key,
            base_url=self._base_url,
            model_id=self._model_id,
            connect_timeout_seconds=self._connect_timeout_seconds,
            first_audio_timeout_seconds=self._first_audio_timeout_seconds,
            stream_timeout_seconds=self._stream_timeout_seconds,
            capabilities=self._capabilities,
            config=config,
            cleanup_tasks=self._cleanup_tasks,
            cancel_token=cancel_token,
            ws_connect_factory=self._ws_connect_factory,
        )

    async def close(self) -> None:
        """Boundedly drain all detached WS connect/close cleanup tasks (M24-M7, G4-R2-M1)."""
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
                return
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
                return
            # Yield once so done callbacks (e.g., _close_late_connect) enqueue before re-checking.
            await asyncio.sleep(0)
