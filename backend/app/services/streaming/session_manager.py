"""WebSocket streaming session lifecycle, framing dispatch, backpressure, and cleanup."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
import logging
import re
import time
from typing import Any, Optional, Protocol

from app.core.async_safety import (
    _retrieve_task_exception,
    drain_tasks_shielded,
    run_shielded_cleanup,
)
from app.core.logging import clear_request_context, set_stream_context
from app.orchestrator.nodes import format_interrupted_assistant_text
from app.services.session_store import RedisSessionStore, SessionStoreError
from app.services.streaming.lifecycle import (
    ActiveStreamRegistry,
    BoundedAudioQueue,
    BoundedDownlinkQueue,
    CancelRateLimiter,
    DownlinkItem,
    HeartbeatTracker,
    StreamLifecycleState,
    TurnCancellationToken,
)
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    FLAG_EOS,
    FRAME_UPLINK,
    HEADER_SIZE,
    MAX_BINARY_PAYLOAD_BYTES,
    MAX_JSON_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    WS_CLOSE_INTERNAL_ERROR,
    WS_CLOSE_MESSAGE_TOO_BIG,
    WS_CLOSE_NORMAL,
    WS_CLOSE_POLICY_VIOLATION,
    WS_CLOSE_SESSION_NOT_FOUND,
    BinaryAudioFrame,
    GenerationFence,
    ProtocolValidationError,
    SequenceTracker,
    build_json_envelope,
    pack_binary_frame,
    unpack_binary_frame,
    validate_binary_frame_fields,
    validate_json_envelope,
)
from app.services.streaming.llm.router import (
    LLMConfigurationError,
    LLMProviderRouter,
    LLMRouteDecision,
)
from app.services.streaming.providers.errors import (
    ProviderCircuitOpenError,
    normalize_provider_error,
)
from app.services.streaming.providers.resilience import (
    CircuitPermit,
    ProviderCircuitRegistry,
)
from app.services.streaming.stt.base import StreamingSTTSession, STTSessionConfig
from app.services.streaming.stt.events import (
    STTCapabilityError,
    STTConfigurationError,
    STTErrorEvent,
    STTFinalTranscriptEvent,
    STTPartialTranscriptEvent,
    STTTranscriptHandoff,
)
from app.services.streaming.stt.router import STTProviderRouter, STTRouteDecision
from app.services.streaming.tts.events import (
    TTSCapabilityError,
    TTSConfigurationError,
    TTSVoiceValidationError,
    validate_voice_id,
)
from app.services.streaming.tts.router import TTSProviderRouter, TTSRouteDecision
from app.services.streaming.vad import (
    BargeInConfig,
    BargeInGate,
    EndpointingConfig,
    EndpointingStateMachine,
    VADAudioRejectedEvent,
    VADEngine,
    VADErrorEvent,
    VADEvent,
    VADResetEvent,
    VADSpeechContinueEvent,
    VADSpeechEndEvent,
    VADSpeechStartEvent,
)

logger = logging.getLogger(__name__)

_DETACHED_PER_TOKEN_TIMEOUT_SECONDS = 2.2
_DETACHED_WORKER_TIMEOUT_SECONDS = 2.5
_MAX_DETACHED_CLEANUP_WORKERS = 4

_VALID_RESPONSE_MODES = frozenset({"llm_stream", "deterministic"})
_VALID_PLAYBACK_ACK_EVENTS = frozenset(
    {"first_audio_played", "playback_stopped", "playback_ended"}
)
_VALID_CANCEL_REASONS = frozenset(
    {"user_stop", "barge_in", "otp_submit", "new_turn"}
)
_RESP_ID_NUM_RE = re.compile(r"^resp-(\d+)$")


class StreamWebSocket(Protocol):
    """Minimal async WebSocket contract accepted by `StreamingSession`."""

    async def receive(self) -> dict[str, Any]: ...
    async def send_text(self, data: str) -> None: ...
    async def send_bytes(self, data: bytes) -> None: ...
    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None: ...


class StreamingSession:
    """Owns queues, sequence/generation fencing, heartbeat, and cleanup for one WS call."""

    def __init__(
        self,
        *,
        session_id: str,
        websocket: StreamWebSocket,
        session_store: RedisSessionStore,
        registry: ActiveStreamRegistry,
        stt_router: Optional[STTProviderRouter] = None,
        tts_router: Optional[TTSProviderRouter] = None,
        llm_router: Optional[LLMProviderRouter] = None,
        circuit_registry: Optional[ProviderCircuitRegistry] = None,
        on_final_transcript: Optional[Callable[[STTTranscriptHandoff], Awaitable[None]]] = None,
        response_coordinator: Optional[Any] = None,
        vad_engine: Optional[VADEngine] = None,
        vad_config: Optional[EndpointingConfig] = None,
        barge_in_config: Optional[BargeInConfig] = None,
        barge_in_clock: Optional[Callable[[], float]] = None,
        max_binary_payload_bytes: int = MAX_BINARY_PAYLOAD_BYTES,
        max_json_message_bytes: int = MAX_JSON_MESSAGE_BYTES,
        uplink_queue_size: int = 64,
        downlink_queue_size: int = 128,
        heartbeat_interval_seconds: float = 15.0,
        idle_timeout_seconds: float = 120.0,
        cancel_rate_limit_max: int = 10,
        cancel_rate_limit_window_seconds: float = 5.0,
        default_response_mode: str = "llm_stream",
        tts_backpressure_timeout_seconds: float = 3.0,
        start_uplink_consumer: bool = True,
    ) -> None:
        self.session_id = session_id
        self.websocket = websocket
        self.session_store = session_store
        self.registry = registry
        self._stt_router = stt_router
        self._tts_router = tts_router
        self._llm_router = llm_router
        self._circuit_registry = circuit_registry
        self._on_final_transcript = on_final_transcript
        self._response_coordinator = response_coordinator
        self._vad_pipeline: Optional[EndpointingStateMachine] = (
            EndpointingStateMachine(
                engine=vad_engine,
                config=vad_config or EndpointingConfig(),
                max_chunk_bytes=max_binary_payload_bytes,
            )
            if vad_engine is not None
            else None
        )
        self._barge_in_config = barge_in_config or BargeInConfig()
        self._barge_in_config.validate()
        self._barge_in_gate = BargeInGate(self._barge_in_config, clock=barge_in_clock)
        if self._vad_pipeline is not None:
            self._barge_in_gate.update_neg_threshold(self._vad_pipeline.config.neg_threshold)
        self._session_barge_in_override: bool = True
        self.max_binary_payload_bytes = max_binary_payload_bytes
        self.max_json_message_bytes = max_json_message_bytes
        self.response_mode = (
            default_response_mode if default_response_mode in _VALID_RESPONSE_MODES else "llm_stream"
        )
        self._tts_backpressure_timeout_seconds = tts_backpressure_timeout_seconds
        self.start_uplink_consumer = start_uplink_consumer

        self.state: StreamLifecycleState = StreamLifecycleState.CONNECTING
        self.uplink_seq = SequenceTracker()
        self.generation_fence = GenerationFence(initial=0)
        self.active_token: Optional[TurnCancellationToken] = None
        self.active_turn_id: Optional[str] = None
        self._active_response_turn_id: Optional[str] = None
        self.active_response_id: Optional[str] = None

        self._stt_route: Optional[STTRouteDecision] = None
        self._tts_route: Optional[TTSRouteDecision] = None
        self._llm_route: Optional[LLMRouteDecision] = None
        self._tts_session_active: bool = False
        self._tts_active_owner: Optional[TurnCancellationToken] = None
        self._goodbye_token: Optional[TurnCancellationToken] = None
        self._stt_turn_counter: int = 0
        self._response_counter: int = 0
        self._counted_turn_ids: set[str] = set()
        self._active_stt_session: Optional[StreamingSTTSession] = None
        self._active_stt_turn_id: Optional[str] = None
        self._active_stt_token: Optional[TurnCancellationToken] = None
        self._active_vad_turn_id: Optional[str] = None
        self._inflight_stt_tokens: set[TurnCancellationToken] = set()
        self._pending_stt_cleanup_tokens: list[TurnCancellationToken] = []
        self._pending_response_cleanup_tokens: list[TurnCancellationToken] = []
        self._detached_cleanup_tasks: deque[asyncio.Task[Any]] = deque()
        self._detached_worker_snapshots: dict[
            asyncio.Task[Any],
            tuple[list[TurnCancellationToken], list[TurnCancellationToken]],
        ] = {}
        self._last_uplink_codec: int = CODEC_PCM_S16LE_16K
        self.last_transcript_handoff: Optional[STTTranscriptHandoff] = None

        self.uplink_queue = BoundedAudioQueue(maxsize=uplink_queue_size)
        self.downlink_queue = BoundedDownlinkQueue(maxsize=downlink_queue_size)
        self.cancel_rate_limiter = CancelRateLimiter(
            max_cancels=cancel_rate_limit_max,
            window_seconds=cancel_rate_limit_window_seconds,
        )
        self.heartbeat = HeartbeatTracker(
            interval_seconds=heartbeat_interval_seconds,
            idle_timeout_seconds=idle_timeout_seconds,
        )

        self.connected_at: float = time.perf_counter()
        self._downlink_json_seq: int = 0
        self._downlink_audio_seq: int = 0
        self._tasks: set[asyncio.Task[Any]] = set()
        self._cleaned_up: bool = False
        self._draining_for_close: bool = False
        self._close_requested_code: Optional[int] = None
        self._close_requested_reason: Optional[str] = None
        self._close_requested_event = asyncio.Event()
        self._downlink_sending: bool = False
        self._downlink_idle = asyncio.Event()
        self._downlink_idle.set()

        # Telemetry counters (never contain audio bytes or PII)
        self.uplink_frames_received: int = 0
        self.uplink_bytes_received: int = 0
        self.cancellations_count: int = 0
        self.turns_seen: int = 0

    def relative_ts_ms(self) -> int:
        return int((time.perf_counter() - self.connected_at) * 1000.0) & 0xFFFFFFFF

    def _next_json_seq(self) -> int:
        self._downlink_json_seq += 1
        return self._downlink_json_seq

    def _next_audio_seq(self) -> int:
        self._downlink_audio_seq += 1
        return self._downlink_audio_seq

    def _bind_log_context(self) -> None:
        set_stream_context(
            session_id=self.session_id,
            turn_id=self.active_turn_id,
            response_id=self.active_response_id,
            generation_id=self.generation_fence.active_generation_id,
        )

    @property
    def live_task_count(self) -> int:
        return sum(1 for t in self._tasks if not t.done())

    @property
    def effective_barge_in_enabled(self) -> bool:
        return bool(
            self._barge_in_config.enabled
            and self._vad_pipeline is not None
            and self._session_barge_in_override
        )

    def begin_response_generation(
        self,
        *,
        turn_id: Optional[str] = None,
        response_id: Optional[str] = None,
        advance_fence: bool = True,
    ) -> TurnCancellationToken:
        """Optionally advance monotonic `generation_id` and create a fresh token."""
        new_gen = (
            self.generation_fence.advance()
            if advance_fence
            else self.generation_fence.active_generation_id
        )
        self._active_response_turn_id = turn_id
        self.active_turn_id = turn_id
        self.active_response_id = response_id
        token = TurnCancellationToken(generation_id=new_gen)
        self.active_token = token
        self._bind_log_context()
        return token

    def _allocate_turn_id(self) -> str:
        self._stt_turn_counter += 1
        return f"turn-{self._stt_turn_counter:03d}"

    def _allocate_response_id(self) -> str:
        self._response_counter += 1
        return f"resp-{self._response_counter:03d}"

    def detach_active_token(self, token: TurnCancellationToken) -> None:
        """Clear `active_token` only if it still refers to `token`."""
        if self.active_token is token:
            self.active_token = None

    def _queue_response_cleanup(self, token: Optional[TurnCancellationToken]) -> None:
        if token is not None and token not in self._pending_response_cleanup_tokens:
            self._pending_response_cleanup_tokens.append(token)

    def _pop_pending_cleanup_snapshots(
        self,
    ) -> tuple[list[TurnCancellationToken], list[TurnCancellationToken]]:
        response_tokens = list(self._pending_response_cleanup_tokens)
        self._pending_response_cleanup_tokens.clear()
        stt_tokens = list(self._pending_stt_cleanup_tokens)
        self._pending_stt_cleanup_tokens.clear()
        return response_tokens, stt_tokens

    async def _run_pending_response_cleanups(
        self,
        *,
        timeout_per_token: float = _DETACHED_PER_TOKEN_TIMEOUT_SECONDS,
    ) -> None:
        """Run cleanups for all detached response tokens once, bounded per token."""
        pending = list(self._pending_response_cleanup_tokens)
        self._pending_response_cleanup_tokens.clear()
        await self._run_response_token_snapshot(pending, timeout_per_token=timeout_per_token)

    async def _run_response_token_snapshot(
        self,
        pending: list[TurnCancellationToken],
        *,
        timeout_per_token: float = _DETACHED_PER_TOKEN_TIMEOUT_SECONDS,
    ) -> None:
        # Rely on TurnCancellationToken.run_cleanups(per_callback_timeout=...) so one
        # stalling callback never cancels sibling callbacks or child token cleanups (M25-G2-M1).
        for resp_tok in pending:
            try:
                await resp_tok.run_cleanups(per_callback_timeout=timeout_per_token)
            except Exception as exc:
                logger.warning(
                    "Detached response cleanup failed",
                    extra={
                        "event": "stream.cleanup_error",
                        "data": {
                            "generation_id": resp_tok.generation_id,
                            "error_type": type(exc).__name__,
                        },
                    },
                )

    async def _run_stt_token_snapshot(
        self,
        pending: list[TurnCancellationToken],
        *,
        timeout_per_token: float = _DETACHED_PER_TOKEN_TIMEOUT_SECONDS,
    ) -> None:
        for stt_tok in pending:
            try:
                await stt_tok.run_cleanups(per_callback_timeout=timeout_per_token)
            except Exception as exc:
                logger.warning(
                    "Detached STT cleanup failed",
                    extra={
                        "event": "stream.cleanup_error",
                        "data": {
                            "generation_id": stt_tok.generation_id,
                            "error_type": type(exc).__name__,
                        },
                    },
                )

    @staticmethod
    def _merge_unique_tokens(
        first: list[TurnCancellationToken],
        second: list[TurnCancellationToken],
    ) -> list[TurnCancellationToken]:
        seen: set[int] = set()
        merged: list[TurnCancellationToken] = []
        for tok in (*first, *second):
            tid = id(tok)
            if tid not in seen:
                seen.add(tid)
                merged.append(tok)
        return merged

    def _schedule_detached_cleanup(
        self,
        *,
        response_tokens: Optional[list[TurnCancellationToken]] = None,
        stt_tokens: Optional[list[TurnCancellationToken]] = None,
        generation_id: int = 0,
        response_id: Optional[str] = None,
    ) -> Optional[asyncio.Task[Any]]:
        """Spawn a FIFO-tracked bounded cleanup worker (cap 4 per session, D4)."""
        if response_tokens is None and stt_tokens is None:
            resp_snap, stt_snap = self._pop_pending_cleanup_snapshots()
        else:
            resp_snap = list(response_tokens or [])
            stt_snap = list(stt_tokens or [])
        if not resp_snap and not stt_snap:
            return None

        # Prune completed workers before checking the FIFO cap.
        while self._detached_cleanup_tasks and self._detached_cleanup_tasks[0].done():
            done_task = self._detached_cleanup_tasks.popleft()
            self._detached_worker_snapshots.pop(done_task, None)
        alive: deque[asyncio.Task[Any]] = deque()
        for existing_task in self._detached_cleanup_tasks:
            if existing_task.done():
                self._detached_worker_snapshots.pop(existing_task, None)
            else:
                alive.append(existing_task)
        self._detached_cleanup_tasks = alive

        evicted_resp: list[TurnCancellationToken] = []
        evicted_stt: list[TurnCancellationToken] = []
        while len(self._detached_cleanup_tasks) >= _MAX_DETACHED_CLEANUP_WORKERS:
            oldest = self._detached_cleanup_tasks.popleft()
            old_resp, old_stt = self._detached_worker_snapshots.pop(oldest, ([], []))
            if not oldest.done():
                oldest.cancel()
            # Carry forward any tokens whose cleanups have not yet been drained (M25-G2-M3).
            evicted_resp = self._merge_unique_tokens(evicted_resp, old_resp)
            evicted_stt = self._merge_unique_tokens(evicted_stt, old_stt)
        if evicted_resp:
            resp_snap = self._merge_unique_tokens(evicted_resp, resp_snap)
        if evicted_stt:
            stt_snap = self._merge_unique_tokens(evicted_stt, stt_snap)

        async def _worker() -> None:
            started = time.perf_counter()
            timed_out = False
            error_type: Optional[str] = None
            inner = asyncio.create_task(_run_inner())
            try:
                done, pending = await asyncio.wait(
                    {inner},
                    timeout=_DETACHED_WORKER_TIMEOUT_SECONDS,
                )
                if pending:
                    timed_out = True
                    inner.cancel()
                    settled, _ = await asyncio.wait({inner}, timeout=0.1)
                    for fin in settled:
                        if not fin.cancelled():
                            _ = fin.exception()
                    if not inner.done():
                        inner.add_done_callback(
                            lambda t: None if t.cancelled() else t.exception()
                        )
                    if not self._cleaned_up:
                        for tok in resp_snap:
                            if tok.has_pending_cleanups:
                                self._queue_response_cleanup(tok)
                        for tok in stt_snap:
                            if (
                                tok.has_pending_cleanups
                                and tok not in self._pending_stt_cleanup_tokens
                            ):
                                self._pending_stt_cleanup_tokens.append(tok)
                    logger.warning(
                        "Detached cleanup worker exceeded overall timeout",
                        extra={
                            "event": "ws.response_cleanup_timeout",
                            "data": {
                                "generation_id": generation_id,
                                "response_id": response_id,
                                "timeout_seconds": _DETACHED_WORKER_TIMEOUT_SECONDS,
                            },
                        },
                    )
                else:
                    for fin in done:
                        if not fin.cancelled():
                            exc = fin.exception()
                            if exc is not None:
                                error_type = type(exc).__name__
            except asyncio.CancelledError:
                if not inner.done():
                    inner.cancel()
                inner.add_done_callback(
                    lambda t: None if t.cancelled() else t.exception()
                )
                raise
            except Exception as exc:
                error_type = type(exc).__name__
            finally:
                cur = asyncio.current_task()
                if cur is not None:
                    self._detached_worker_snapshots.pop(cur, None)
                    try:
                        self._detached_cleanup_tasks.remove(cur)
                    except ValueError:
                        pass
                duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
                log_data: dict[str, Any] = {
                    "generation_id": generation_id,
                    "response_id": response_id,
                    "duration_ms": duration_ms,
                    "timed_out": timed_out,
                }
                if error_type is not None:
                    log_data["error_type"] = error_type
                logger.info(
                    "Detached stream cleanup completed",
                    extra={"event": "ws.cleanup_completed", "data": log_data},
                )

        async def _run_inner() -> None:
            tasks: list[asyncio.Task[None]] = []
            if resp_snap:
                tasks.append(
                    asyncio.create_task(
                        self._run_response_token_snapshot(
                            resp_snap,
                            timeout_per_token=_DETACHED_PER_TOKEN_TIMEOUT_SECONDS,
                        )
                    )
                )
            if stt_snap:
                tasks.append(
                    asyncio.create_task(
                        self._run_stt_token_snapshot(
                            stt_snap,
                            timeout_per_token=_DETACHED_PER_TOKEN_TIMEOUT_SECONDS,
                        )
                    )
                )
            if not tasks:
                return
            try:
                await asyncio.gather(*tasks)
            except asyncio.CancelledError:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                try:
                    await asyncio.wait(tasks, timeout=0.05)
                except asyncio.CancelledError:
                    pass
                for t in tasks:
                    if t.done() and not t.cancelled():
                        _ = t.exception()
                    elif not t.done():
                        t.add_done_callback(
                            lambda finished: None if finished.cancelled() else finished.exception()
                        )
                raise

        task = self._spawn_task(
            _worker(),
            name=f"ws-cleanup-{self.session_id}-{generation_id}",
        )
        self._detached_cleanup_tasks.append(task)
        self._detached_worker_snapshots[task] = (resp_snap, stt_snap)
        return task

    def schedule_interrupted_history_patch(
        self,
        *,
        token: TurnCancellationToken,
        delivery_status: Optional[str] = None,
    ) -> bool:
        """Schedule a bounded response-ID-anchored CAS history patch without awaiting."""
        if not self._barge_in_config.history_patch_enabled:
            return False
        if self._response_coordinator is None:
            return False
        if self._cleaned_up or self.state == StreamLifecycleState.CLOSED:
            return False
        ctx = token.history_context
        if ctx is None or not ctx.response_id or ctx.session_ended or ctx.response_completed:
            return False

        emitted_prefix = "".join(ctx.emitted_parts)
        has_emitted_text = bool(emitted_prefix.strip())
        before_audio = ctx.tts_clauses_sent > 0 and ctx.audio_chunks_sent == 0
        if delivery_status is not None:
            resolved_status = delivery_status
        elif has_emitted_text or ctx.audio_chunks_sent > 0:
            resolved_status = "interrupted"
        elif before_audio:
            resolved_status = "cancelled_before_output"
        elif ctx.is_tier1_policy and ctx.llm_completed:
            resolved_status = "interrupted"
        else:
            resolved_status = "cancelled_before_output"

        patched_content = format_interrupted_assistant_text(
            is_tier1_policy=ctx.is_tier1_policy,
            is_otp_pending_guard=ctx.is_otp_pending_guard,
            base_text=ctx.deterministic_text,
            emitted_prefix=emitted_prefix,
            before_audio=before_audio,
            audio_chunks_sent=ctx.audio_chunks_sent,
        )
        target_response_id = ctx.response_id
        coordinator = self._response_coordinator

        async def _patch_worker() -> None:
            try:
                patch_fn = getattr(coordinator, "patch_interrupted_history", None)
                if callable(patch_fn):
                    await patch_fn(
                        session_id=self.session_id,
                        response_id=target_response_id,
                        delivery_status=resolved_status,
                        patched_content=patched_content,
                        lock_wait_timeout=0.3,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Interrupted history patch worker failed",
                    extra={
                        "event": "history.interruption_patched",
                        "data": {
                            "response_id": target_response_id,
                            "delivery_status": resolved_status,
                            "prefix_chars": len(patched_content),
                            "outcome": f"error:{type(exc).__name__}",
                        },
                    },
                )

        self._spawn_task(
            _patch_worker(),
            name=f"ws-hpatch-{self.session_id}-{target_response_id}",
        )
        return True

    @property
    def active_tts_route(self) -> Optional[TTSRouteDecision]:
        return self._tts_route

    @property
    def active_llm_route(self) -> Optional[LLMRouteDecision]:
        return self._llm_route

    @property
    def is_tts_session_active(self) -> bool:
        return self._tts_session_active

    def set_tts_session_active(
        self,
        active: bool,
        *,
        owner: Optional[TurnCancellationToken] = None,
    ) -> None:
        if active:
            self._tts_session_active = True
            self._tts_active_owner = owner
            return
        if (
            owner is None
            or self._tts_active_owner is None
            or self._tts_active_owner is owner
        ):
            self._tts_session_active = False
            self._tts_active_owner = None

    def purge_stale_downlink_with_bytes(self) -> tuple[int, int]:
        """Purge stale/cancelled downlink items, return `(removed, purged_bytes)`."""
        removed, purged_bytes = self.downlink_queue.purge_stale_with_bytes(self.generation_fence)
        if self.downlink_queue.size == 0 and not self._downlink_sending:
            self._downlink_idle.set()
        return removed, purged_bytes

    def purge_stale_downlink(self) -> int:
        """Purge stale/cancelled downlink items and update `_downlink_idle` if drained."""
        removed, _ = self.purge_stale_downlink_with_bytes()
        return removed

    def _compute_cancelled_stage(self, prev_state: StreamLifecycleState) -> str:
        """Compute cancelled_at_stage with M24-M1 precedence."""
        if prev_state == StreamLifecycleState.SPEAKING:
            return "playback"
        if self._tts_session_active:
            return "tts"
        if prev_state == StreamLifecycleState.PROCESSING:
            return "llm"
        return "idle"

    def begin_goodbye_drain(self, token: TurnCancellationToken) -> None:
        """Lock out new turn supersession while keeping goodbye token cancellable (M24-H7)."""
        self._draining_for_close = True
        self._goodbye_token = token

    def mark_turn_counted(self, turn_id: Optional[str]) -> None:
        """Count a logical user turn once without double-counting VAD and manual EOS."""
        if not turn_id:
            return
        if turn_id not in self._counted_turn_ids:
            self._counted_turn_ids.add(turn_id)
            self.turns_seen += 1

    def interrupt_active_response_nowait(
        self,
        *,
        reason: str = "user_stop",
        trigger_source: Optional[str] = None,
        emit_event: bool = True,
        stage_override: Optional[str] = None,
        cancel_stt_and_vad: bool = False,
        force_fence: bool = False,
        schedule_cleanup: bool = True,
    ) -> dict[str, Any]:
        """Synchronously fence, cancel active tokens, purge stale downlink, and emit interrupt.

        Zero awaits execute on this critical path (M25 §D.1 Stages 3–8).
        """
        started = time.perf_counter()
        if trigger_source is not None:
            resolved_source = trigger_source
        elif reason == "barge_in":
            resolved_source = "vad_barge_in"
        elif reason == "new_turn":
            resolved_source = "new_turn"
        elif reason == "otp_submitted":
            resolved_source = "otp_submitted"
        else:
            resolved_source = "client_cancel"

        prev_state = self.state
        if prev_state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
            current_gen = self.generation_fence.active_generation_id
            return {
                "cancelled_generation_id": current_gen,
                "active_generation_id": current_gen,
                "reason": reason,
                "trigger_source": resolved_source,
                "cancelled_at_stage": "closed",
                "purged_downlink_items": 0,
                "history_patch_scheduled": False,
                "cancel_propagation_ms": 0.0,
            }

        # D7 / Gap G5 / M25-G2-M2: goodbye drain matrix — never revert to LISTENING.
        if self._draining_for_close:
            if resolved_source in ("vad_barge_in", "new_turn"):
                current_gen = self.generation_fence.active_generation_id
                logger.debug(
                    "Ignored barge-in or new turn during goodbye drain",
                    extra={
                        "event": "ws.barge_in_deduped",
                        "data": {
                            "generation_id": current_gen,
                            "reason": "goodbye_drain",
                        },
                    },
                )
                return {
                    "cancelled_generation_id": current_gen,
                    "active_generation_id": current_gen,
                    "reason": reason,
                    "trigger_source": resolved_source,
                    "cancelled_at_stage": "draining",
                    "purged_downlink_items": 0,
                    "history_patch_scheduled": False,
                    "cancel_propagation_ms": 0.0,
                }
            cancelled_gen = self.generation_fence.active_generation_id
            cancelled_response_id = self.active_response_id
            self.request_close(WS_CLOSE_NORMAL, reason, emit_ended=True)
            new_gen = self.generation_fence.active_generation_id
            if schedule_cleanup:
                resp_snap, stt_snap = self._pop_pending_cleanup_snapshots()
                self._schedule_detached_cleanup(
                    response_tokens=resp_snap,
                    stt_tokens=stt_snap,
                    generation_id=cancelled_gen,
                    response_id=cancelled_response_id,
                )
            cancel_ms = round((time.perf_counter() - started) * 1000.0, 3)
            return {
                "cancelled_generation_id": cancelled_gen,
                "active_generation_id": new_gen,
                "reason": reason,
                "trigger_source": resolved_source,
                "cancelled_at_stage": "draining",
                "purged_downlink_items": 0,
                "history_patch_scheduled": False,
                "cancel_propagation_ms": cancel_ms,
            }

        has_active_response = self.active_token is not None and not self.active_token.is_cancelled
        if not has_active_response and not force_fence:
            if cancel_stt_and_vad:
                if self._vad_pipeline is not None:
                    self._vad_pipeline.reset(reason)
                self._cancel_inflight_stt_tokens(reason)
                if schedule_cleanup:
                    resp_snap, stt_snap = self._pop_pending_cleanup_snapshots()
                    self._schedule_detached_cleanup(
                        response_tokens=resp_snap,
                        stt_tokens=stt_snap,
                        generation_id=self.generation_fence.active_generation_id,
                    )
            current_gen = self.generation_fence.active_generation_id
            return {
                "cancelled_generation_id": current_gen,
                "active_generation_id": current_gen,
                "reason": reason,
                "trigger_source": resolved_source,
                "cancelled_at_stage": "idle",
                "purged_downlink_items": 0,
                "history_patch_scheduled": False,
                "cancel_propagation_ms": 0.0,
            }

        stage = (
            stage_override
            if stage_override is not None
            else self._compute_cancelled_stage(prev_state)
        )
        cancelled_gen = self.generation_fence.active_generation_id
        cancelled_turn_id = self._active_response_turn_id or self.active_turn_id
        cancelled_response_id = self.active_response_id
        token = self.active_token
        gb_token = self._goodbye_token
        if cancel_stt_and_vad:
            if self._vad_pipeline is not None:
                self._vad_pipeline.reset(reason)
            self._cancel_inflight_stt_tokens(reason)

        if token is not None:
            token.cancel(reason=reason)
            self._queue_response_cleanup(token)
            self.active_token = None
            self._active_response_turn_id = None
            self.active_response_id = None
        if gb_token is not None:
            gb_token.cancel(reason=reason)
            self._queue_response_cleanup(gb_token)
            self._goodbye_token = None
        # Sync unconditional clear with owner=None before Turn N+1 starts (M25-M4).
        self.set_tts_session_active(False, owner=None)

        new_gen = self.generation_fence.advance()
        purged, purged_bytes = self.purge_stale_downlink_with_bytes()
        self.cancellations_count += 1

        history_patch_scheduled = False
        if (
            token is not None
            and token.phase2_committed
            and not token.history_patch_scheduled
        ):
            history_patch_scheduled = self.schedule_interrupted_history_patch(token=token)
            token.history_patch_scheduled = history_patch_scheduled

        if prev_state in (StreamLifecycleState.SPEAKING, StreamLifecycleState.PROCESSING):
            self.state = StreamLifecycleState.INTERRUPTING

        cancel_ms = round((time.perf_counter() - started) * 1000.0, 3)
        payload: dict[str, Any] = {
            "cancelled_generation_id": cancelled_gen,
            "active_generation_id": new_gen,
            "reason": reason,
            "trigger_source": resolved_source,
            "cancelled_at_stage": stage,
            "purged_downlink_items": purged,
            "history_patch_scheduled": history_patch_scheduled,
            "cancel_propagation_ms": cancel_ms,
        }

        if emit_event and self.state not in (StreamLifecycleState.CLOSED, StreamLifecycleState.ENDED):
            self.send_control_event(
                "response.interrupted",
                payload,
                turn_id=cancelled_turn_id,
                response_id=cancelled_response_id,
                generation_id=new_gen,
                fenced=False,
            )
            if self.state == StreamLifecycleState.INTERRUPTING:
                self.state = StreamLifecycleState.LISTENING

        if schedule_cleanup:
            resp_snap, stt_snap = self._pop_pending_cleanup_snapshots()
            self._schedule_detached_cleanup(
                response_tokens=resp_snap,
                stt_tokens=stt_snap,
                generation_id=cancelled_gen,
                response_id=cancelled_response_id,
            )

        self._bind_log_context()
        logger.info(
            "Generation fenced after cancellation",
            extra={
                "event": "ws.generation_fenced",
                "data": {
                    "cancelled_generation_id": cancelled_gen,
                    "active_generation_id": new_gen,
                    "reason": reason,
                },
            },
        )
        if purged > 0:
            logger.info(
                "Purged stale downlink items",
                extra={
                    "event": "ws.downlink_purged",
                    "data": {
                        "cancelled_generation_id": cancelled_gen,
                        "purged_items": purged,
                        "purged_bytes": purged_bytes,
                    },
                },
            )
        logger.info(
            "Streaming response cancelled",
            extra={
                "event": "ws.response_cancelled",
                "data": {
                    "reason": reason,
                    "trigger_source": resolved_source,
                    "cancelled_generation_id": cancelled_gen,
                    "active_generation_id": new_gen,
                    "purged_downlink_items": purged,
                    "cancel_propagation_ms": cancel_ms,
                },
            },
        )
        return payload

    def _dispatch_response_handoff(self, handoff: STTTranscriptHandoff) -> None:
        """Synchronously supersede any prior response and spawn the new response task (zero awaits)."""
        if self._response_coordinator is None:
            return
        if self._draining_for_close:
            logger.debug(
                "Ignored new turn handoff during goodbye drain",
                extra={
                    "event": "ws.barge_in_deduped",
                    "data": {
                        "generation_id": self.generation_fence.active_generation_id,
                        "reason": "goodbye_drain",
                    },
                },
            )
            return
        if self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
            return

        handoff_started = time.perf_counter()
        prev_gen = self.generation_fence.active_generation_id
        prev_token = self.active_token
        superseded_active = False
        if prev_token is not None and not prev_token.is_cancelled:
            superseded_active = True
            self.interrupt_active_response_nowait(
                reason="new_turn",
                trigger_source="new_turn",
                emit_event=True,
                cancel_stt_and_vad=False,
                force_fence=False,
                schedule_cleanup=True,
            )
        elif prev_token is not None:
            self._queue_response_cleanup(prev_token)
            self.active_token = None
            resp_snap, stt_snap = self._pop_pending_cleanup_snapshots()
            self._schedule_detached_cleanup(
                response_tokens=resp_snap,
                stt_tokens=stt_snap,
                generation_id=prev_token.generation_id,
            )

        response_id = self._allocate_response_id()
        # Keep advance_fence=not superseded_active:
        # - After VAD barge-in (G -> G+1), active_token is None so superseded_active=False -> G+2 (D3).
        # - On direct overlapping new_turn (G -> G+1), superseded_active=True -> single fence advance (M23 L7).
        new_token = self.begin_response_generation(
            turn_id=handoff.turn_id,
            response_id=response_id,
            advance_fence=not superseded_active,
        )
        self.state = StreamLifecycleState.PROCESSING
        logger.info(
            "Response turn handoff dispatched",
            extra={
                "event": "ws.turn_handoff_latency",
                "data": {
                    "prev_generation_id": prev_gen,
                    "new_generation_id": new_token.generation_id,
                    "handoff_ms": round((time.perf_counter() - handoff_started) * 1000.0, 3),
                    "superseded_active": superseded_active,
                },
            },
        )
        task = self._spawn_task(
            self._run_response_turn(
                handoff=handoff,
                response_id=response_id,
                token=new_token,
            ),
            name=f"ws-resp-{self.session_id}-{response_id}",
        )
        new_token.attach_task(task)

    async def _run_response_turn(
        self,
        *,
        handoff: STTTranscriptHandoff,
        response_id: str,
        token: TurnCancellationToken,
    ) -> None:
        coordinator = self._response_coordinator
        try:
            # Gap G3: Turn N+1 never awaits Turn N's remote cleanup.
            if coordinator is None or token.is_cancelled:
                return
            await coordinator.handle_transcript_handoff(
                session=self,
                handoff=handoff,
                response_id=response_id,
                token=token,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not token.is_cancelled and self.state not in (
                StreamLifecycleState.ENDED,
                StreamLifecycleState.CLOSED,
            ):
                logger.exception(
                    "Response coordinator task failed",
                    extra={
                        "event": "ws.response_task_error",
                        "data": {"response_id": response_id, "error_type": type(exc).__name__},
                    },
                )
                self._emit_error(
                    "response_internal_error",
                    f"Response processing failed ({type(exc).__name__}).",
                    recoverable=True,
                    retryable=True,
                )
        finally:
            await token.run_cleanups(per_callback_timeout=_DETACHED_PER_TOKEN_TIMEOUT_SECONDS)
            if self._goodbye_token is token:
                self._goodbye_token = None
            # Gap G9: capture ownership AFTER run_cleanups() and BEFORE detach_active_token().
            was_active = self.active_token is token
            if was_active:
                self.set_tts_session_active(False, owner=None)
                self._active_response_turn_id = None
                self.active_response_id = None
            self.detach_active_token(token)
            if (
                was_active
                and self.state in (StreamLifecycleState.PROCESSING, StreamLifecycleState.SPEAKING)
                and not token.is_cancelled
                and not self._draining_for_close
            ):
                self.state = StreamLifecycleState.LISTENING

    def _cancel_active_stt_turn(self, reason: str) -> None:
        """Synchronously cancel ONLY the active STT utterance without disturbing finalizing turns."""
        stt_tok = self._active_stt_token
        self._active_stt_session = None
        self._active_stt_turn_id = None
        self._active_stt_token = None
        self._active_vad_turn_id = None
        if stt_tok is not None:
            self._inflight_stt_tokens.discard(stt_tok)
            stt_tok.cancel(reason=reason)
            self._pending_stt_cleanup_tokens.append(stt_tok)

    def _cancel_inflight_stt_tokens(self, reason: str) -> list[TurnCancellationToken]:
        """Synchronously cancel all in-flight STT turn tokens and detach active STT handle."""
        tokens = list(self._inflight_stt_tokens)
        self._inflight_stt_tokens.clear()
        self._active_stt_session = None
        self._active_stt_turn_id = None
        self._active_stt_token = None
        self._active_vad_turn_id = None
        for stt_tok in tokens:
            stt_tok.cancel(reason=reason)
            self._pending_stt_cleanup_tokens.append(stt_tok)
        return tokens

    async def _run_pending_stt_cleanups(
        self,
        *,
        timeout_per_token: float = _DETACHED_PER_TOKEN_TIMEOUT_SECONDS,
    ) -> None:
        """Run cleanups for all synchronously cancelled STT tokens exactly once."""
        pending = list(self._pending_stt_cleanup_tokens)
        self._pending_stt_cleanup_tokens.clear()
        await self._run_stt_token_snapshot(
            pending,
            timeout_per_token=timeout_per_token,
        )

    def request_close(
        self,
        code: int = WS_CLOSE_NORMAL,
        reason: str = "server_close",
        *,
        emit_ended: bool = False,
    ) -> None:
        """Request graceful termination of this WebSocket stream from background/REST callers."""
        if self._close_requested_event.is_set() or self.state == StreamLifecycleState.CLOSED:
            return
        self._close_requested_code = code
        self._close_requested_reason = reason
        if emit_ended and self.state != StreamLifecycleState.ENDED:
            self.state = StreamLifecycleState.ENDED
            if self._vad_pipeline is not None:
                self._vad_pipeline.reset(reason)
            self._cancel_inflight_stt_tokens(reason)
            token = self.active_token
            if token is not None:
                token.cancel(reason=reason)
                self._queue_response_cleanup(token)
                self.active_token = None
                self._active_response_turn_id = None
                self.active_response_id = None
            gb_token = self._goodbye_token
            if gb_token is not None:
                gb_token.cancel(reason=reason)
                self._queue_response_cleanup(gb_token)
                self._goodbye_token = None
            self.set_tts_session_active(False, owner=None)
            self.generation_fence.advance()
            self.purge_stale_downlink_with_bytes()
            self.send_control_event(
                "session.ended",
                {"reason": reason, "total_turns": self.turns_seen},
            )
        self._close_requested_event.set()

    async def cancel_active_response(
        self,
        *,
        reason: str = "user_stop",
        trigger_source: Optional[str] = None,
        emit_event: bool = True,
        stage_override: Optional[str] = None,
        cancel_stt_and_vad: bool = True,
        wait_cleanup: bool = True,
    ) -> dict[str, Any]:
        """Cancel active tasks, bump generation fence, purge stale audio, and notify client."""
        payload = self.interrupt_active_response_nowait(
            reason=reason,
            trigger_source=trigger_source,
            emit_event=emit_event,
            stage_override=stage_override,
            cancel_stt_and_vad=cancel_stt_and_vad,
            force_fence=True,
            schedule_cleanup=not wait_cleanup,
        )
        if wait_cleanup:
            await self._run_pending_response_cleanups(
                timeout_per_token=_DETACHED_PER_TOKEN_TIMEOUT_SECONDS
            )
            await self._run_pending_stt_cleanups()
        return payload

    def send_control_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        turn_id: Optional[str] = None,
        response_id: Optional[str] = None,
        generation_id: Optional[int] = None,
        fenced: bool = False,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> bool:
        """Build and enqueue a v2.0 JSON control event onto the bounded downlink queue."""
        env_gen = (
            self.generation_fence.active_generation_id
            if generation_id is None
            else generation_id
        )
        raw = build_json_envelope(
            event_type=event_type,
            session_id=self.session_id,
            turn_id=turn_id,
            response_id=response_id,
            generation_id=env_gen,
            seq=self._next_json_seq(),
            ts_ms=self.relative_ts_ms(),
            payload=payload,
            max_bytes=self.max_json_message_bytes,
        )
        fence_gen = env_gen if fenced else None
        enqueued = self.downlink_queue.enqueue(
            DownlinkItem(
                generation_id=fence_gen,
                is_binary=False,
                data=raw,
                cancel_token=cancel_token,
            ),
            self.generation_fence,
        )
        if enqueued:
            self._downlink_idle.clear()
        elif (cancel_token is not None and cancel_token.is_cancelled) or (
            fence_gen is not None and not self.generation_fence.allows(fence_gen)
        ):
            logger.debug(
                "Dropped stale JSON control frame at enqueue",
                extra={
                    "event": "ws.stale_frame_dropped",
                    "data": {
                        "frame_kind": "json",
                        "dropped_generation_id": fence_gen if fence_gen is not None else env_gen,
                        "active_generation_id": self.generation_fence.active_generation_id,
                        "drop_site": "enqueue",
                    },
                },
            )
        return enqueued

    def send_audio_chunk(
        self,
        *,
        codec: int,
        payload: bytes,
        generation_id: int,
        flags: int = 0x00,
        cancel_token: Optional[TurnCancellationToken] = None,
    ) -> bool:
        """Pack and enqueue a generation-fenced downlink binary audio chunk."""
        if cancel_token is not None and cancel_token.is_cancelled:
            self.downlink_queue.stale_dropped_count += 1
            logger.debug(
                "Dropped stale audio frame before sequencing",
                extra={
                    "event": "ws.stale_frame_dropped",
                    "data": {
                        "frame_kind": "audio",
                        "dropped_generation_id": generation_id,
                        "active_generation_id": self.generation_fence.active_generation_id,
                        "drop_site": "send_audio_chunk",
                    },
                },
            )
            return False
        if not self.generation_fence.allows(generation_id):
            self.downlink_queue.stale_dropped_count += 1
            logger.debug(
                "Dropped stale audio frame before sequencing",
                extra={
                    "event": "ws.stale_frame_dropped",
                    "data": {
                        "frame_kind": "audio",
                        "dropped_generation_id": generation_id,
                        "active_generation_id": self.generation_fence.active_generation_id,
                        "drop_site": "send_audio_chunk",
                    },
                },
            )
            return False
        raw = pack_binary_frame(
            frame_type=0x02,
            codec=codec,
            generation_id=generation_id,
            seq=self._next_audio_seq(),
            ts_ms=self.relative_ts_ms(),
            payload=payload,
            flags=flags,
            max_payload_bytes=self.max_binary_payload_bytes,
        )
        enqueued = self.downlink_queue.enqueue(
            DownlinkItem(
                generation_id=generation_id,
                is_binary=True,
                data=raw,
                cancel_token=cancel_token,
            ),
            self.generation_fence,
        )
        if enqueued:
            self._downlink_idle.clear()
        return enqueued

    async def send_audio_chunk_paced(
        self,
        *,
        codec: int,
        payload: bytes,
        generation_id: int,
        flags: int = 0x00,
        cancel_token: Optional[TurnCancellationToken] = None,
        timeout_seconds: Optional[float] = None,
    ) -> tuple[bool, str]:
        """Validate, cooperatively wait for control-safe headroom, then pack & enqueue audio.

        Allocates `_downlink_audio_seq` strictly AFTER space is confirmed so cancellations
        and timeouts never introduce phantom sequence gaps (`M24-M4`).
        """
        # Validate header fields, payload bounds, and PCM alignment BEFORE waiting.
        validate_binary_frame_fields(
            frame_type=0x02,
            codec=codec,
            generation_id=generation_id,
            seq=1,
            ts_ms=0,
            payload=payload,
            flags=flags,
            max_payload_bytes=self.max_binary_payload_bytes,
        )
        # Snapshot immutable bytes pre-wait so caller mutation of bytearray/memoryview
        # cannot invalidate the frame after `_next_audio_seq()` is allocated (M31-G2-L2).
        payload_bytes = payload if type(payload) is bytes else bytes(payload)
        wait_timeout = (
            self._tts_backpressure_timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )
        ok, reason = await self.downlink_queue.wait_for_space(
            fence=self.generation_fence,
            generation_id=generation_id,
            cancel_token=cancel_token,
            close_event=self._close_requested_event,
            timeout_seconds=wait_timeout,
        )
        if not ok:
            return False, reason
        if self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
            return False, "session_closed"
        if cancel_token is not None and cancel_token.is_cancelled:
            self.downlink_queue.stale_dropped_count += 1
            logger.debug(
                "Dropped stale audio frame before sequencing",
                extra={
                    "event": "ws.stale_frame_dropped",
                    "data": {
                        "frame_kind": "audio",
                        "dropped_generation_id": generation_id,
                        "active_generation_id": self.generation_fence.active_generation_id,
                        "drop_site": "send_audio_chunk_paced",
                    },
                },
            )
            return False, "cancelled"
        if not self.generation_fence.allows(generation_id):
            self.downlink_queue.stale_dropped_count += 1
            logger.debug(
                "Dropped stale audio frame before sequencing",
                extra={
                    "event": "ws.stale_frame_dropped",
                    "data": {
                        "frame_kind": "audio",
                        "dropped_generation_id": generation_id,
                        "active_generation_id": self.generation_fence.active_generation_id,
                        "drop_site": "send_audio_chunk_paced",
                    },
                },
            )
            return False, "stale_generation"

        raw = pack_binary_frame(
            frame_type=0x02,
            codec=codec,
            generation_id=generation_id,
            seq=self._next_audio_seq(),
            ts_ms=self.relative_ts_ms(),
            payload=payload_bytes,
            flags=flags,
            max_payload_bytes=self.max_binary_payload_bytes,
        )
        enqueued = self.downlink_queue.enqueue(
            DownlinkItem(
                generation_id=generation_id,
                is_binary=True,
                data=raw,
                cancel_token=cancel_token,
            ),
            self.generation_fence,
        )
        if enqueued:
            self._downlink_idle.clear()
            return True, "ok"
        return False, "downlink_enqueue_rejected"

    def _emit_error(self, code: str, message: str, *, recoverable: bool, retryable: bool) -> None:
        self.send_control_event(
            "session.error",
            {
                "code": code,
                "message": message,
                "recoverable": recoverable,
                "retryable": retryable,
            },
        )

    async def handle_binary_message(self, raw_bytes: bytes) -> Optional[int]:
        """Validate and ingest one uplink binary audio frame.

        Returns an optional fatal WS close code (`1008`/`1009`), or `None` to remain open.
        """
        self._bind_log_context()
        self.heartbeat.touch()

        if len(raw_bytes) > HEADER_SIZE + self.max_binary_payload_bytes:
            self._emit_error(
                "payload_too_large",
                f"Binary frame exceeds maximum payload size of {self.max_binary_payload_bytes} bytes.",
                recoverable=False,
                retryable=False,
            )
            return WS_CLOSE_MESSAGE_TOO_BIG

        try:
            frame = unpack_binary_frame(
                raw_bytes, max_payload_bytes=self.max_binary_payload_bytes
            )
        except ProtocolValidationError as exc:
            logger.warning(
                "Rejected invalid binary audio frame",
                extra={"event": "ws.invalid_binary_frame", "data": {"code": exc.code}},
            )
            if exc.code == "unsupported_version":
                self._emit_error(exc.code, exc.message, recoverable=False, retryable=False)
                return WS_CLOSE_POLICY_VIOLATION
            if exc.code == "payload_too_large":
                self._emit_error(exc.code, exc.message, recoverable=False, retryable=False)
                return WS_CLOSE_MESSAGE_TOO_BIG
            self._emit_error(exc.code, exc.message, recoverable=True, retryable=True)
            return None

        if frame.frame_type != FRAME_UPLINK:
            self._emit_error(
                "invalid_frame_type",
                "Client binary frames must use AUDIO_UPLINK (0x01).",
                recoverable=True,
                retryable=False,
            )
            return None

        if not self.uplink_seq.observe(frame.seq):
            logger.warning(
                "Dropped duplicate or out-of-order uplink audio frame",
                extra={
                    "event": "ws.out_of_order_frame",
                    "data": {
                        "seq": frame.seq,
                        "expected_seq": self.uplink_seq.expected_seq,
                        "out_of_order_total": self.uplink_seq.out_of_order_count,
                    },
                },
            )
            return None

        if self.uplink_seq.last_gap_size > 0:
            logger.warning(
                "Detected uplink audio sequence gap",
                extra={
                    "event": "ws.sequence_gap",
                    "data": {
                        "seq": frame.seq,
                        "gap_size": self.uplink_seq.last_gap_size,
                        "dropped_total": self.uplink_seq.dropped_count,
                    },
                },
            )

        self._last_uplink_codec = frame.codec
        accepted, dropped_oldest = self.uplink_queue.push_uplink(frame)
        if dropped_oldest or not accepted:
            logger.warning(
                "Uplink audio queue backpressure triggered",
                extra={
                    "event": "ws.uplink_backpressure",
                    "data": {
                        "accepted": accepted,
                        "dropped_oldest": dropped_oldest,
                        "dropped_total": self.uplink_queue.dropped_backpressure_count,
                    },
                },
            )

        self.uplink_frames_received += 1
        self.uplink_bytes_received += len(frame.payload)
        return None

    async def handle_text_message(self, raw_text: str) -> Optional[int]:
        """Validate and dispatch one JSON control envelope.

        Returns an optional WS close code, or `None` to remain open.
        """
        self._bind_log_context()
        self.heartbeat.touch()

        try:
            env = validate_json_envelope(raw_text, max_bytes=self.max_json_message_bytes)
        except ProtocolValidationError as exc:
            logger.warning(
                "Rejected invalid JSON control envelope",
                extra={"event": "ws.invalid_json_frame", "data": {"code": exc.code}},
            )
            if exc.code == "json_too_large":
                self._emit_error(exc.code, exc.message, recoverable=False, retryable=False)
                return WS_CLOSE_MESSAGE_TOO_BIG
            if exc.code == "unsupported_version":
                self._emit_error(exc.code, exc.message, recoverable=False, retryable=False)
                return WS_CLOSE_POLICY_VIOLATION
            self._emit_error(exc.code, exc.message, recoverable=True, retryable=True)
            return None

        if env["session_id"] != self.session_id:
            self._emit_error(
                "session_mismatch",
                "Control envelope session_id does not match stream path.",
                recoverable=False,
                retryable=False,
            )
            return WS_CLOSE_POLICY_VIOLATION

        event_type = env["type"]
        payload = env["payload"]

        if event_type == "session.start":
            return await self._handle_session_start(payload)
        if event_type == "session.config":
            return await self._handle_session_config(payload)
        if event_type == "audio.input.end":
            active_tid = self._active_stt_turn_id or self._active_vad_turn_id
            if active_tid is not None:
                self.mark_turn_counted(active_tid)
            elif self._response_coordinator is None:
                self.turns_seen += 1
            if self._stt_route is not None or self._vad_pipeline is not None:
                self.uplink_queue.push_uplink(
                    BinaryAudioFrame(
                        version=PROTOCOL_VERSION,
                        frame_type=FRAME_UPLINK,
                        codec=self._last_uplink_codec,
                        flags=FLAG_EOS,
                        generation_id=0,
                        seq=0,
                        ts_ms=self.relative_ts_ms(),
                        payload=b"",
                    )
                )
            logger.info(
                "Audio input endpoint received",
                extra={
                    "event": "ws.audio_input_end",
                    "data": {
                        "reason": str(payload.get("reason") or "manual_stop"),
                        "turns_seen": self.turns_seen,
                    },
                },
            )
            return None
        if event_type == "response.cancel":
            target_gen = payload.get("target_generation_id")
            if target_gen is not None and (
                not isinstance(target_gen, int)
                or isinstance(target_gen, bool)
                or target_gen < 0
            ):
                self._emit_error(
                    "invalid_payload",
                    "response.cancel.target_generation_id must be a non-negative integer.",
                    recoverable=True,
                    retryable=False,
                )
                return None
            raw_reason = payload.get("reason")
            if raw_reason is None:
                reason = "user_stop"
            elif not isinstance(raw_reason, str) or raw_reason not in _VALID_CANCEL_REASONS:
                self._emit_error(
                    "invalid_payload",
                    "response.cancel.reason must be user_stop, barge_in, otp_submit, or new_turn.",
                    recoverable=True,
                    retryable=False,
                )
                return None
            else:
                reason = raw_reason
            if not self.cancel_rate_limiter.allow():
                logger.warning(
                    "Ignored excess response.cancel request",
                    extra={"event": "ws.cancel_rate_limited"},
                )
                self._emit_error(
                    "cancel_rate_limited",
                    "Too many cancellation requests; please slow down.",
                    recoverable=True,
                    retryable=True,
                )
                return None
            if (
                target_gen is not None
                and target_gen > 0
                and target_gen < self.generation_fence.active_generation_id
            ):
                logger.info(
                    "Ignored stale response.cancel request",
                    extra={
                        "event": "ws.stale_cancel_ignored",
                        "data": {
                            "target_generation_id": target_gen,
                            "active_generation_id": self.generation_fence.active_generation_id,
                        },
                    },
                )
                return None
            await self.cancel_active_response(
                reason=reason,
                trigger_source="client_cancel",
                emit_event=True,
                wait_cleanup=False,
            )
            return None
        if event_type == "metrics.playback_ack":
            ack_event = payload.get("event")
            if ack_event not in _VALID_PLAYBACK_ACK_EVENTS:
                self._emit_error(
                    "invalid_payload",
                    "metrics.playback_ack.event must be first_audio_played, playback_stopped, or playback_ended.",
                    recoverable=True,
                    retryable=False,
                )
                return None
            logger.info(
                "Client playback ack received",
                extra={
                    "event": "ws.playback_ack",
                    "data": {
                        "ack_event": ack_event,
                        "ack_generation_id": payload.get("generation_id"),
                        "client_ts_ms": payload.get("client_ts_ms"),
                    },
                },
            )
            return None
        if event_type == "ping":
            self.send_control_event(
                "pong",
                {
                    "client_ts_ms": payload.get("client_ts_ms"),
                    "server_ts_ms": self.relative_ts_ms(),
                },
            )
            return None
        if event_type == "pong":
            client_ts = payload.get("client_ts_ms")
            if isinstance(client_ts, int) and not isinstance(client_ts, bool):
                self.heartbeat.record_pong(client_ts, self.relative_ts_ms())
            return None
        if event_type == "session.end":
            end_reason = str(payload.get("reason") or "user_hangup")
            self.state = StreamLifecycleState.ENDED
            if self._vad_pipeline is not None:
                self._vad_pipeline.reset(end_reason)
            self._cancel_inflight_stt_tokens(end_reason)
            token = self.active_token
            if token is not None:
                token.cancel(reason=end_reason)
                self._queue_response_cleanup(token)
                self.active_token = None
                self._active_response_turn_id = None
                self.active_response_id = None
            gb_token = self._goodbye_token
            if gb_token is not None:
                gb_token.cancel(reason=end_reason)
                self._queue_response_cleanup(gb_token)
                self._goodbye_token = None
            self.set_tts_session_active(False, owner=None)
            self.generation_fence.advance()
            self.purge_stale_downlink_with_bytes()
            self.send_control_event(
                "session.ended",
                {
                    "reason": end_reason,
                    "total_turns": self.turns_seen,
                },
            )
            return WS_CLOSE_NORMAL

        self._emit_error(
            "unsupported_event_type",
            f"Unsupported control event type: '{event_type}'.",
            recoverable=True,
            retryable=False,
        )
        return None

    def _validate_stt_route(
        self,
        payload: dict[str, Any],
        *,
        is_start: bool,
    ) -> tuple[bool, bool, Optional[STTRouteDecision]]:
        """Validate optional stt_provider / stt_mode without mutating `self._stt_route`.

        Returns `(ok, should_update, decision)`.
        """
        if self._stt_router is None:
            return True, False, None

        raw_provider = payload.get("stt_provider")
        raw_mode = payload.get("stt_mode")
        explicit = raw_provider is not None or raw_mode is not None

        if raw_provider is not None and (not isinstance(raw_provider, str) or not raw_provider.strip()):
            self._emit_error(
                "invalid_stt_provider",
                "stt_provider must be a non-empty string.",
                recoverable=True,
                retryable=False,
            )
            return False, False, None
        if raw_mode is not None and (not isinstance(raw_mode, str) or not raw_mode.strip()):
            self._emit_error(
                "invalid_stt_mode",
                "stt_mode must be 'auto', 'streaming', or 'batch'.",
                recoverable=True,
                retryable=False,
            )
            return False, False, None

        if not is_start and not explicit:
            return True, False, self._stt_route

        try:
            decision = self._stt_router.resolve(
                requested_provider=raw_provider,
                requested_mode=raw_mode,  # type: ignore[arg-type]
            )
        except ProviderCircuitOpenError as exc:
            self._emit_error(
                exc.code,
                exc.message,
                recoverable=True,
                retryable=False,
            )
            return False, False, None
        except (STTCapabilityError, STTConfigurationError) as exc:
            if explicit or not is_start:
                self._emit_error(
                    exc.code,
                    exc.message,
                    recoverable=True,
                    retryable=False,
                )
                return False, False, None
            # Keyless dev/CI default startup: keep WS usable with honest stt_provider="none"
            return True, True, None

        return True, True, decision

    def _resolve_stt_route(
        self,
        payload: dict[str, Any],
        *,
        is_start: bool,
    ) -> bool:
        """Resolve optional stt_provider / stt_mode through `STTProviderRouter`."""
        ok, should_update, decision = self._validate_stt_route(payload, is_start=is_start)
        if not ok:
            return False
        if should_update:
            self._stt_route = decision
        return True

    def _validate_tts_route(
        self,
        payload: dict[str, Any],
        *,
        is_start: bool,
    ) -> tuple[bool, bool, Optional[TTSRouteDecision]]:
        """Validate optional tts_provider / tts_voice_id / tts_codec without mutating state."""
        raw_provider = payload.get("tts_provider")
        raw_voice_id = payload.get("tts_voice_id")
        raw_codec = payload.get("tts_codec")
        explicit = (
            raw_provider is not None
            or raw_voice_id is not None
            or raw_codec is not None
        )

        # Always validate voice_id format to reject injection payloads even if TTS disabled.
        if raw_voice_id is not None:
            try:
                validate_voice_id(raw_voice_id)
            except TTSVoiceValidationError as exc:
                self._emit_error(
                    exc.code,
                    exc.message,
                    recoverable=True,
                    retryable=False,
                )
                return False, False, None

        if raw_provider is not None and (
            not isinstance(raw_provider, str) or not raw_provider.strip()
        ):
            self._emit_error(
                "invalid_tts_provider",
                "tts_provider must be a non-empty string.",
                recoverable=True,
                retryable=False,
            )
            return False, False, None

        if raw_codec is not None and (
            not isinstance(raw_codec, str) or not raw_codec.strip()
        ):
            self._emit_error(
                "invalid_tts_codec",
                "tts_codec must be a non-empty string.",
                recoverable=True,
                retryable=False,
            )
            return False, False, None

        if self._tts_router is None:
            if explicit:
                self._emit_error(
                    "tts_disabled",
                    "Streaming TTS is not enabled on this server.",
                    recoverable=True,
                    retryable=False,
                )
                return False, False, None
            return True, False, None

        if not is_start and not explicit:
            return True, False, self._tts_route

        # Preserve existing session voice/codec/provider when partially overriding in session.config.
        eff_provider = raw_provider
        eff_codec = raw_codec
        eff_voice_id = raw_voice_id
        if not is_start and self._tts_route is not None:
            if eff_provider is None:
                eff_provider = self._tts_route.provider_name
            if eff_codec is None:
                eff_codec = self._tts_route.codec_name
            if (
                eff_voice_id is None
                and eff_provider is not None
                and eff_provider.strip().lower() == self._tts_route.provider_name
            ):
                eff_voice_id = self._tts_route.voice_id

        try:
            decision = self._tts_router.resolve(
                requested_provider=eff_provider,
                requested_codec=eff_codec,
                requested_voice_id=eff_voice_id,
            )
        except ProviderCircuitOpenError as exc:
            self._emit_error(
                exc.code,
                exc.message,
                recoverable=True,
                retryable=False,
            )
            return False, False, None
        except (TTSVoiceValidationError, TTSCapabilityError, TTSConfigurationError) as exc:
            if explicit or not is_start or exc.code != "tts_not_configured":
                self._emit_error(
                    exc.code,
                    exc.message,
                    recoverable=True,
                    retryable=False,
                )
                return False, False, None
            # Keyless dev/CI startup degrades cleanly to tts_provider="none", tts_streaming=False.
            return True, True, None

        return True, True, decision

    def _resolve_tts_route(
        self,
        payload: dict[str, Any],
        *,
        is_start: bool,
    ) -> bool:
        ok, should_update, decision = self._validate_tts_route(payload, is_start=is_start)
        if not ok:
            return False
        if should_update:
            self._tts_route = decision
        return True

    def _effective_llm_router(self) -> Optional[LLMProviderRouter]:
        if (
            self._response_coordinator is not None
            and getattr(self._response_coordinator, "_llm_router", None) is None
        ):
            return None
        if self._llm_router is not None:
            return self._llm_router
        if self._response_coordinator is not None:
            return getattr(self._response_coordinator, "_llm_router", None)
        return None

    def _validate_llm_route(
        self,
        payload: dict[str, Any],
        *,
        is_start: bool,
    ) -> tuple[bool, bool, Optional[LLMRouteDecision]]:
        """Validate optional llm_provider through `LLMProviderRouter` without mutating state."""
        raw_provider = payload.get("llm_provider")
        explicit = raw_provider is not None
        if raw_provider is not None and (
            not isinstance(raw_provider, str) or not raw_provider.strip()
        ):
            self._emit_error(
                "invalid_llm_provider",
                "llm_provider must be a non-empty string.",
                recoverable=True,
                retryable=False,
            )
            return False, False, None

        llm_router = self._effective_llm_router()
        if llm_router is None:
            if explicit:
                self._emit_error(
                    "llm_disabled",
                    "Streaming LLM router is not enabled on this server.",
                    recoverable=True,
                    retryable=False,
                )
                return False, False, None
            return True, False, None

        if not is_start and not explicit:
            return True, False, self._llm_route

        try:
            decision = llm_router.resolve(requested_provider=raw_provider)
        except ProviderCircuitOpenError as exc:
            self._emit_error(
                exc.code,
                exc.message,
                recoverable=True,
                retryable=False,
            )
            return False, False, None
        except LLMConfigurationError as exc:
            if explicit or not is_start or exc.code != "llm_not_configured":
                self._emit_error(
                    exc.code,
                    exc.message,
                    recoverable=True,
                    retryable=False,
                )
                return False, False, None
            # Keyless dev/CI startup degrades cleanly to llm_provider="none".
            return True, True, None

        return True, True, decision

    async def _handle_session_start(self, payload: dict[str, Any]) -> Optional[int]:
        req_mode = payload.get("response_mode")
        if req_mode is not None:
            if req_mode not in _VALID_RESPONSE_MODES:
                self._emit_error(
                    "invalid_response_mode",
                    "response_mode must be 'llm_stream' or 'deterministic'.",
                    recoverable=True,
                    retryable=False,
                )
                return None

        audio_cfg = payload.get("audio")
        if audio_cfg is not None:
            if not isinstance(audio_cfg, dict):
                self._emit_error(
                    "invalid_audio_config",
                    "payload.audio must be an object.",
                    recoverable=True,
                    retryable=False,
                )
                return None
            sr = audio_cfg.get("sample_rate", 16000)
            ch = audio_cfg.get("channels", 1)
            enc = audio_cfg.get("encoding", "pcm_s16le")
            if sr != 16000 or ch != 1 or enc != "pcm_s16le":
                self._emit_error(
                    "unsupported_audio_format",
                    "Uplink audio must be 16000 Hz mono pcm_s16le.",
                    recoverable=True,
                    retryable=False,
                )
                return None

        stt_ok, stt_upd, stt_dec = self._validate_stt_route(payload, is_start=True)
        if not stt_ok:
            return None
        tts_ok, tts_upd, tts_dec = self._validate_tts_route(payload, is_start=True)
        if not tts_ok:
            return None
        llm_ok, llm_upd, llm_dec = self._validate_llm_route(payload, is_start=True)
        if not llm_ok:
            return None

        if req_mode is not None:
            self.response_mode = req_mode
        if stt_upd:
            self._stt_route = stt_dec
        if tts_upd:
            self._tts_route = tts_dec
        if llm_upd:
            self._llm_route = llm_dec

        try:
            session_state = await self.session_store.get_session(self.session_id)
        except SessionStoreError:
            self._emit_error(
                "session_store_unavailable",
                "Session store unavailable.",
                recoverable=False,
                retryable=True,
            )
            return WS_CLOSE_INTERNAL_ERROR

        if session_state is None or session_state.status != "active":
            self._emit_error(
                "session_not_found",
                "Session not found or expired.",
                recoverable=False,
                retryable=False,
            )
            return WS_CLOSE_SESSION_NOT_FOUND

        # Monotonically seed response ID counter past prior history on WS reconnect (M25-G3-L2).
        max_hist_resp = 0
        for turn in session_state.conversation_history:
            if turn.response_id:
                match = _RESP_ID_NUM_RE.match(turn.response_id)
                if match:
                    num = int(match.group(1))
                    if num > max_hist_resp:
                        max_hist_resp = num
        self._response_counter = max(
            self._response_counter,
            session_state.turn_count,
            max_hist_resp,
        )

        route = self._stt_route
        stt_provider = route.provider_name if route is not None else "none"
        stt_mode = route.effective_mode if route is not None else "none"
        stt_streaming = bool(
            route is not None
            and route.effective_mode == "streaming"
            and route.capabilities.supports_streaming_input
        )
        stt_fallback_used = route.fallback_used if route is not None else False

        llm_route = self._llm_route
        coord_llm_enabled = bool(
            getattr(
                getattr(self._response_coordinator, "_settings", None),
                "streaming_llm_enabled",
                True,
            )
        )
        llm_streaming = bool(
            self._response_coordinator is not None
            and (
                self._response_coordinator.is_llm_streaming_ready
                or (
                    llm_route is not None
                    and llm_route.provider.is_configured
                    and coord_llm_enabled
                )
            )
        )
        llm_provider = (
            llm_route.provider_name
            if llm_streaming and llm_route is not None
            else (
                self._response_coordinator.default_llm_provider_name
                if llm_streaming and self._response_coordinator is not None
                else "none"
            )
        )
        llm_model = (
            llm_route.provider.model_name
            if llm_route is not None and llm_streaming
            else (
                self._response_coordinator.model_name
                if self._response_coordinator is not None and llm_streaming
                else None
            )
        )

        # Honest capability advertisement: gate tts_streaming on coordinator presence (M24-H1).
        tts_route = self._tts_route
        tts_streaming = bool(
            self._response_coordinator is not None
            and tts_route is not None
            and tts_route.capabilities.supports_streaming_output
        )

        self.state = StreamLifecycleState.READY
        # Honest capabilities: streaming=true only when a real streaming provider is active.
        self.send_control_event(
            "session.ready",
            {
                "active_generation_id": self.generation_fence.active_generation_id,
                "state_version": session_state.state_version,
                "stt_provider": stt_provider,
                "stt_streaming": stt_streaming,
                "stt_mode": stt_mode,
                "stt_fallback_used": stt_fallback_used,
                "llm_provider": llm_provider,
                "llm_streaming": llm_streaming,
                "llm_model": llm_model,
                "tts_provider": tts_route.provider_name if tts_streaming and tts_route else "none",
                "tts_streaming": tts_streaming,
                "tts_codec": tts_route.codec_name if tts_streaming and tts_route else None,
                "tts_sample_rate": tts_route.sample_rate if tts_streaming and tts_route else None,
                "tts_voice_id": tts_route.voice_id if tts_streaming and tts_route else None,
                "tts_alignment_supported": bool(
                    tts_streaming and tts_route and tts_route.capabilities.supports_alignment
                ),
                "response_mode": self.response_mode,
                "vad_enabled": self._vad_pipeline is not None,
                "barge_in_enabled": self.effective_barge_in_enabled,
                "max_binary_bytes": self.max_binary_payload_bytes,
                "max_json_bytes": self.max_json_message_bytes,
                "extensions": [],
            },
        )
        self.state = StreamLifecycleState.LISTENING
        logger.info(
            "Streaming session ready",
            extra={
                "event": "ws.session_ready",
                "data": {
                    "state_version": session_state.state_version,
                    "response_mode": self.response_mode,
                    "stt_provider": stt_provider,
                    "stt_mode": stt_mode,
                    "stt_streaming": stt_streaming,
                    "llm_provider": llm_provider,
                    "llm_streaming": llm_streaming,
                    "tts_provider": tts_route.provider_name if tts_streaming and tts_route else "none",
                    "tts_streaming": tts_streaming,
                    "vad_enabled": self._vad_pipeline is not None,
                    "barge_in_enabled": self.effective_barge_in_enabled,
                },
            },
        )
        return None

    async def _handle_session_config(self, payload: dict[str, Any]) -> Optional[int]:
        # Step A: Validate response_mode without mutating state.
        req_mode = payload.get("response_mode")
        if req_mode is not None and req_mode not in _VALID_RESPONSE_MODES:
            self._emit_error(
                "invalid_response_mode",
                "response_mode must be 'llm_stream' or 'deterministic'.",
                recoverable=True,
                retryable=False,
            )
            return None

        # Step B: Validate VAD overrides and barge_in_enabled without mutating state (D6 / G10).
        new_vad_cfg: Optional[EndpointingConfig] = None
        barge_in_override_update: Optional[bool] = None
        vad_overrides = payload.get("vad")
        if vad_overrides is not None:
            if not isinstance(vad_overrides, dict):
                self._emit_error(
                    "invalid_vad_config",
                    "payload.vad must be an object.",
                    recoverable=True,
                    retryable=False,
                )
                return None
            if self._vad_pipeline is None:
                self._emit_error(
                    "vad_disabled",
                    "Local VAD is not enabled on this server.",
                    recoverable=True,
                    retryable=False,
                )
                return None
            vad_copy = dict(vad_overrides)
            if "barge_in_enabled" in vad_copy:
                raw_bi = vad_copy.pop("barge_in_enabled")
                if not isinstance(raw_bi, bool):
                    self._emit_error(
                        "invalid_vad_config",
                        "vad.barge_in_enabled must be a boolean.",
                        recoverable=True,
                        retryable=False,
                    )
                    return None
                if raw_bi is True and not self._barge_in_config.enabled:
                    self._emit_error(
                        "barge_in_disabled",
                        "Server-side barge-in is disabled.",
                        recoverable=True,
                        retryable=False,
                    )
                    return None
                barge_in_override_update = raw_bi
            if vad_copy:
                try:
                    new_vad_cfg = self._vad_pipeline.config.with_overrides(vad_copy)
                except ValueError as exc:
                    self._emit_error(
                        "invalid_vad_config",
                        str(exc),
                        recoverable=True,
                        retryable=False,
                    )
                    return None

        # Step C: Validate optional STT, TTS, and LLM routes without mutating state.
        prev_route = self._stt_route
        ok, should_update_route, new_route = self._validate_stt_route(payload, is_start=False)
        if not ok:
            return None

        tts_ok, should_update_tts, new_tts_route = self._validate_tts_route(
            payload, is_start=False
        )
        if not tts_ok:
            return None

        llm_ok, should_update_llm, new_llm_route = self._validate_llm_route(
            payload, is_start=False
        )
        if not llm_ok:
            return None

        # Step D: Commit all validated changes atomically.
        if req_mode is not None:
            self.response_mode = req_mode
        if barge_in_override_update is not None:
            self._session_barge_in_override = barge_in_override_update
            if barge_in_override_update is False:
                self._barge_in_gate.reset("barge_in_disabled")
        vad_changed = False
        if new_vad_cfg is not None and self._vad_pipeline is not None:
            self._vad_pipeline.update_config(new_vad_cfg)
            self._barge_in_gate.update_neg_threshold(new_vad_cfg.neg_threshold)
            vad_changed = True
        if should_update_route:
            self._stt_route = new_route
        if should_update_tts:
            self._tts_route = new_tts_route
        if should_update_llm:
            self._llm_route = new_llm_route
        route_changed = self._stt_route != prev_route
        if route_changed and self._vad_pipeline is not None and not vad_changed:
            self._vad_pipeline.reset("config_changed")
        if (route_changed or vad_changed) and self._inflight_stt_tokens:
            self._cancel_inflight_stt_tokens("config_changed")
            await self._run_pending_stt_cleanups()
        elif (route_changed or vad_changed):
            self._active_vad_turn_id = None
        logger.info(
            "Streaming session config updated",
            extra={
                "event": "ws.session_config",
                "data": {
                    "response_mode": self.response_mode,
                    "stt_provider": self._stt_route.provider_name if self._stt_route else "none",
                    "stt_mode": self._stt_route.effective_mode if self._stt_route else "none",
                    "llm_provider": self._llm_route.provider_name if self._llm_route else "none",
                    "tts_provider": self._tts_route.provider_name if self._tts_route else "none",
                    "tts_codec": self._tts_route.codec_name if self._tts_route else None,
                    "vad_enabled": self._vad_pipeline is not None,
                    "barge_in_enabled": self.effective_barge_in_enabled,
                    "vad_changed": vad_changed,
                },
            },
        )
        return None

    def _spawn_task(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def spawn_tracked_task(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        """Register a coordinator- or session-owned background task for tracked cleanup."""
        return self._spawn_task(coro, name=name)

    def start_background_tasks(self) -> None:
        """Start tracked downlink sender, heartbeat watchdog, and optional uplink STT consumer."""
        self._spawn_task(self._downlink_sender_loop(), name=f"ws-down-{self.session_id}")
        self._spawn_task(self._heartbeat_watchdog_loop(), name=f"ws-hb-{self.session_id}")
        if self.start_uplink_consumer:
            self._spawn_task(
                self._uplink_audio_consumer_loop(),
                name=f"ws-up-{self.session_id}",
            )

    async def _downlink_sender_loop(self) -> None:
        self._bind_log_context()
        while True:
            item = await self.downlink_queue.pop()
            self._downlink_sending = True
            try:
                # Final fence + cancel-token check immediately prior to wire write
                if item.cancel_token is not None and item.cancel_token.is_cancelled:
                    self.downlink_queue.stale_dropped_count += 1
                    logger.debug(
                        "Dropped stale frame before wire write",
                        extra={
                            "event": "ws.stale_frame_dropped",
                            "data": {
                                "frame_kind": "audio" if item.is_binary else "json",
                                "dropped_generation_id": item.generation_id,
                                "active_generation_id": self.generation_fence.active_generation_id,
                                "drop_site": "downlink_sender_loop",
                            },
                        },
                    )
                    continue
                if item.generation_id is not None and not self.generation_fence.allows(
                    item.generation_id
                ):
                    self.downlink_queue.stale_dropped_count += 1
                    logger.debug(
                        "Dropped stale frame before wire write",
                        extra={
                            "event": "ws.stale_frame_dropped",
                            "data": {
                                "frame_kind": "audio" if item.is_binary else "json",
                                "dropped_generation_id": item.generation_id,
                                "active_generation_id": self.generation_fence.active_generation_id,
                                "drop_site": "downlink_sender_loop",
                            },
                        },
                    )
                    continue
                if item.is_binary:
                    await self.websocket.send_bytes(bytes(item.data))
                else:
                    await self.websocket.send_text(str(item.data))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.request_close(WS_CLOSE_NORMAL, "downlink_send_error")
                logger.warning(
                    "Downlink send stopped due to closed or failed socket",
                    extra={
                        "event": "ws.downlink_send_stopped",
                        "data": {"error_type": type(exc).__name__},
                    },
                )
                return
            finally:
                self._downlink_sending = False
                if self.downlink_queue.size == 0:
                    self._downlink_idle.set()

    async def _close_stt_session_safely(self, stt_session: StreamingSTTSession) -> None:
        async def _do_close() -> None:
            try:
                await stt_session.close()
            except Exception as exc:
                logger.warning(
                    "STT session close failed",
                    extra={
                        "event": "ws.stt_close_error",
                        "data": {"error_type": type(exc).__name__},
                    },
                )

        await run_shielded_cleanup(_do_close(), timeout=1.5, suppress_exceptions=True)

    async def _ensure_stt_session_started(
        self,
        route: STTRouteDecision,
        sample_rate: int,
        *,
        turn_id: Optional[str] = None,
    ) -> Optional[StreamingSTTSession]:
        """Return the active STT session, or start a new turn session under a fresh token."""
        if self._active_stt_session is not None:
            return self._active_stt_session
        if self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
            return None

        resolved_turn_id = turn_id or self._allocate_turn_id()
        stt_permit: Optional[CircuitPermit] = None
        if self._circuit_registry is not None:
            try:
                stt_permit = self._circuit_registry.acquire_permit("stt", route.provider_name)
            except ProviderCircuitOpenError as exc:
                self._emit_error(
                    exc.code,
                    exc.message,
                    recoverable=True,
                    retryable=False,
                )
                return None

        stt_gen = self.generation_fence.active_generation_id
        stt_token = TurnCancellationToken(generation_id=stt_gen)
        if stt_permit is not None:
            async def _release_stt_permit(p: CircuitPermit = stt_permit) -> None:
                p.release()

            stt_token.register_cleanup(_release_stt_permit)
        stt_cfg = STTSessionConfig(
            session_id=self.session_id,
            turn_id=resolved_turn_id,
            generation_id=stt_gen,
            sample_rate=sample_rate,
            channels=1,
            encoding="pcm_s16le",
        )
        try:
            stt_session = route.provider.create_session(stt_cfg, cancel_token=stt_token)
        except asyncio.CancelledError:
            if stt_permit is not None:
                stt_permit.release()
            raise
        except Exception as exc:
            if stt_permit is not None:
                stt_permit.record_failure(
                    normalize_provider_error(exc, layer="stt", provider=route.provider_name)
                )
                stt_permit.release()
            raise
        self._inflight_stt_tokens.add(stt_token)
        self._active_stt_session = stt_session
        self._active_stt_turn_id = resolved_turn_id
        self._active_stt_token = stt_token
        if self.active_token is None:
            self.active_turn_id = resolved_turn_id
        self._bind_log_context()

        try:
            start_task = self._spawn_task(
                stt_session.start(),
                name=f"ws-stt-start-{self.session_id}-{resolved_turn_id}",
            )
        except BaseException:
            if stt_permit is not None:
                stt_permit.release()
            self._inflight_stt_tokens.discard(stt_token)
            if self._active_stt_session is stt_session:
                self._active_stt_session = None
                self._active_stt_turn_id = None
                self._active_stt_token = None
            await self._close_stt_session_safely(stt_session)
            raise
        stt_token.attach_task(start_task)
        try:
            await start_task
        except asyncio.CancelledError:
            if stt_permit is not None:
                stt_permit.release()
            self._inflight_stt_tokens.discard(stt_token)
            if self._active_stt_session is stt_session:
                self._active_stt_session = None
                self._active_stt_turn_id = None
                self._active_stt_token = None
            await self._close_stt_session_safely(stt_session)
            if (
                self._cleaned_up
                or self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)
                or not stt_token.is_cancelled
            ):
                raise
            return None
        except Exception as exc:
            if stt_permit is not None:
                if not stt_token.is_cancelled:
                    stt_permit.record_failure(
                        normalize_provider_error(exc, layer="stt", provider=route.provider_name)
                    )
                stt_permit.release()
            self._inflight_stt_tokens.discard(stt_token)
            if self._active_stt_session is stt_session:
                self._active_stt_session = None
                self._active_stt_turn_id = None
                self._active_stt_token = None
            await self._close_stt_session_safely(stt_session)
            if not stt_token.is_cancelled and self.state not in (
                StreamLifecycleState.ENDED,
                StreamLifecycleState.CLOSED,
            ):
                self._emit_error(
                    "stt_start_failed",
                    f"STT provider failed to start ({type(exc).__name__}).",
                    recoverable=True,
                    retryable=True,
                )
            return None

        if (
            stt_token.is_cancelled
            or self._active_stt_session is not stt_session
            or self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)
        ):
            if stt_permit is not None:
                stt_permit.release()
            self._inflight_stt_tokens.discard(stt_token)
            if self._active_stt_session is stt_session:
                self._active_stt_session = None
                self._active_stt_turn_id = None
                self._active_stt_token = None
            await self._close_stt_session_safely(stt_session)
            return None

        try:
            consumer_task = self._spawn_task(
                self._consume_stt_events(
                    stt_session=stt_session,
                    turn_id=resolved_turn_id,
                    stt_gen=stt_gen,
                    stt_token=stt_token,
                    effective_mode=route.effective_mode,
                    stt_permit=stt_permit,
                    stt_provider_name=route.provider_name,
                ),
                name=f"ws-stt-events-{self.session_id}-{resolved_turn_id}",
            )
        except BaseException:
            if stt_permit is not None:
                stt_permit.release()
            self._inflight_stt_tokens.discard(stt_token)
            if self._active_stt_session is stt_session:
                self._active_stt_session = None
                self._active_stt_turn_id = None
                self._active_stt_token = None
            await self._close_stt_session_safely(stt_session)
            raise
        if stt_permit is not None:
            consumer_task.add_done_callback(lambda _t, p=stt_permit: p.release())
        stt_token.attach_task(consumer_task)
        return stt_session

    async def _forward_stt_audio(
        self,
        stt_session: StreamingSTTSession,
        pcm_bytes: bytes,
        *,
        is_eos: bool = False,
        reset_vad_on_error: bool = False,
    ) -> bool:
        """Forward PCM16 bytes (or EOS) to `stt_session`, detaching cleanly on EOS or error."""
        try:
            if not stt_session.is_closed:
                await stt_session.send_audio(pcm_bytes, is_eos=is_eos)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._active_stt_session is stt_session:
                self._active_stt_session = None
                self._active_stt_turn_id = None
                self._active_stt_token = None
                self._active_vad_turn_id = None
            await self._close_stt_session_safely(stt_session)
            if reset_vad_on_error and self._vad_pipeline is not None:
                self._vad_pipeline.reset("stt_send_error")
            if self.state not in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
                self._emit_error(
                    "stt_send_failed",
                    f"STT audio forwarding failed ({type(exc).__name__}).",
                    recoverable=True,
                    retryable=True,
                )
            return False

        if is_eos and self._active_stt_session is stt_session:
            # Detach active turn handle so a subsequent utterance can start turn-(N+1)
            # while keeping stt_token tracked in _inflight_stt_tokens until consumer exits.
            self._active_stt_session = None
            self._active_stt_turn_id = None
            self._active_stt_token = None
        return True

    def _evaluate_barge_in_for_vad_event(self, event: VADEvent) -> None:
        """Run isolated BargeInGate synchronously against a VAD event (zero awaits)."""
        has_active_response = self.active_token is not None and not self.active_token.is_cancelled
        is_draining_or_terminal = self._draining_for_close or self.state in (
            StreamLifecycleState.ENDED,
            StreamLifecycleState.CLOSED,
        )
        stage_allowed = (self.state == StreamLifecycleState.SPEAKING) or (
            self._barge_in_config.allow_during_processing
            and (self.state == StreamLifecycleState.PROCESSING or self._tts_session_active)
        )
        active_gen = self.generation_fence.active_generation_id
        decision = self._barge_in_gate.evaluate(
            event,
            effective_enabled=self.effective_barge_in_enabled,
            has_active_response=has_active_response,
            is_draining_or_terminal=is_draining_or_terminal,
            stage_allowed=stage_allowed,
            active_generation_id=active_gen,
        )
        if decision.should_trigger:
            stage = self._compute_cancelled_stage(self.state)
            logger.info(
                "Qualified VAD barge-in detected",
                extra={
                    "event": "vad.barge_in_detected",
                    "data": {
                        "cancelled_generation_id": active_gen,
                        "probability": round(decision.probability, 4),
                        "sustained_ms": decision.sustained_ms,
                        "stage": stage,
                        "trigger_source": "vad_barge_in",
                    },
                },
            )
            self.interrupt_active_response_nowait(
                reason="barge_in",
                trigger_source="vad_barge_in",
                emit_event=True,
                cancel_stt_and_vad=False,
                force_fence=False,
                schedule_cleanup=True,
            )
        elif has_active_response and decision.reason in (
            "already_cancelled",
            "cooldown",
            "draining_or_terminal",
            "disabled",
        ):
            reason_label = (
                "goodbye_drain"
                if decision.reason == "draining_or_terminal"
                else decision.reason
            )
            logger.debug(
                "VAD barge-in suppressed or deduped",
                extra={
                    "event": "ws.barge_in_deduped",
                    "data": {
                        "generation_id": active_gen,
                        "reason": reason_label,
                    },
                },
            )

    async def _dispatch_vad_events(
        self,
        vad_events: list[VADEvent],
        *,
        route: Optional[STTRouteDecision],
        sample_rate: int,
    ) -> None:
        """Bridge normalized VAD events to WS control envelopes, barge-in, and M21 STT lifecycle."""
        for event in vad_events:
            if self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
                return
            if isinstance(event, VADSpeechStartEvent):
                utterance_turn_id = self._allocate_turn_id()
                self._active_vad_turn_id = utterance_turn_id
                if self.active_token is None:
                    self.active_turn_id = utterance_turn_id
                self._bind_log_context()
                self.send_control_event(
                    "vad.speech_start",
                    {
                        "probability": round(event.probability, 4),
                        "frame_seq": event.frame_seq,
                        "vad_onset_ms": event.vad_onset_ms,
                    },
                    turn_id=utterance_turn_id,
                )
                # Evaluate BargeInGate BEFORE route check and await _ensure_stt_session_started().
                self._evaluate_barge_in_for_vad_event(event)
                if route is not None:
                    stt_session = await self._ensure_stt_session_started(
                        route, sample_rate, turn_id=utterance_turn_id
                    )
                    if stt_session is None:
                        # Reset VAD so it does not stay stuck in SPEAKING dropping audio.
                        if (
                            self._vad_pipeline is not None
                            and self.state not in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)
                        ):
                            self._vad_pipeline.reset("stt_start_failed")
                        self._active_vad_turn_id = None
                        self._barge_in_gate.reset("stt_start_failed")
                        continue
                    for preroll_chunk in event.preroll_pcm:
                        ok = await self._forward_stt_audio(
                            stt_session,
                            preroll_chunk,
                            is_eos=False,
                            reset_vad_on_error=True,
                        )
                        if not ok:
                            break
            elif isinstance(event, VADSpeechContinueEvent):
                self._evaluate_barge_in_for_vad_event(event)
                stt_session = self._active_stt_session
                if stt_session is not None:
                    await self._forward_stt_audio(
                        stt_session,
                        event.pcm_bytes,
                        is_eos=False,
                        reset_vad_on_error=True,
                    )
            elif isinstance(event, VADSpeechEndEvent):
                self._evaluate_barge_in_for_vad_event(event)
                end_turn_id = self._active_stt_turn_id or self._active_vad_turn_id
                self._active_vad_turn_id = None
                if not event.is_valid_utterance:
                    self._cancel_active_stt_turn("vad_short_utterance")
                    await self._run_pending_stt_cleanups()
                    continue
                self.mark_turn_counted(end_turn_id)
                self.send_control_event(
                    "vad.speech_end",
                    {
                        "speech_duration_ms": event.speech_duration_ms,
                        "silence_duration_ms": event.silence_duration_ms,
                        "vad_endpoint_ms": event.vad_endpoint_ms,
                    },
                    turn_id=end_turn_id,
                )
                stt_session = self._active_stt_session
                if stt_session is not None:
                    await self._forward_stt_audio(
                        stt_session,
                        event.trailing_pcm,
                        is_eos=True,
                        reset_vad_on_error=True,
                    )
            elif isinstance(event, VADResetEvent):
                self._evaluate_barge_in_for_vad_event(event)
            elif isinstance(event, VADAudioRejectedEvent):
                self._emit_error(
                    event.code,
                    event.message,
                    recoverable=True,
                    retryable=True,
                )
            elif isinstance(event, VADErrorEvent):
                self._evaluate_barge_in_for_vad_event(event)
                self._cancel_active_stt_turn("vad_inference_error")
                await self._run_pending_stt_cleanups()
                self._emit_error(
                    event.code,
                    event.message,
                    recoverable=event.recoverable,
                    retryable=True,
                )

    async def _uplink_audio_consumer_loop(self) -> None:
        """Consume validated PCM16 uplink frames via optional local VAD and M21 STT router."""
        self._bind_log_context()
        while True:
            frame = await self.uplink_queue.pop_uplink()
            if self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
                continue

            route = self._stt_route
            vad = self._vad_pipeline
            is_eos = bool(frame.flags & FLAG_EOS)
            sample_rate = 8000 if frame.codec == CODEC_PCM_S16LE_8K else 16000

            if vad is not None:
                if frame.payload:
                    vad_events = await vad.process_pcm(
                        frame.payload,
                        sample_rate=sample_rate,
                        frame_seq=frame.seq,
                    )
                    await self._dispatch_vad_events(
                        vad_events,
                        route=route,
                        sample_rate=sample_rate,
                    )
                if is_eos:
                    eos_events = vad.flush_manual_eos()
                    await self._dispatch_vad_events(
                        eos_events,
                        route=route,
                        sample_rate=sample_rate,
                    )
                continue

            # Disabled-VAD passthrough preserves exact M21 behavior.
            if route is None:
                continue
            if not frame.payload and is_eos and self._active_stt_session is None:
                continue

            stt_session = await self._ensure_stt_session_started(route, sample_rate)
            if stt_session is None:
                continue
            await self._forward_stt_audio(stt_session, frame.payload, is_eos=is_eos)

    async def _consume_stt_events(
        self,
        *,
        stt_session: StreamingSTTSession,
        turn_id: str,
        stt_gen: int,
        stt_token: TurnCancellationToken,
        effective_mode: str,
        stt_permit: Optional[CircuitPermit] = None,
        stt_provider_name: Optional[str] = None,
    ) -> None:
        """Normalize provider STT events into v2.0 control envelopes and final handoff."""
        self._bind_log_context()
        emitted_final = False
        try:
            async for event in stt_session.events():
                if (
                    stt_token.is_cancelled
                    or self.state in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)
                ):
                    logger.info(
                        "Suppressed stale STT event",
                        extra={
                            "event": "ws.stale_stt_event_suppressed",
                            "data": {
                                "turn_id": turn_id,
                                "stt_generation_id": stt_gen,
                                "active_generation_id": self.generation_fence.active_generation_id,
                                "stt_event_type": event.event_type,
                            },
                        },
                    )
                    break

                # Decouple STT cancellation (stt_token) from response generation advances (C-1).
                if isinstance(event, STTPartialTranscriptEvent):
                    self.send_control_event(
                        "transcript.partial",
                        {
                            "text": event.text,
                            "provider": event.provider,
                            "latency_ms": event.latency_ms,
                            "is_sanitized": event.is_sanitized,
                        },
                        turn_id=turn_id,
                        generation_id=stt_gen,
                        fenced=False,
                        cancel_token=stt_token,
                    )
                elif isinstance(event, STTFinalTranscriptEvent):
                    if emitted_final:
                        logger.info(
                            "Ignored duplicate final STT transcript",
                            extra={
                                "event": "ws.duplicate_stt_final_ignored",
                                "data": {"turn_id": turn_id, "provider": event.provider},
                            },
                        )
                        continue
                    emitted_final = True
                    if stt_permit is not None:
                        if event.is_valid:
                            stt_permit.record_success()
                        else:
                            stt_permit.release()
                    final_payload: dict[str, Any] = {
                        "text": event.text,
                        "language": event.language,
                        "duration_seconds": event.duration_seconds,
                        "is_valid": event.is_valid,
                        "stt_ms": event.stt_ms,
                        "is_sanitized": event.is_sanitized,
                    }
                    if event.failure_reason is not None:
                        final_payload["failure_reason"] = event.failure_reason
                    self.send_control_event(
                        "transcript.final",
                        final_payload,
                        turn_id=turn_id,
                        generation_id=stt_gen,
                        fenced=False,
                        cancel_token=stt_token,
                    )
                    handoff = STTTranscriptHandoff(
                        session_id=self.session_id,
                        turn_id=turn_id,
                        generation_id=stt_gen,
                        provider=event.provider,
                        mode=effective_mode,  # type: ignore[arg-type]
                        text=event.text,
                        is_valid=event.is_valid,
                        language=event.language,
                        duration_seconds=event.duration_seconds,
                        stt_ms=event.stt_ms,
                        failure_reason=event.failure_reason,
                        raw_text=event.raw_text or event.text,
                    )
                    self.last_transcript_handoff = handoff
                    logger.info(
                        "Final STT transcript handoff ready",
                        extra={
                            "event": "ws.stt_final_handoff",
                            "data": {
                                "turn_id": turn_id,
                                "provider": event.provider,
                                "mode": effective_mode,
                                "is_valid": event.is_valid,
                                "stt_ms": event.stt_ms,
                            },
                        },
                    )
                    if (
                        not stt_token.is_cancelled
                        and self.state not in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)
                    ):
                        if self._on_final_transcript is not None:
                            await self._on_final_transcript(handoff)
                        if (
                            self._response_coordinator is not None
                            and not stt_token.is_cancelled
                            and self.state not in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)
                        ):
                            self._dispatch_response_handoff(handoff)
                elif isinstance(event, STTErrorEvent):
                    if stt_permit is not None and not stt_token.is_cancelled:
                        stt_permit.record_failure(
                            normalize_provider_error(
                                event,
                                layer="stt",
                                provider=stt_provider_name or event.provider or "unknown",
                            )
                        )
                    self._emit_error(
                        event.code,
                        event.message,
                        recoverable=event.recoverable,
                        retryable=event.retryable,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not stt_token.is_cancelled and self.state not in (
                StreamLifecycleState.ENDED,
                StreamLifecycleState.CLOSED,
            ):
                if stt_permit is not None:
                    stt_permit.record_failure(
                        normalize_provider_error(
                            exc,
                            layer="stt",
                            provider=stt_provider_name or "unknown",
                        )
                    )
                logger.warning(
                    "STT event consumer failed",
                    extra={
                        "event": "ws.stt_consumer_error",
                        "data": {"turn_id": turn_id, "error_type": type(exc).__name__},
                    },
                )
                self._emit_error(
                    "stt_stream_error",
                    f"STT event processing failed ({type(exc).__name__}).",
                    recoverable=True,
                    retryable=True,
                )
        finally:
            if stt_permit is not None:
                stt_permit.release()
            self._inflight_stt_tokens.discard(stt_token)
            if self._active_stt_session is stt_session:
                self._active_stt_session = None
                self._active_stt_turn_id = None
                self._active_stt_token = None
            await self._close_stt_session_safely(stt_session)

    async def _heartbeat_watchdog_loop(self) -> None:
        self._bind_log_context()
        poll_sleep = max(0.05, min(self.heartbeat.interval_seconds / 2.0, 1.0))
        while True:
            await asyncio.sleep(poll_sleep)
            if self.heartbeat.is_idle_expired():
                logger.info(
                    "Streaming session idle timeout reached",
                    extra={"event": "ws.idle_timeout"},
                )
                self.request_close(WS_CLOSE_NORMAL, "idle_timeout")
                try:
                    await self.websocket.close(code=WS_CLOSE_NORMAL, reason="Idle Timeout")
                except Exception:
                    pass
                return
            if self.heartbeat.should_send_ping():
                self.heartbeat.mark_ping_sent()
                self.send_control_event("ping", {"server_ts_ms": self.relative_ts_ms()})

    async def drain_downlink(self, timeout: float = 0.25) -> None:
        """Briefly allow pending unfenced control frames to flush prior to WS close."""
        if self.downlink_queue.size == 0 and not self._downlink_sending:
            return
        try:
            await asyncio.wait_for(self._downlink_idle.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    async def cleanup(self, reason: str = "disconnect") -> None:
        """Idempotently cancel tasks, clear queues, unregister handle, and log summary."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self.state = StreamLifecycleState.CLOSED

        # Synchronous, cancellation-proof teardown runs first (zero awaits).
        token = self.active_token
        self.active_token = None
        self._active_response_turn_id = None
        self.active_response_id = None
        if token is not None:
            token.cancel(reason=reason)
            self._queue_response_cleanup(token)
        gb_token = self._goodbye_token
        self._goodbye_token = None
        if gb_token is not None:
            gb_token.cancel(reason=reason)
            self._queue_response_cleanup(gb_token)
        self.set_tts_session_active(False, owner=None)
        if self._vad_pipeline is not None:
            self._vad_pipeline.close()
        self._barge_in_gate.reset(reason)
        self._cancel_inflight_stt_tokens(reason)

        for task_snap, (rem_resp, rem_stt) in list(self._detached_worker_snapshots.items()):
            self._detached_worker_snapshots.pop(task_snap, None)
            if rem_resp:
                self._pending_response_cleanup_tokens = self._merge_unique_tokens(
                    self._pending_response_cleanup_tokens, rem_resp
                )
            if rem_stt:
                self._pending_stt_cleanup_tokens = self._merge_unique_tokens(
                    self._pending_stt_cleanup_tokens, rem_stt
                )

        current = asyncio.current_task()
        to_cancel = [t for t in list(self._tasks) if t is not current and not t.done()]
        for task in to_cancel:
            task.cancel()
            task.add_done_callback(_retrieve_task_exception)
        self._detached_cleanup_tasks.clear()

        self.uplink_queue.clear()
        self.downlink_queue.clear()
        self._counted_turn_ids.clear()
        self.last_transcript_handoff = None
        self._downlink_idle.set()
        self.registry.unregister_nowait(self.session_id, self)

        try:
            async def _shielded_teardown() -> None:
                cleanup_tasks: list[asyncio.Task[None]] = [
                    asyncio.create_task(
                        self._run_pending_response_cleanups(timeout_per_token=0.5)
                    ),
                    asyncio.create_task(
                        self._run_pending_stt_cleanups(timeout_per_token=0.5)
                    ),
                ]
                try:
                    await asyncio.gather(*cleanup_tasks)
                except asyncio.CancelledError:
                    for ct in cleanup_tasks:
                        if not ct.done():
                            ct.cancel()
                    for ct in cleanup_tasks:
                        ct.add_done_callback(
                            lambda finished: None if finished.cancelled() else finished.exception()
                        )
                    raise
                if to_cancel:
                    done, pending = await asyncio.wait(to_cancel, timeout=1.0)
                    for task in done:
                        if not task.cancelled():
                            _ = task.exception()
                    for task in pending:
                        task.add_done_callback(_retrieve_task_exception)

            cancelled_in_cleanup = False
            try:
                await run_shielded_cleanup(
                    _shielded_teardown(), timeout=2.0, suppress_exceptions=True
                )
            except asyncio.CancelledError:
                cancelled_in_cleanup = True
            for task in to_cancel:
                if task.done():
                    self._tasks.discard(task)
            if current is not None and current.done():
                self._tasks.discard(current)
            if cancelled_in_cleanup:
                raise asyncio.CancelledError()
        finally:
            self._bind_log_context()
            logger.info(
                "Streaming session closed",
                extra={
                    "event": "ws.session_closed",
                    "data": {
                        "reason": reason,
                        "uplink_frames_received": self.uplink_frames_received,
                        "uplink_bytes_received": self.uplink_bytes_received,
                        "dropped_seq_gaps": self.uplink_seq.dropped_count,
                        "out_of_order_dropped": self.uplink_seq.out_of_order_count,
                        "uplink_backpressure_dropped": self.uplink_queue.dropped_backpressure_count,
                        "downlink_stale_dropped": self.downlink_queue.stale_dropped_count,
                        "downlink_overflow_dropped": self.downlink_queue.overflow_dropped_count,
                        "cancellations_count": self.cancellations_count,
                        "turns_seen": self.turns_seen,
                        "vad_windows_processed": (
                            self._vad_pipeline.windows_processed
                            if self._vad_pipeline is not None
                            else 0
                        ),
                    },
                },
            )
            clear_request_context()


class StreamingSessionManager:
    """Factory and connection loop coordinator for VoiceCare v2 WebSocket streams."""

    def __init__(
        self,
        *,
        session_store: RedisSessionStore,
        registry: ActiveStreamRegistry,
        stt_router: Optional[STTProviderRouter] = None,
        tts_router: Optional[TTSProviderRouter] = None,
        llm_router: Optional[LLMProviderRouter] = None,
        circuit_registry: Optional[ProviderCircuitRegistry] = None,
        on_final_transcript: Optional[Callable[[STTTranscriptHandoff], Awaitable[None]]] = None,
        response_coordinator: Optional[Any] = None,
        vad_engine: Optional[VADEngine] = None,
        vad_config: Optional[EndpointingConfig] = None,
        barge_in_config: Optional[BargeInConfig] = None,
        barge_in_clock: Optional[Callable[[], float]] = None,
        max_binary_payload_bytes: int = MAX_BINARY_PAYLOAD_BYTES,
        max_json_message_bytes: int = MAX_JSON_MESSAGE_BYTES,
        uplink_queue_size: int = 64,
        downlink_queue_size: int = 128,
        heartbeat_interval_seconds: float = 15.0,
        idle_timeout_seconds: float = 120.0,
        cancel_rate_limit_max: int = 10,
        cancel_rate_limit_window_seconds: float = 5.0,
        default_response_mode: str = "llm_stream",
        tts_backpressure_timeout_seconds: float = 3.0,
    ) -> None:
        self._session_store = session_store
        self._registry = registry
        self._stt_router = stt_router
        self._tts_router = tts_router
        self._llm_router = llm_router
        self._circuit_registry = circuit_registry
        self._on_final_transcript = on_final_transcript
        self._response_coordinator = response_coordinator
        self._vad_engine = vad_engine
        self._vad_config = vad_config
        self._barge_in_config = barge_in_config
        self._barge_in_clock = barge_in_clock
        self._max_binary_payload_bytes = max_binary_payload_bytes
        self._max_json_message_bytes = max_json_message_bytes
        self._uplink_queue_size = uplink_queue_size
        self._downlink_queue_size = downlink_queue_size
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._idle_timeout_seconds = idle_timeout_seconds
        self._cancel_rate_limit_max = cancel_rate_limit_max
        self._cancel_rate_limit_window_seconds = cancel_rate_limit_window_seconds
        self._default_response_mode = default_response_mode
        self._tts_backpressure_timeout_seconds = tts_backpressure_timeout_seconds

    def create_session(
        self,
        *,
        session_id: str,
        websocket: StreamWebSocket,
        start_uplink_consumer: bool = True,
        on_final_transcript: Optional[Callable[[STTTranscriptHandoff], Awaitable[None]]] = None,
    ) -> StreamingSession:
        return StreamingSession(
            session_id=session_id,
            websocket=websocket,
            session_store=self._session_store,
            registry=self._registry,
            stt_router=self._stt_router,
            tts_router=self._tts_router,
            llm_router=self._llm_router,
            circuit_registry=self._circuit_registry,
            on_final_transcript=(
                self._on_final_transcript if on_final_transcript is None else on_final_transcript
            ),
            response_coordinator=self._response_coordinator,
            vad_engine=self._vad_engine,
            vad_config=self._vad_config,
            barge_in_config=self._barge_in_config,
            barge_in_clock=self._barge_in_clock,
            max_binary_payload_bytes=self._max_binary_payload_bytes,
            max_json_message_bytes=self._max_json_message_bytes,
            uplink_queue_size=self._uplink_queue_size,
            downlink_queue_size=self._downlink_queue_size,
            heartbeat_interval_seconds=self._heartbeat_interval_seconds,
            idle_timeout_seconds=self._idle_timeout_seconds,
            cancel_rate_limit_max=self._cancel_rate_limit_max,
            cancel_rate_limit_window_seconds=self._cancel_rate_limit_window_seconds,
            default_response_mode=self._default_response_mode,
            tts_backpressure_timeout_seconds=self._tts_backpressure_timeout_seconds,
            start_uplink_consumer=start_uplink_consumer,
        )

    async def run_connection(self, stream: StreamingSession, websocket: StreamWebSocket) -> None:
        """Run the WebSocket receive loop with deterministic teardown in `finally`."""
        close_code: Optional[int] = None
        close_reason = "disconnect"
        stream._bind_log_context()
        stream.start_background_tasks()
        try:
            while True:
                if stream._close_requested_event.is_set():
                    close_code = stream._close_requested_code or WS_CLOSE_NORMAL
                    close_reason = stream._close_requested_reason or "server_close"
                    await stream.drain_downlink(timeout=0.25)
                    try:
                        await websocket.close(code=close_code)
                    except Exception:
                        pass
                    break
                receive_task = asyncio.create_task(websocket.receive())
                close_task = asyncio.create_task(stream._close_requested_event.wait())
                try:
                    done, _pending = await asyncio.wait(
                        {receive_task, close_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    to_drain = [t for t in (receive_task, close_task) if not t.done()]
                    for task in to_drain:
                        task.cancel()
                    if to_drain:
                        await drain_tasks_shielded(to_drain, timeout=0.5)

                if close_task in done and receive_task not in done:
                    close_code = stream._close_requested_code or WS_CLOSE_NORMAL
                    close_reason = stream._close_requested_reason or "server_close"
                    await stream.drain_downlink(timeout=0.25)
                    try:
                        await websocket.close(code=close_code)
                    except Exception:
                        pass
                    break

                message = receive_task.result()
                msg_type = message.get("type")
                if msg_type == "websocket.disconnect":
                    close_reason = stream._close_requested_reason or "client_disconnect"
                    break
                if message.get("bytes") is not None:
                    close_code = await stream.handle_binary_message(message["bytes"])
                elif message.get("text") is not None:
                    close_code = await stream.handle_text_message(message["text"])
                if close_code is not None:
                    close_reason = f"close_{close_code}"
                    await stream.drain_downlink(timeout=0.25)
                    try:
                        await websocket.close(code=close_code)
                    except Exception:
                        pass
                    break
        except asyncio.CancelledError:
            close_reason = "cancelled"
            raise
        except Exception as exc:
            close_reason = "internal_error"
            logger.exception(
                "Unhandled WebSocket stream error",
                extra={"event": "ws.unhandled_error", "data": {"error": str(exc)}},
            )
            try:
                await websocket.close(code=WS_CLOSE_INTERNAL_ERROR, reason="Internal Error")
            except Exception:
                pass
        finally:
            await stream.cleanup(reason=close_reason)
