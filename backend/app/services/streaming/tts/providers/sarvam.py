"""Sarvam AI Bulbul v4 Flash WebSocket streaming TTS adapter (no alignment, close-on-barge-in)."""

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator, Callable
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import quote_plus

import websockets
from websockets.asyncio.client import connect as _ws_connect_cls
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.core.live_provider_gate import is_valid_api_key
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
)
from app.services.streaming.providers.errors import (
    parse_retry_after_seconds,
    sanitize_provider_error_message,
    validate_sarvam_tts_ws_url,
)
from app.services.streaming.tts.base import (
    StreamingTTSProvider,
    StreamingTTSSession,
    TTSSessionConfig,
)
from app.services.streaming.tts.events import (
    TTSAudioChunkEvent,
    TTSCapabilities,
    TTSCapabilityError,
    TTSErrorCode,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSSessionStartedEvent,
    TTSStreamEvent,
    validate_voice_id,
)


class _NoRedirectWebSocketsConnect(_ws_connect_cls):
    """WebSocket connector that refuses HTTP redirects so Api-Subscription-Key never forwards cross-origin."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


logger = logging.getLogger(__name__)

_SENTINEL = object()
_EVENT_QUEUE_MAXSIZE = 64
_WS_MAX_MESSAGE_BYTES = 262_144  # Matches elevenlabs.py:47 (~192 KiB / ~196.6 KB decoded)
_MAX_CHARS_PER_MESSAGE = 2500
_SARVAM_TTS_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")

SARVAM_TTS_SUPPORTED_LANGUAGES: frozenset[str] = frozenset(
    {
        "hi-IN",
        "bn-IN",
        "ta-IN",
        "te-IN",
        "gu-IN",
        "kn-IN",
        "ml-IN",
        "mr-IN",
        "pa-IN",
        "od-IN",
        "en-IN",
    }
)
_LANG_CASE_MAP: dict[str, str] = {code.lower(): code for code in SARVAM_TTS_SUPPORTED_LANGUAGES}
_SHORT_LANG_MAP: dict[str, str] = {
    "en": "en-IN",
    "ta": "ta-IN",
    "hi": "hi-IN",
    "bn": "bn-IN",
    "te": "te-IN",
    "gu": "gu-IN",
    "kn": "kn-IN",
    "ml": "ml-IN",
    "mr": "mr-IN",
    "pa": "pa-IN",
    "or": "od-IN",
    "od": "od-IN",
    "or-in": "od-IN",
}

_SARVAM_SUPPORTED_CODECS: tuple[int, ...] = (
    CODEC_PCM_S16LE_24K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_8K,
    CODEC_MP3,
)
_SARVAM_SUPPORTED_RATES: tuple[int, ...] = (24000, 16000, 8000, 22050)
_CODEC_TO_SARVAM_FORMAT: dict[int, tuple[str, int]] = {
    CODEC_PCM_S16LE_24K: ("linear16", 24000),
    CODEC_PCM_S16LE_16K: ("linear16", 16000),
    CODEC_PCM_S16LE_8K: ("linear16", 8000),
    CODEC_MP3: ("mp3", 22050),
}


def normalize_sarvam_tts_language(
    language: Optional[str],
    *,
    default_language: str = "en-IN",
) -> str:
    """Normalize STT/session language tags to Sarvam TTS's 11-code BCP-47 Indic allowlist."""
    default_norm = default_language.strip()
    if default_norm not in SARVAM_TTS_SUPPORTED_LANGUAGES:
        raise TTSCapabilityError(
            "unsupported_tts_language",
            f"Unsupported Sarvam TTS default language '{default_language}'.",
        )
    if language is None:
        return default_norm
    if not isinstance(language, str):
        raise TTSCapabilityError(
            "unsupported_tts_language",
            "TTS language must be a string.",
        )
    raw = language.strip()
    if not raw or raw.lower() == "auto":
        return default_norm
    lowered = raw.lower()
    if lowered in _LANG_CASE_MAP:
        return _LANG_CASE_MAP[lowered]
    if lowered in _SHORT_LANG_MAP:
        return _SHORT_LANG_MAP[lowered]
    raise TTSCapabilityError(
        "unsupported_tts_language",
        f"Unsupported Sarvam TTS language '{sanitize_provider_error_message(raw)}'.",
    )


def chunk_sarvam_text(text: str, max_chars: int = _MAX_CHARS_PER_MESSAGE) -> list[str]:
    """Split text into non-empty chunks <= max_chars at whitespace boundaries when possible."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > max_chars:
        split_at = remaining.rfind(" ", 0, max_chars + 1)
        if split_at <= 0:
            split_at = max_chars
        piece = remaining[:split_at].strip()
        if piece:
            chunks.append(piece)
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _map_sarvam_status_code(status_code: Optional[int]) -> TTSErrorCode:
    if status_code is not None and 300 <= status_code <= 399:
        return "tts_protocol_error"
    if status_code in (401, 403):
        return "tts_auth_error"
    if status_code == 402:
        return "tts_quota_exhausted"
    if status_code == 408:
        return "tts_stream_timeout"
    if status_code == 429:
        return "tts_rate_limited"
    if status_code in (400, 422):
        return "tts_protocol_error"
    if status_code is not None and 500 <= status_code <= 599:
        return "tts_upstream_error"
    if status_code is not None and 400 <= status_code <= 499:
        return "tts_protocol_error"
    return "tts_upstream_error"


async def _run_ws_close_bounded(ws_cm: Any, ws: Any, *, timeout_seconds: float) -> None:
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
    except Exception as exc:
        logger.debug(
            "Sarvam TTS WS close warning",
            extra={"event": "tts.ws_close_error", "data": {"provider": "sarvam", "error_type": type(exc).__name__}},
        )


class SarvamBulbulStreamingTTSSession(StreamingTTSSession):
    """Single-turn Sarvam Bulbul WS session (close-on-barge-in; no server cancel or alignment)."""

    def __init__(
        self,
        *,
        provider: "SarvamBulbulStreamingTTSProvider",
        config: TTSSessionConfig,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> None:
        self._provider = provider
        self._config = config
        self._cancel_token = cancel_token
        self._event_queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
        self._sentinel_pushed = False
        self._cancel_event = asyncio.Event()
        self._ws_cm: Any = None
        self._ws: Any = None
        self._recv_task: Optional[asyncio.Task[None]] = None
        self._started = False
        self._closed = False
        self._cancelled = False
        self._finished_input = False
        self._audio_emitted = False
        self._error_emitted = False
        self._chunk_index = 0
        self._total_bytes = 0
        self._target_codec_name, self._target_sample_rate = _CODEC_TO_SARVAM_FORMAT[config.codec]
        self._target_language = normalize_sarvam_tts_language(
            config.language, default_language=provider._default_language
        )
        self._speaker = validate_voice_id(config.voice_id or provider._default_speaker)

        if self._cancel_token is not None:
            self._cancel_token.register_cleanup(self._cancel_cleanup)

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._provider.capabilities

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _push_sentinel(self) -> None:
        if self._sentinel_pushed:
            return
        if self._event_queue.full():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._event_queue.put_nowait(_SENTINEL)
            self._sentinel_pushed = True
        except asyncio.QueueFull:
            pass

    def _push_event_evicting(self, event: TTSStreamEvent) -> None:
        if self._event_queue.full():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._event_queue.put_nowait(event)
        except asyncio.QueueFull:
            pass

    def _enqueue_error_and_end(
        self,
        code: TTSErrorCode,
        message: str,
        *,
        retryable: bool,
        status_code: Optional[int] = None,
        retry_after_seconds: Optional[Any] = None,
    ) -> None:
        if self._error_emitted or self._cancelled:
            self._push_sentinel()
            return
        self._error_emitted = True
        safe_msg = sanitize_provider_error_message(message, secrets=(self._provider._api_key or "",))
        while self._event_queue.qsize() > _EVENT_QUEUE_MAXSIZE - 2:
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            self._event_queue.put_nowait(
                TTSErrorEvent(
                    code=code,
                    message=safe_msg,
                    retryable=retryable and not self._audio_emitted,
                    status_code=status_code,
                    retry_after_seconds=parse_retry_after_seconds(retry_after_seconds),
                )
            )
        except asyncio.QueueFull:
            pass
        self._push_sentinel()

    async def start(self) -> None:
        if self._started or self._closed:
            return
        if not self._provider.is_configured:
            self._enqueue_error_and_end(
                "tts_not_configured",
                "Sarvam API key is not configured for streaming TTS.",
                retryable=False,
            )
            self._closed = True
            return
        if self._cancelled or (self._cancel_token is not None and self._cancel_token.is_cancelled):
            await self.cancel("cancelled_before_start")
            return

        url = (
            f"{self._provider._ws_url}?model={quote_plus(self._provider._model)}"
            "&send_completion_event=true"
        )
        headers = {"Api-Subscription-Key": str(self._provider._api_key)}
        cleanup_timeout = min(max(self._provider._connect_timeout_seconds, 0.2), 1.0)
        ws_cm: Any = None
        enter_task: Optional[asyncio.Task[Any]] = None
        waiters: list[asyncio.Task[Any]] = []
        ws: Any = None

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
                name=f"sarvam-tts-late-close-{self._config.response_id}",
            )
            self._provider._track_cleanup_task(t)

        aborted = False

        async def _abort_enter_task() -> None:
            nonlocal aborted
            if aborted or enter_task is None:
                return
            aborted = True
            if not enter_task.done():
                enter_task.cancel()
                try:
                    await asyncio.wait({enter_task}, timeout=cleanup_timeout)
                except asyncio.CancelledError:
                    if not enter_task.done():
                        self._provider._track_cleanup_task(enter_task)
                        enter_task.add_done_callback(_close_late_connect)
                    elif not enter_task.cancelled() and enter_task.exception() is None:
                        t = asyncio.create_task(
                            _run_ws_close_bounded(
                                ws_cm, enter_task.result(), timeout_seconds=cleanup_timeout
                            ),
                            name=f"sarvam-tts-cancel-close-{self._config.response_id}",
                        )
                        self._provider._track_cleanup_task(t)
                    self._cancelled = True
                    self._closed = True
                    self._cancel_event.set()
                    self._push_sentinel()
                    raise
            if not enter_task.done():
                self._provider._track_cleanup_task(enter_task)
                enter_task.add_done_callback(_close_late_connect)
            elif not enter_task.cancelled():
                exc = enter_task.exception()
                if exc is None:
                    close_task = asyncio.create_task(
                        _run_ws_close_bounded(
                            ws_cm, enter_task.result(), timeout_seconds=cleanup_timeout
                        ),
                        name=f"sarvam-tts-cancel-close-{self._config.response_id}",
                    )
                    self._provider._track_cleanup_task(close_task)
                    try:
                        await asyncio.shield(close_task)
                    except asyncio.CancelledError:
                        self._cancelled = True
                        self._closed = True
                        self._cancel_event.set()
                        self._push_sentinel()
                        raise

        try:
            ws_target = self._provider._ws_connect_factory(
                url,
                additional_headers=headers,
                max_size=_WS_MAX_MESSAGE_BYTES,
            )
            is_cm = hasattr(ws_target, "__aenter__")
            ws_cm = ws_target if is_cm else None
            if is_cm:
                enter_task = asyncio.create_task(ws_target.__aenter__())
            else:
                enter_task = asyncio.create_task(ws_target)

            waiters.append(asyncio.create_task(self._cancel_event.wait()))
            if self._cancel_token is not None:
                waiters.append(asyncio.create_task(self._cancel_token.cancel_event.wait()))
            wait_set: set[asyncio.Task[Any]] = {enter_task, *waiters}
            done, _ = await asyncio.wait(
                wait_set,
                timeout=self._provider._connect_timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise asyncio.TimeoutError("Timed out connecting to Sarvam TTS WebSocket.")
            if enter_task not in done or self._cancelled or (
                self._cancel_token is not None and self._cancel_token.is_cancelled
            ):
                await _abort_enter_task()
                self._cancelled = True
                self._closed = True
                self._cancel_event.set()
                self._push_sentinel()
                return
            ws = enter_task.result()
            self._ws_cm = ws_cm
            self._ws = ws
        except asyncio.CancelledError:
            await _abort_enter_task()
            self._cancelled = True
            self._closed = True
            self._cancel_event.set()
            self._push_sentinel()
            raise
        except (TimeoutError, asyncio.TimeoutError):
            await _abort_enter_task()
            self._enqueue_error_and_end(
                "tts_connect_timeout",
                "Timed out connecting to Sarvam TTS WebSocket.",
                retryable=True,
            )
            self._closed = True
            return
        except InvalidStatus as exc:
            resp = getattr(exc, "response", None)
            status = getattr(resp, "status_code", None)
            headers_obj = getattr(resp, "headers", None)
            retry_after_hdr: Any = None
            if headers_obj is not None:
                try:
                    retry_after_hdr = headers_obj.get("retry-after") or headers_obj.get("Retry-After")
                except Exception:
                    retry_after_hdr = None
            code = _map_sarvam_status_code(status)
            self._enqueue_error_and_end(
                code,
                f"Sarvam TTS upgrade rejected (HTTP {status}).",
                retryable=code in ("tts_rate_limited", "tts_upstream_error"),
                status_code=status,
                retry_after_seconds=retry_after_hdr,
            )
            self._closed = True
            return
        except Exception as exc:
            self._enqueue_error_and_end(
                "tts_upstream_error",
                f"Sarvam TTS connection failed ({type(exc).__name__}).",
                retryable=True,
            )
            self._closed = True
            return
        finally:
            if waiters:
                for w in waiters:
                    if not w.done():
                        w.cancel()
                try:
                    await asyncio.gather(*waiters, return_exceptions=True)
                except asyncio.CancelledError:
                    if self._ws is not None or self._ws_cm is not None:
                        ws_cm_cur, ws_cur = self._ws_cm, self._ws
                        self._ws_cm = None
                        self._ws = None
                        close_task = asyncio.create_task(
                            _run_ws_close_bounded(ws_cm_cur, ws_cur, timeout_seconds=cleanup_timeout),
                            name=f"sarvam-tts-cancel-close-{self._config.response_id}",
                        )
                        self._provider._track_cleanup_task(close_task)
                    self._cancelled = True
                    self._closed = True
                    self._cancel_event.set()
                    self._push_sentinel()
                    raise

        if self._cancelled or (self._cancel_token is not None and self._cancel_token.is_cancelled):
            await self._close_ws_safe()
            self._cancelled = True
            self._closed = True
            self._cancel_event.set()
            self._push_sentinel()
            return

        config_frame = {
            "type": "config",
            "data": {
                "target_language_code": self._target_language,
                "speaker": self._speaker,
                "output_audio_codec": self._target_codec_name,
                "speech_sample_rate": self._target_sample_rate,
            },
        }
        try:
            await asyncio.wait_for(
                self._ws.send(json.dumps(config_frame)),
                timeout=self._provider._connect_timeout_seconds,
            )
        except asyncio.CancelledError:
            self._cancelled = True
            self._closed = True
            self._cancel_event.set()
            self._push_sentinel()
            await self._close_ws_safe()
            raise
        except Exception as exc:
            await self._close_ws_safe()
            self._enqueue_error_and_end(
                "tts_upstream_error",
                f"Sarvam TTS config send failed ({type(exc).__name__}).",
                retryable=True,
            )
            self._closed = True
            return

        self._started = True
        self._push_event_evicting(
            TTSSessionStartedEvent(
                provider="sarvam",
                model=self._provider._model,
                codec=self._config.codec,
                sample_rate=self._target_sample_rate,
                voice_id=self._speaker,
            )
        )
        self._recv_task = asyncio.create_task(
            self._recv_loop(),
            name=f"sarvam-tts-recv-{self._config.session_id}-{self._config.response_id}",
        )
        if self._cancel_token is not None:
            self._cancel_token.attach_task(self._recv_task)

    async def send_text(self, text: str, *, flush: bool = False) -> None:
        if self._closed or self._cancelled or not self._started or self._ws is None:
            return
        chunks = chunk_sarvam_text(text, max_chars=_MAX_CHARS_PER_MESSAGE)
        try:
            for chunk in chunks:
                if self._closed or self._cancelled:
                    return
                frame = {"type": "text", "data": {"text": chunk}}
                await asyncio.wait_for(
                    self._ws.send(json.dumps(frame)),
                    timeout=self._provider._stream_timeout_seconds,
                )
            if flush and chunks and not self._closed and not self._cancelled:
                await asyncio.wait_for(
                    self._ws.send(json.dumps({"type": "flush"})),
                    timeout=self._provider._stream_timeout_seconds,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._enqueue_error_and_end(
                "tts_upstream_error",
                f"Sarvam TTS text send failed ({type(exc).__name__}).",
                retryable=not self._audio_emitted,
            )
            self._closed = True
            recv_task = self._recv_task
            self._recv_task = None
            if recv_task is not None and not recv_task.done():
                recv_task.cancel()
            await self._close_ws_safe()

    async def finish_input(self) -> None:
        if self._closed or self._cancelled or self._finished_input:
            return
        self._finished_input = True
        if self._started and self._ws is not None:
            try:
                await asyncio.wait_for(
                    self._ws.send(json.dumps({"type": "flush"})),
                    timeout=self._provider._stream_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._enqueue_error_and_end(
                    "tts_upstream_error",
                    f"Sarvam TTS flush failed ({type(exc).__name__}).",
                    retryable=not self._audio_emitted,
                )
                self._closed = True
                recv_task = self._recv_task
                self._recv_task = None
                if recv_task is not None and not recv_task.done():
                    recv_task.cancel()
                await self._close_ws_safe()

    async def _recv_loop(self) -> None:
        final_seen = False
        try:
            assert self._ws is not None
            while not self._closed and not self._cancelled:
                timeout = (
                    self._provider._first_audio_timeout_seconds
                    if not self._audio_emitted
                    else self._provider._stream_timeout_seconds
                )
                try:
                    raw = await asyncio.wait_for(self._ws.recv(), timeout=timeout)
                except asyncio.TimeoutError:
                    code: TTSErrorCode = (
                        "tts_first_audio_timeout"
                        if not self._audio_emitted
                        else "tts_stream_timeout"
                    )
                    self._enqueue_error_and_end(
                        code,
                        "Sarvam TTS timed out waiting for upstream audio.",
                        retryable=not self._audio_emitted,
                    )
                    self._closed = True
                    await self._close_ws_safe()
                    return
                except ConnectionClosed:
                    break

                if isinstance(raw, (bytes, bytearray)):
                    self._enqueue_error_and_end(
                        "tts_protocol_error",
                        "Sarvam TTS sent unexpected binary WebSocket frame.",
                        retryable=False,
                    )
                    await self._close_ws_safe()
                    return
                if not isinstance(raw, str):
                    self._enqueue_error_and_end(
                        "tts_protocol_error",
                        "Sarvam TTS sent unsupported WebSocket frame type.",
                        retryable=False,
                    )
                    await self._close_ws_safe()
                    return
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    self._enqueue_error_and_end(
                        "tts_protocol_error",
                        "Sarvam TTS returned malformed JSON frame.",
                        retryable=False,
                    )
                    await self._close_ws_safe()
                    return
                if not isinstance(payload, dict):
                    self._enqueue_error_and_end(
                        "tts_protocol_error",
                        "Sarvam TTS JSON frame must be an object.",
                        retryable=False,
                    )
                    await self._close_ws_safe()
                    return

                msg_type = str(payload.get("type", "")).strip().lower()
                data = payload.get("data")
                if msg_type == "audio":
                    b64 = data.get("audio") if isinstance(data, dict) else None
                    if not isinstance(b64, str) or not b64:
                        self._enqueue_error_and_end(
                            "tts_protocol_error",
                            "Sarvam TTS audio frame missing base64 audio payload.",
                            retryable=False,
                        )
                        await self._close_ws_safe()
                        return
                    try:
                        decoded = base64.b64decode(b64, validate=True)
                    except (binascii.Error, ValueError):
                        self._enqueue_error_and_end(
                            "tts_protocol_error",
                            "Sarvam TTS audio frame contained invalid base64.",
                            retryable=False,
                        )
                        await self._close_ws_safe()
                        return
                    if len(decoded) > _WS_MAX_MESSAGE_BYTES:
                        self._enqueue_error_and_end(
                            "tts_protocol_error",
                            "Sarvam TTS decoded audio frame exceeded size limit.",
                            retryable=False,
                        )
                        await self._close_ws_safe()
                        return
                    if decoded:
                        self._audio_emitted = True
                        self._total_bytes += len(decoded)
                        if self._cancelled or self._closed:
                            return
                        await self._event_queue.put(
                            TTSAudioChunkEvent(
                                audio_bytes=decoded,
                                codec=self._config.codec,
                                sample_rate=self._target_sample_rate,
                                chunk_index=self._chunk_index,
                            )
                        )
                        self._chunk_index += 1
                elif msg_type == "event":
                    ev_type = str(data.get("event_type", "")).strip().lower() if isinstance(data, dict) else ""
                    if ev_type == "final":
                        final_seen = True
                        if not self._cancelled and not self._closed:
                            await self._event_queue.put(
                                TTSSessionEndEvent(
                                    total_bytes=self._total_bytes,
                                    provider_chunks=self._chunk_index,
                                    finish_reason="completed",
                                )
                            )
                            if not self._sentinel_pushed:
                                await self._event_queue.put(_SENTINEL)
                                self._sentinel_pushed = True
                        else:
                            self._push_sentinel()
                        return
                elif msg_type == "error":
                    raw_status = data.get("code") if isinstance(data, dict) else None
                    status_int: Optional[int] = None
                    if isinstance(raw_status, int) and not isinstance(raw_status, bool):
                        status_int = raw_status
                    elif isinstance(raw_status, str) and raw_status.strip().isdigit():
                        status_int = int(raw_status.strip())
                    err_code = _map_sarvam_status_code(status_int)
                    raw_err_msg = data.get("message") if isinstance(data, dict) else "Sarvam TTS error."
                    raw_retry_after: Any = None
                    if isinstance(data, dict):
                        raw_retry_after = (
                            data.get("retry_after")
                            if data.get("retry_after") is not None
                            else data.get("retry_after_seconds")
                        )
                    self._enqueue_error_and_end(
                        err_code,
                        str(raw_err_msg or "Sarvam TTS error."),
                        retryable=err_code in ("tts_rate_limited", "tts_stream_timeout", "tts_upstream_error")
                        and not self._audio_emitted,
                        status_code=status_int,
                        retry_after_seconds=raw_retry_after,
                    )
                    await self._close_ws_safe()
                    return

            if not final_seen and not self._cancelled and not self._closed:
                self._enqueue_error_and_end(
                    "tts_upstream_error",
                    "Sarvam TTS WebSocket closed before final completion event.",
                    retryable=not self._audio_emitted,
                )
        except asyncio.CancelledError:
            self._push_sentinel()
            raise
        except Exception as exc:
            if not self._cancelled and not self._closed:
                self._enqueue_error_and_end(
                    "tts_upstream_error",
                    f"Sarvam TTS receive loop failed ({type(exc).__name__}).",
                    retryable=not self._audio_emitted,
                )
        finally:
            self._push_sentinel()

    async def events(self) -> AsyncIterator[TTSStreamEvent]:
        while True:
            item = await self._event_queue.get()
            if item is _SENTINEL:
                return
            yield item

    async def _close_ws_safe(self) -> None:
        ws_cm, ws = self._ws_cm, self._ws
        self._ws_cm = None
        self._ws = None
        await _run_ws_close_bounded(ws_cm, ws, timeout_seconds=1.0)

    async def _cancel_cleanup(self) -> None:
        task = asyncio.create_task(self.cancel("token_cancelled"))
        self._provider._track_cleanup_task(task)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
        except Exception:
            pass

    async def cancel(self, reason: str = "cancelled") -> None:
        del reason
        if self._cancelled:
            return
        self._cancelled = True
        self._closed = True
        self._cancel_event.set()
        recv_task = self._recv_task
        self._recv_task = None
        if recv_task is not None and not recv_task.done():
            recv_task.cancel()
        await self._close_ws_safe()
        if recv_task is not None and not recv_task.done():
            try:
                await asyncio.wait_for(recv_task, timeout=0.5)
            except Exception:
                pass
        self._push_sentinel()

    async def close(self) -> None:
        if self._closed:
            return
        await self.cancel("closed")


class SarvamBulbulStreamingTTSProvider(StreamingTTSProvider):
    """Streaming WebSocket TTS provider for Sarvam Bulbul v4 Flash / v3 models."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        ws_url: str = "wss://api.sarvam.ai/text-to-speech/ws",
        model: str = "bulbul:v4-flash",
        default_language: str = "en-IN",
        default_speaker: str = "simran_en_customer",
        connect_timeout_seconds: float = 2.0,
        first_audio_timeout_seconds: float = 3.0,
        stream_timeout_seconds: float = 15.0,
        is_production: bool = False,
        ws_connect_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._ws_url = validate_sarvam_tts_ws_url(ws_url, is_production=is_production)
        norm_lang = (default_language or "").strip()
        if norm_lang not in SARVAM_TTS_SUPPORTED_LANGUAGES:
            raise TTSCapabilityError(
                "unsupported_tts_language",
                f"Unsupported Sarvam TTS default language '{default_language}'.",
            )
        self._default_speaker = validate_voice_id(default_speaker)
        self._api_key = api_key
        norm_model = (model or "bulbul:v4-flash").strip()
        if not _SARVAM_TTS_MODEL_RE.fullmatch(norm_model):
            raise ValueError("SARVAM_TTS_MODEL must match ^[A-Za-z0-9._:/-]{1,64}$.")
        self._model = norm_model
        self._default_language = norm_lang
        self._connect_timeout_seconds = connect_timeout_seconds
        self._first_audio_timeout_seconds = first_audio_timeout_seconds
        self._stream_timeout_seconds = stream_timeout_seconds
        self._ws_connect_factory = ws_connect_factory or _NoRedirectWebSocketsConnect
        self._cleanup_tasks: set[asyncio.Task[Any]] = set()
        self._capabilities = TTSCapabilities(
            provider_name="sarvam",
            model_name=self._model,
            supports_streaming_input=True,
            supports_streaming_output=True,
            supports_alignment=False,
            supports_server_cancel=False,
            supported_codecs=_SARVAM_SUPPORTED_CODECS,
            supported_sample_rates=_SARVAM_SUPPORTED_RATES,
            max_chars_per_message=_MAX_CHARS_PER_MESSAGE,
            sample_rate_by_codec=((CODEC_MP3, 22050),),
        )

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._capabilities

    @property
    def is_configured(self) -> bool:
        return is_valid_api_key(self._api_key)

    def _track_cleanup_task(self, task: asyncio.Task[Any]) -> None:
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)

    def create_session(
        self,
        config: TTSSessionConfig,
        *,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> SarvamBulbulStreamingTTSSession:
        if config.codec not in _CODEC_TO_SARVAM_FORMAT:
            raise TTSCapabilityError(
                "unsupported_tts_codec",
                f"Sarvam TTS does not support codec id {config.codec}.",
            )
        return SarvamBulbulStreamingTTSSession(
            provider=self,
            config=config,
            cancel_token=cancel_token,
        )

    async def close(self) -> None:
        while self._cleanup_tasks:
            pending = list(self._cleanup_tasks)
            await asyncio.gather(*pending, return_exceptions=True)
            self._cleanup_tasks.difference_update(pending)
