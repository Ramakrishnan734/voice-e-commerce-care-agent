"""Response lifecycle coordinator bridging STT handoffs to grounded LLM and streaming TTS."""

import asyncio
from dataclasses import dataclass
import logging
import time
from typing import TYPE_CHECKING, Any, Optional

from app.core.async_safety import (
    _retrieve_task_exception,
    drain_tasks_shielded,
    run_shielded_cleanup,
)
from app.core.config import Settings
from app.core.logging import set_stream_context
from app.orchestrator.graph import OrchestratorGraph
from app.services.session_store import SessionLockTimeoutError, SessionStoreError
from app.services.streaming.lifecycle import (
    ResponseHistoryContext,
    StreamLifecycleState,
    TurnCancellationToken,
    _callable_accepts_kwarg,
)
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import StreamingLLMError
from app.services.streaming.llm.router import LLMConfigurationError, LLMProviderRouter
from app.services.streaming.providers.errors import (
    ProviderCircuitOpenError,
    normalize_provider_error,
)
from app.services.streaming.providers.resilience import (
    CircuitPermit,
    ProviderCircuitRegistry,
)
from app.services.streaming.llm.grounding import (
    GroundedStreamRequest,
    GroundingContextBuilder,
    GroundingPolicyEvaluator,
    StreamOutputSanitizer,
)
from app.services.streaming.protocol import (
    FLAG_EOS,
    WS_CLOSE_NORMAL,
    ProtocolValidationError,
)
from app.services.streaming.stt.events import STTTranscriptHandoff
from app.services.streaming.tts.audio_framer import FramedAudioChunk, PCM16AudioFramer
from app.services.streaming.tts.base import TTSSessionConfig
from app.services.streaming.tts.clause_buffer import SentenceClauseBuffer
from app.services.streaming.tts.events import (
    TTSAlignmentEvent,
    TTSAudioChunkEvent,
    TTSCapabilityError,
    TTSErrorEvent,
    TTSSessionEndEvent,
    TTSVoiceValidationError,
)
from app.services.streaming.tts.router import TTSRouteDecision

if TYPE_CHECKING:
    from app.services.streaming.session_manager import StreamingSession

logger = logging.getLogger(__name__)

_UNCLEAR_AUDIO_PROMPT = "I didn't catch that clearly. Could you please repeat?"
_CLAUSE_QUEUE_MAXSIZE = 16


@dataclass
class _TTSTurnState:
    """Mutable turn-scoped TTS telemetry and child-token state shared by feeder/receiver."""

    tts_token: TurnCancellationToken
    tts_audio_started: bool = False
    tts_start_failed: bool = False
    clauses_sent_to_provider: int = 0
    chunks_sent: int = 0
    total_bytes: int = 0
    ttfb_ms: Optional[float] = None
    audio_duration_ms: Optional[float] = None
    tts_fallback_reason: Optional[str] = None
    text_truncated: bool = False


async def _put_clause_or_stop(
    clause_queue: asyncio.Queue[Optional[str]],
    item: Optional[str],
    *,
    tts_stopped_event: asyncio.Event,
    cancel_event: asyncio.Event,
) -> bool:
    """Enqueue a clause without deadlocking if TTS exits early or the turn cancels (`M24-H8`)."""
    if tts_stopped_event.is_set() or cancel_event.is_set():
        return False
    if clause_queue.full() is False:
        try:
            clause_queue.put_nowait(item)
            return True
        except asyncio.QueueFull:
            pass

    put_task = asyncio.create_task(clause_queue.put(item))
    stop_task = asyncio.create_task(tts_stopped_event.wait())
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait(
            {put_task, stop_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if put_task in done:
            put_task.result()
            return True
        return False
    finally:
        for task in (put_task, stop_task, cancel_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(put_task, stop_task, cancel_task, return_exceptions=True)


async def _get_clause_or_stop(
    clause_queue: asyncio.Queue[Optional[str]],
    *,
    cancel_event: asyncio.Event,
    deadline: Optional[float],
) -> tuple[bool, Optional[str], str]:
    """Read next clause or return `(False, None, reason)` on cancel or deadline."""
    if cancel_event.is_set():
        return False, None, "cancelled"
    if not clause_queue.empty():
        return True, clause_queue.get_nowait(), "ok"
    timeout: Optional[float] = None
    if deadline is not None:
        timeout = deadline - time.perf_counter()
        if timeout <= 0:
            return False, None, "tts_stream_timeout"

    get_task = asyncio.create_task(clause_queue.get())
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait(
            {get_task, cancel_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            return False, None, "tts_stream_timeout"
        if cancel_task in done and cancel_event.is_set():
            return False, None, "cancelled"
        return True, get_task.result(), "ok"
    finally:
        for task in (get_task, cancel_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(get_task, cancel_task, return_exceptions=True)


class StreamingResponseCoordinator:
    """Coordinates split-lock orchestration, Tier 1/2 grounding, LLM streaming, and TTS."""

    def __init__(
        self,
        *,
        orchestrator: OrchestratorGraph,
        llm_provider: Optional[StreamingLLMProvider] = None,
        llm_router: Optional[LLMProviderRouter] = None,
        circuit_registry: Optional[ProviderCircuitRegistry] = None,
        settings: Settings,
        policy_evaluator: Optional[GroundingPolicyEvaluator] = None,
        context_builder: Optional[GroundingContextBuilder] = None,
    ) -> None:
        self._orchestrator = orchestrator
        self._llm_provider = llm_provider
        self._llm_router = llm_router
        self._circuit_registry = circuit_registry
        self._settings = settings
        self._policy_evaluator = policy_evaluator or GroundingPolicyEvaluator()
        self._context_builder = context_builder or GroundingContextBuilder(
            max_context_chars=settings.llm_stream_max_context_chars
        )

    def _default_llm_provider_obj(self) -> Optional[StreamingLLMProvider]:
        if self._llm_router is not None:
            return self._llm_router.get_default_provider_obj()
        return self._llm_provider

    @property
    def is_llm_streaming_ready(self) -> bool:
        provider = self._default_llm_provider_obj()
        return bool(
            self._settings.streaming_llm_enabled
            and provider is not None
            and provider.is_configured
        )

    @property
    def model_name(self) -> Optional[str]:
        provider = self._default_llm_provider_obj()
        return provider.model_name if provider is not None and self.is_llm_streaming_ready else None

    @property
    def default_llm_provider_name(self) -> str:
        if not self.is_llm_streaming_ready:
            return "none"
        provider = self._default_llm_provider_obj()
        return (
            str(getattr(provider, "provider_name", None) or "unknown")
            if provider is not None
            else "none"
        )

    async def patch_interrupted_history(
        self,
        *,
        session_id: str,
        response_id: Optional[str],
        delivery_status: str,
        patched_content: str,
        lock_wait_timeout: float = 0.3,
    ) -> str:
        """Delegate response-ID-anchored CAS history patching to the orchestrator if supported."""
        patch_fn = getattr(self._orchestrator, "patch_interrupted_response_history", None)
        if not callable(patch_fn):
            return "skipped_missing"
        return await patch_fn(
            session_id=session_id,
            response_id=response_id,
            delivery_status=delivery_status,
            patched_content=patched_content,
            lock_wait_timeout=lock_wait_timeout,
        )

    def _is_active(self, session: "StreamingSession", token: TurnCancellationToken) -> bool:
        return not token.is_cancelled and session.state not in (
            StreamLifecycleState.ENDED,
            StreamLifecycleState.CLOSED,
        )

    def _make_clause_buffer(self) -> SentenceClauseBuffer:
        return SentenceClauseBuffer(
            first_clause_min_chars=self._settings.tts_first_clause_min_chars,
            subsequent_clause_min_chars=self._settings.tts_subsequent_clause_min_chars,
            min_sentence_chars=self._settings.tts_min_sentence_chars,
            max_clause_chars=self._settings.tts_max_clause_chars,
            max_total_chars=self._settings.tts_max_total_chars,
        )

    def _emit_tts_audio_end(
        self,
        *,
        session: "StreamingSession",
        route: TTSRouteDecision,
        parent_token: TurnCancellationToken,
        state: _TTSTurnState,
        turn_id: str,
        response_id: str,
        started_at: float,
    ) -> None:
        """Emit authoritative `tts.audio_end` on parent token (never after external cancel)."""
        if not self._is_active(session, parent_token) or state.tts_start_failed:
            return
        if state.tts_fallback_reason is not None:
            tts_fallback = True
            finish_reason = "truncated" if state.chunks_sent > 0 else "fallback"
        elif state.text_truncated:
            tts_fallback = False
            finish_reason = "truncated"
        else:
            tts_fallback = False
            finish_reason = "completed"

        payload: dict[str, Any] = {
            "provider": route.provider_name,
            "codec": route.codec_name if state.tts_audio_started else None,
            "total_bytes": state.total_bytes,
            "chunks_sent": state.chunks_sent,
            "ttfb_ms": state.ttfb_ms,
            "total_ms": round((time.perf_counter() - started_at) * 1000.0, 2),
            "tts_fallback": tts_fallback,
            "finish_reason": finish_reason,
        }
        if state.audio_duration_ms is not None:
            payload["audio_duration_ms"] = state.audio_duration_ms
        if state.tts_fallback_reason is not None:
            payload["fallback_reason"] = state.tts_fallback_reason

        session.send_control_event(
            "tts.audio_end",
            payload,
            turn_id=turn_id,
            response_id=response_id,
            generation_id=parent_token.generation_id,
            fenced=False,
            cancel_token=parent_token,
        )

    def _emit_alignment_safely(
        self,
        *,
        session: "StreamingSession",
        event: TTSAlignmentEvent,
        chunk_index: int,
        turn_id: str,
        response_id: str,
        tts_token: TurnCancellationToken,
    ) -> None:
        """Validate alignment arrays and drop oversized frames gracefully (`M24-L3`)."""
        if not event.chars:
            return
        if not (len(event.chars) == len(event.start_times_ms) == len(event.durations_ms)):
            return
        if any(
            isinstance(v, bool) or not isinstance(v, int) or v < 0
            for v in (*event.start_times_ms, *event.durations_ms)
        ):
            return
        payload = {
            "chars": list(event.chars),
            "start_times_ms": list(event.start_times_ms),
            "durations_ms": list(event.durations_ms),
            "chunk_index": chunk_index,
            "normalized": event.normalized,
            "offset_chars": event.offset_chars,
        }
        try:
            session.send_control_event(
                "tts.alignment",
                payload,
                turn_id=turn_id,
                response_id=response_id,
                generation_id=tts_token.generation_id,
                fenced=True,
                cancel_token=tts_token,
            )
        except ProtocolValidationError:
            logger.debug(
                "Dropped oversized tts.alignment frame",
                extra={"event": "tts.alignment_dropped", "data": {"chunk_index": chunk_index}},
            )

    async def _run_tts_consumer(
        self,
        *,
        session: "StreamingSession",
        route: TTSRouteDecision,
        clause_queue: asyncio.Queue[Optional[str]],
        tts_stopped_event: asyncio.Event,
        parent_token: TurnCancellationToken,
        state: _TTSTurnState,
        turn_id: str,
        response_id: str,
        source_mode: str,
        started_at: float,
        language: Optional[str] = None,
        deadline: Optional[float] = None,
        emit_end_event: bool = True,
    ) -> None:
        """Consume clauses -> provider WS -> PCM16AudioFramer -> cooperative 0x02 downlink."""
        tts_token = state.tts_token
        if not self._is_active(session, tts_token):
            tts_stopped_event.set()
            parent_token.detach_child(tts_token)
            return

        # Lazy TTS connect (§17): wait for the first non-empty clause before opening a socket.
        first_clause: Optional[str] = None
        while self._is_active(session, tts_token):
            ok, candidate, reason = await _get_clause_or_stop(
                clause_queue,
                cancel_event=tts_token.cancel_event,
                deadline=deadline,
            )
            if not ok:
                if reason == "tts_stream_timeout" and state.tts_fallback_reason is None:
                    state.tts_fallback_reason = "tts_stream_timeout"
                    tts_token.cancel("tts_stream_timeout")
                tts_stopped_event.set()
                parent_token.detach_child(tts_token)
                if emit_end_event:
                    self._emit_tts_audio_end(
                        session=session,
                        route=route,
                        parent_token=parent_token,
                        state=state,
                        turn_id=turn_id,
                        response_id=response_id,
                        started_at=started_at,
                    )
                return
            if candidate is None:
                if emit_end_event and state.tts_fallback_reason is None:
                    state.tts_fallback_reason = "tts_empty_audio"
                tts_stopped_event.set()
                parent_token.detach_child(tts_token)
                if emit_end_event:
                    self._emit_tts_audio_end(
                        session=session,
                        route=route,
                        parent_token=parent_token,
                        state=state,
                        turn_id=turn_id,
                        response_id=response_id,
                        started_at=started_at,
                    )
                return
            if candidate.strip():
                first_clause = candidate
                break

        if first_clause is None or not self._is_active(session, tts_token):
            tts_stopped_event.set()
            parent_token.detach_child(tts_token)
            return

        tts_permit: Optional[CircuitPermit] = None
        if self._circuit_registry is not None:
            try:
                tts_permit = self._circuit_registry.acquire_permit("tts", route.provider_name)
            except ProviderCircuitOpenError:
                state.tts_fallback_reason = "tts_circuit_open"
                tts_stopped_event.set()
                parent_token.detach_child(tts_token)
                if emit_end_event:
                    self._emit_tts_audio_end(
                        session=session,
                        route=route,
                        parent_token=parent_token,
                        state=state,
                        turn_id=turn_id,
                        response_id=response_id,
                        started_at=started_at,
                    )
                return
            async def _release_tts_permit(p: CircuitPermit = tts_permit) -> None:
                p.release()

            tts_token.register_cleanup(_release_tts_permit)

        tts_started = time.perf_counter()
        try:
            cfg = TTSSessionConfig(
                session_id=session.session_id,
                turn_id=turn_id,
                response_id=response_id,
                generation_id=parent_token.generation_id,
                voice_id=route.voice_id,
                language=(language or "en").strip() or "en",
                codec=route.codec,
                sample_rate=route.sample_rate,
                emit_alignment=route.emit_alignment,
            )
            tts_session = route.provider.create_session(cfg, cancel_token=tts_token)
            framer = PCM16AudioFramer(
                codec=route.codec,
                sample_rate=route.sample_rate,
                chunk_ms=self._settings.tts_downlink_chunk_ms,
                max_payload_bytes=session.max_binary_payload_bytes,
            )
        except asyncio.CancelledError:
            if tts_permit is not None:
                tts_permit.release()
            tts_stopped_event.set()
            parent_token.detach_child(tts_token)
            raise
        except (TTSCapabilityError, TTSVoiceValidationError) as exc:
            if tts_permit is not None:
                tts_permit.release()
            state.tts_fallback_reason = exc.code
            tts_stopped_event.set()
            parent_token.detach_child(tts_token)
            if emit_end_event:
                self._emit_tts_audio_end(
                    session=session,
                    route=route,
                    parent_token=parent_token,
                    state=state,
                    turn_id=turn_id,
                    response_id=response_id,
                    started_at=started_at,
                )
            return
        except Exception as exc:
            if (
                tts_permit is not None
                and not parent_token.is_cancelled
                and not tts_token.is_cancelled
            ):
                tts_permit.record_failure(
                    normalize_provider_error(
                        exc,
                        layer="tts",
                        provider=route.provider_name,
                        partial_output_emitted=False,
                    )
                )
            if tts_permit is not None:
                tts_permit.release()
            state.tts_fallback_reason = "tts_upstream_error"
            tts_stopped_event.set()
            parent_token.detach_child(tts_token)
            if emit_end_event:
                self._emit_tts_audio_end(
                    session=session,
                    route=route,
                    parent_token=parent_token,
                    state=state,
                    turn_id=turn_id,
                    response_id=response_id,
                    started_at=started_at,
                )
            return
        session.set_tts_session_active(True, owner=tts_token)
        sender_task: Optional[asyncio.Task[None]] = None

        async def _emit_framed(framed: FramedAudioChunk) -> bool:
            if not self._is_active(session, tts_token):
                return False
            if not state.tts_audio_started:
                start_ok = session.send_control_event(
                    "tts.audio_start",
                    {
                        "provider": route.provider_name,
                        "model": route.capabilities.model_name,
                        "codec": route.codec_name,
                        "sample_rate": route.sample_rate,
                        "channels": 1,
                        "voice_id": route.voice_id,
                        "alignment_enabled": route.emit_alignment,
                        "source_mode": source_mode,
                    },
                    turn_id=turn_id,
                    response_id=response_id,
                    generation_id=tts_token.generation_id,
                    fenced=False,
                    cancel_token=tts_token,
                )
                if not start_ok:
                    state.tts_start_failed = True
                    state.tts_fallback_reason = "tts_audio_start_rejected"
                    tts_token.cancel("tts_audio_start_rejected")
                    return False
                state.tts_audio_started = True

            timeout_s = self._settings.tts_backpressure_timeout_seconds
            if deadline is not None:
                rem = deadline - time.perf_counter()
                if rem <= 0:
                    state.tts_fallback_reason = "tts_stream_timeout"
                    tts_token.cancel("tts_stream_timeout")
                    return False
                timeout_s = min(timeout_s, rem)

            ok, reason = await session.send_audio_chunk_paced(
                codec=route.codec,
                payload=framed.payload,
                generation_id=tts_token.generation_id,
                flags=framed.flags,
                cancel_token=tts_token,
                timeout_seconds=timeout_s,
            )
            if not ok:
                if reason == "backpressure_timeout":
                    state.tts_fallback_reason = "tts_downlink_backpressure"
                elif not parent_token.is_cancelled and state.tts_fallback_reason is None:
                    state.tts_fallback_reason = (
                        "tts_stream_timeout" if deadline is not None and time.perf_counter() >= deadline else reason
                    )
                tts_token.cancel(state.tts_fallback_reason or reason)
                return False

            if state.chunks_sent == 0:
                state.ttfb_ms = round((time.perf_counter() - tts_started) * 1000.0, 2)
                if self._is_active(session, tts_token):
                    session.state = StreamLifecycleState.SPEAKING
            state.chunks_sent += 1
            state.total_bytes += len(framed.payload)
            state.audio_duration_ms = framer.audio_duration_ms
            if parent_token.history_context is not None:
                parent_token.history_context.audio_chunks_sent += 1
            return True

        async def _clause_sender(initial_clause: str) -> None:
            try:
                if not self._is_active(session, tts_token):
                    return
                state.clauses_sent_to_provider += 1
                if parent_token.history_context is not None:
                    parent_token.history_context.tts_clauses_sent += 1
                await tts_session.send_text(initial_clause, flush=True)
                while self._is_active(session, tts_token):
                    ok, clause, reason = await _get_clause_or_stop(
                        clause_queue,
                        cancel_event=tts_token.cancel_event,
                        deadline=deadline,
                    )
                    if not ok:
                        if reason == "tts_stream_timeout" and state.tts_fallback_reason is None:
                            state.tts_fallback_reason = "tts_stream_timeout"
                            tts_token.cancel("tts_stream_timeout")
                        return
                    if clause is None:
                        await tts_session.finish_input()
                        return
                    if not clause.strip():
                        continue
                    state.clauses_sent_to_provider += 1
                    if parent_token.history_context is not None:
                        parent_token.history_context.tts_clauses_sent += 1
                    await tts_session.send_text(clause, flush=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if (
                    tts_permit is not None
                    and state.tts_fallback_reason is None
                    and not parent_token.is_cancelled
                    and not tts_token.is_cancelled
                ):
                    tts_permit.record_failure(
                        normalize_provider_error(
                            exc,
                            layer="tts",
                            provider=route.provider_name,
                            partial_output_emitted=state.chunks_sent > 0,
                        )
                    )
                if state.tts_fallback_reason is None and not parent_token.is_cancelled:
                    state.tts_fallback_reason = "tts_upstream_error"
                logger.warning(
                    "Streaming TTS clause sender failed; falling back to text",
                    extra={
                        "event": "tts.sender_fallback",
                        "data": {
                            "provider": route.provider_name,
                            "error_type": type(exc).__name__,
                        },
                    },
                )
                tts_token.cancel("tts_upstream_error")

        try:
            if deadline is not None:
                rem = max(0.0, deadline - time.perf_counter())
                if rem <= 0:
                    state.tts_fallback_reason = "tts_stream_timeout"
                    return
                await asyncio.wait_for(tts_session.start(), timeout=rem)
            else:
                await tts_session.start()

            if not self._is_active(session, tts_token):
                return

            sender_task = session.spawn_tracked_task(
                _clause_sender(first_clause),
                name=f"tts-send-{session.session_id}-{response_id}",
            )
            tts_state_token = tts_token
            tts_state_token.attach_task(sender_task)
            last_chunk_idx = 0
            ev_iter = tts_session.events()
            try:
                async for ev in ev_iter:
                    if not self._is_active(session, tts_token):
                        break
                    if deadline is not None and time.perf_counter() >= deadline:
                        state.tts_fallback_reason = "tts_stream_timeout"
                        tts_token.cancel("tts_stream_timeout")
                        break
                    if isinstance(ev, TTSErrorEvent):
                        state.tts_fallback_reason = ev.code
                        if (
                            tts_permit is not None
                            and not parent_token.is_cancelled
                            and not tts_token.is_cancelled
                        ):
                            tts_permit.record_failure(
                                normalize_provider_error(
                                    ev,
                                    layer="tts",
                                    provider=route.provider_name,
                                    partial_output_emitted=state.chunks_sent > 0,
                                )
                            )
                        tts_token.cancel(ev.code)
                        break
                    if isinstance(ev, TTSAudioChunkEvent):
                        for framed in framer.feed(ev.audio_bytes):
                            last_chunk_idx = framed.chunk_index
                            if not await _emit_framed(framed):
                                break
                        if not self._is_active(session, tts_token):
                            break
                    elif isinstance(ev, TTSAlignmentEvent):
                        if route.emit_alignment and state.tts_audio_started:
                            self._emit_alignment_safely(
                                session=session,
                                event=ev,
                                chunk_index=last_chunk_idx,
                                turn_id=turn_id,
                                response_id=response_id,
                                tts_token=tts_token,
                            )
                    elif isinstance(ev, TTSSessionEndEvent):
                        for framed in framer.flush_final():
                            if not await _emit_framed(framed):
                                break
                        if (
                            tts_permit is not None
                            and state.tts_fallback_reason is None
                            and state.chunks_sent > 0
                            and self._is_active(session, tts_token)
                        ):
                            tts_permit.record_success()
                        break
            finally:
                await ev_iter.aclose()

            if (
                state.tts_fallback_reason is None
                and self._is_active(session, tts_token)
            ):
                if state.chunks_sent == 0:
                    state.tts_fallback_reason = "tts_empty_audio"
                else:
                    eos_timeout = self._settings.tts_backpressure_timeout_seconds
                    if deadline is not None:
                        eos_timeout = max(0.0, min(eos_timeout, deadline - time.perf_counter()))
                    if eos_timeout <= 0:
                        state.tts_fallback_reason = "tts_stream_timeout"
                    else:
                        eos_ok, eos_reason = await session.send_audio_chunk_paced(
                            codec=route.codec,
                            payload=b"",
                            generation_id=tts_token.generation_id,
                            flags=FLAG_EOS,
                            cancel_token=tts_token,
                            timeout_seconds=eos_timeout,
                        )
                        if (
                            not eos_ok
                            and self._is_active(session, parent_token)
                            and state.tts_fallback_reason is None
                        ):
                            if eos_reason == "backpressure_timeout":
                                state.tts_fallback_reason = "tts_downlink_backpressure"
                            elif deadline is not None and time.perf_counter() >= deadline:
                                state.tts_fallback_reason = "tts_stream_timeout"
                            else:
                                state.tts_fallback_reason = eos_reason
        except asyncio.TimeoutError:
            if state.tts_fallback_reason is None and not parent_token.is_cancelled:
                state.tts_fallback_reason = "tts_stream_timeout"
                if tts_permit is not None and not tts_token.is_cancelled:
                    tts_permit.record_failure(
                        normalize_provider_error(
                            asyncio.TimeoutError("tts_stream_timeout"),
                            layer="tts",
                            provider=route.provider_name,
                            partial_output_emitted=state.chunks_sent > 0,
                        )
                    )
            tts_token.cancel("tts_stream_timeout")
        except asyncio.CancelledError:
            if not parent_token.is_cancelled and not tts_token.is_cancelled and state.tts_fallback_reason is None:
                raise
        except Exception as exc:
            if state.tts_fallback_reason is None and not parent_token.is_cancelled:
                state.tts_fallback_reason = "tts_upstream_error"
                if tts_permit is not None and not tts_token.is_cancelled:
                    tts_permit.record_failure(
                        normalize_provider_error(
                            exc,
                            layer="tts",
                            provider=route.provider_name,
                            partial_output_emitted=state.chunks_sent > 0,
                        )
                    )
            logger.warning(
                "Streaming TTS consumer failed; falling back to text",
                extra={
                    "event": "tts.consumer_fallback",
                    "data": {
                        "provider": route.provider_name,
                        "error_type": type(exc).__name__,
                        "chunks_sent": state.chunks_sent,
                    },
                },
            )
            tts_token.cancel("tts_upstream_error")
        finally:
            if tts_permit is not None:
                tts_permit.release()
            tts_stopped_event.set()
            if tts_token.is_cancelled or parent_token.is_cancelled:
                logger.info(
                    "Streaming TTS cancelled",
                    extra={
                        "event": "tts.cancelled",
                        "data": {
                            "generation_id": tts_token.generation_id,
                            "response_id": response_id,
                            "provider": route.provider_name,
                            "chunks_sent": state.chunks_sent,
                            "bytes_sent": state.total_bytes,
                            "reason": tts_token.reason or parent_token.reason or "cancelled",
                        },
                    },
                )
            cancelled_in_finally = False
            if sender_task is not None and not sender_task.done():
                sender_task.cancel()
                try:
                    await drain_tasks_shielded([sender_task], timeout=0.5)
                except asyncio.CancelledError:
                    cancelled_in_finally = True
            async def _close_tts_session() -> None:
                try:
                    if tts_token.is_cancelled:
                        await tts_session.cancel(tts_token.reason or "cancelled")
                    else:
                        await tts_session.close()
                except Exception:
                    pass

            try:
                await run_shielded_cleanup(
                    _close_tts_session(), timeout=1.0, suppress_exceptions=True
                )
            except asyncio.CancelledError:
                cancelled_in_finally = True
            session.set_tts_session_active(False, owner=tts_token)
            parent_token.detach_child(tts_token)
            if cancelled_in_finally:
                raise asyncio.CancelledError()

        if emit_end_event:
            self._emit_tts_audio_end(
                session=session,
                route=route,
                parent_token=parent_token,
                state=state,
                turn_id=turn_id,
                response_id=response_id,
                started_at=started_at,
            )

    async def _synthesize_deterministic_tts(
        self,
        *,
        session: "StreamingSession",
        route: TTSRouteDecision,
        text: str,
        parent_token: TurnCancellationToken,
        turn_id: str,
        response_id: str,
        started_at: float,
        language: Optional[str] = None,
        deadline: Optional[float] = None,
    ) -> _TTSTurnState:
        """Synthesize a complete deterministic text string incrementally via SentenceClauseBuffer."""
        buf = self._make_clause_buffer()
        clauses = buf.feed(text)
        clauses.extend(buf.flush_final())

        state = _TTSTurnState(
            tts_token=parent_token.create_child(),
            text_truncated=buf.truncated,
        )
        clause_queue: asyncio.Queue[Optional[str]] = asyncio.Queue(
            maxsize=max(_CLAUSE_QUEUE_MAXSIZE, len(clauses) + 2)
        )
        for clause in clauses:
            clause_queue.put_nowait(clause)
        clause_queue.put_nowait(None)
        tts_stopped_event = asyncio.Event()

        await self._run_tts_consumer(
            session=session,
            route=route,
            clause_queue=clause_queue,
            tts_stopped_event=tts_stopped_event,
            parent_token=parent_token,
            state=state,
            turn_id=turn_id,
            response_id=response_id,
            source_mode="deterministic",
            started_at=started_at,
            language=language,
            deadline=deadline,
            emit_end_event=True,
        )
        return state

    async def handle_transcript_handoff(
        self,
        *,
        session: "StreamingSession",
        handoff: STTTranscriptHandoff,
        response_id: str,
        token: TurnCancellationToken,
    ) -> None:
        """Process one finalized STT handoff into ordered v2.0 WS text and optional TTS events."""
        set_stream_context(
            session_id=session.session_id,
            turn_id=handoff.turn_id,
            response_id=response_id,
            generation_id=token.generation_id,
        )
        started = time.perf_counter()
        if not self._is_active(session, token):
            return

        # Snapshot TTS route at turn start so mid-turn session.config applies to Turn N+1 (M24-L8).
        tts_route = session.active_tts_route
        tts_enabled = bool(
            tts_route is not None and tts_route.capabilities.supports_streaming_output
        )

        # Invalid/empty STT: deterministic Tier 1 unclear_audio prompt (no LLM/orchestrator call).
        if not handoff.is_valid:
            structured: dict[str, Any] = {}
            if handoff.failure_reason:
                structured["failure_reason"] = handoff.failure_reason
            session.send_control_event(
                "turn.agent_result",
                {
                    "intent": "clarify",
                    "sub_action": None,
                    "agent": "stt_service",
                    "status": "unclear_audio",
                    "response_mode_effective": "deterministic",
                    "session_ended": False,
                    "structured_data": structured,
                },
                turn_id=handoff.turn_id,
                response_id=response_id,
                generation_id=token.generation_id,
                fenced=False,
                cancel_token=token,
            )
            start_ok = session.send_control_event(
                "llm.response_start",
                {"mode": "deterministic", "model": None},
                turn_id=handoff.turn_id,
                response_id=response_id,
                generation_id=token.generation_id,
                fenced=False,
                cancel_token=token,
            )
            if start_ok:
                session.send_control_event(
                    "llm.response_end",
                    {
                        "full_text": _UNCLEAR_AUDIO_PROMPT,
                        "ttft_ms": None,
                        "total_ms": round((time.perf_counter() - started) * 1000.0, 2),
                        "grounded": True,
                        "fallback_used": False,
                    },
                    turn_id=handoff.turn_id,
                    response_id=response_id,
                    generation_id=token.generation_id,
                    fenced=False,
                    cancel_token=token,
                )
                if tts_enabled and tts_route is not None:
                    await self._synthesize_deterministic_tts(
                        session=session,
                        route=tts_route,
                        text=_UNCLEAR_AUDIO_PROMPT,
                        parent_token=token,
                        turn_id=handoff.turn_id,
                        response_id=response_id,
                        started_at=started,
                        language=handoff.language,
                    )
            return

        # Phase 1 + Phase 2 split-lock commit (uses internal raw_text for spoken mobile OTP auth).
        try:
            commit_fn = self._orchestrator.run_streaming_turn_commit
            accepts_response_id = _callable_accepts_kwarg(commit_fn, "response_id")
            if accepts_response_id:
                outcome = await commit_fn(
                    session.session_id,
                    handoff.orchestrator_text,
                    cancel_token=token,
                    response_id=response_id,
                )
            else:
                outcome = await commit_fn(
                    session.session_id,
                    handoff.orchestrator_text,
                    cancel_token=token,
                )
        except SessionLockTimeoutError:
            if self._is_active(session, token):
                session.send_control_event(
                    "session.error",
                    {
                        "code": "session_busy",
                        "message": "Another request for this call is currently in progress. Please try again.",
                        "recoverable": True,
                        "retryable": True,
                    },
                    turn_id=handoff.turn_id,
                    response_id=response_id,
                    generation_id=session.generation_fence.active_generation_id,
                    fenced=False,
                )
            return
        except SessionStoreError:
            if self._is_active(session, token):
                session.send_control_event(
                    "session.error",
                    {
                        "code": "session_store_unavailable",
                        "message": "Session store unavailable.",
                        "recoverable": True,
                        "retryable": True,
                    },
                    turn_id=handoff.turn_id,
                    response_id=response_id,
                    generation_id=session.generation_fence.active_generation_id,
                    fenced=False,
                )
            return
        except asyncio.CancelledError:
            raise

        # Attach phase2_committed and intrinsic Tier 1/2 history context immediately after CAS commit.
        if outcome.committed and outcome.result is not None:
            intrinsic_decision = self._policy_evaluator.evaluate(
                "llm_stream",
                outcome,
                streaming_llm_enabled=True,
                provider_configured=True,
            )
            token.history_context = ResponseHistoryContext(
                response_id=response_id,
                is_tier1_policy=(intrinsic_decision.tier == "tier1_deterministic"),
                is_otp_pending_guard=(outcome.route == "otp_pending_guard"),
                deterministic_text=outcome.result.response_text,
                session_ended=outcome.result.session_ended,
            )
            token.phase2_committed = True

        # Window C post-CAS reconciliation: if cancelled during shielded Phase 2 commit and not
        # already pre-stamped atomically pre-CAS, schedule the detached CAS history patch now.
        if not self._is_active(session, token):
            if (
                outcome.committed
                and outcome.result is not None
                and not outcome.result.session_ended
                and not outcome.history_pre_stamped
                and not token.history_patch_scheduled
            ):
                schedule_fn = getattr(session, "schedule_interrupted_history_patch", None)
                if callable(schedule_fn):
                    token.history_patch_scheduled = schedule_fn(
                        token=token,
                        delivery_status="cancelled_before_output",
                    )
            return

        if not outcome.committed or outcome.result is None:
            session.send_control_event(
                "turn.superseded",
                {
                    "discarded_turn_id": handoff.turn_id,
                    "reason": outcome.superseded_reason or "cancelled",
                },
                turn_id=handoff.turn_id,
                response_id=response_id,
                generation_id=session.generation_fence.active_generation_id,
                fenced=False,
            )
            return

        result = outcome.result
        session.mark_turn_counted(handoff.turn_id)

        active_llm_provider: Optional[StreamingLLMProvider] = self._llm_provider
        active_llm_provider_name: str = (
            str(getattr(self._llm_provider, "provider_name", None) or "unknown")
            if self._llm_provider is not None
            else "none"
        )
        route_fallback_reason: Optional[str] = None
        if self._llm_router is not None:
            active_llm_route = getattr(session, "active_llm_route", None)
            if active_llm_route is not None:
                active_llm_provider = active_llm_route.provider
                active_llm_provider_name = active_llm_route.provider_name
                if self._circuit_registry is not None:
                    try:
                        self._circuit_registry.check_not_open("llm", active_llm_provider_name)
                    except ProviderCircuitOpenError:
                        active_llm_provider = None
                        route_fallback_reason = "circuit_open"
            else:
                try:
                    resolved_llm = self._llm_router.resolve()
                    active_llm_provider = resolved_llm.provider
                    active_llm_provider_name = resolved_llm.provider_name
                except ProviderCircuitOpenError:
                    active_llm_provider = None
                    route_fallback_reason = "circuit_open"
                except LLMConfigurationError:
                    active_llm_provider = None
                    route_fallback_reason = "llm_not_configured"
        elif (
            self._circuit_registry is not None
            and active_llm_provider is not None
            and active_llm_provider.is_configured
        ):
            try:
                self._circuit_registry.check_not_open("llm", active_llm_provider_name)
            except ProviderCircuitOpenError:
                active_llm_provider = None
                route_fallback_reason = "circuit_open"

        provider_configured = (
            active_llm_provider is not None and active_llm_provider.is_configured
        )
        decision = self._policy_evaluator.evaluate(
            session.response_mode,  # type: ignore[arg-type]
            outcome,
            streaming_llm_enabled=self._settings.streaming_llm_enabled,
            provider_configured=provider_configured,
        )

        effective_mode = decision.effective_mode
        fallback_used = False
        fallback_reason: Optional[str] = None
        grounded_req: Optional[GroundedStreamRequest] = None

        if (
            route_fallback_reason is not None
            and session.response_mode == "llm_stream"
            and self._settings.streaming_llm_enabled
        ):
            tier_check = self._policy_evaluator.evaluate(
                session.response_mode,  # type: ignore[arg-type]
                outcome,
                streaming_llm_enabled=self._settings.streaming_llm_enabled,
                provider_configured=True,
            )
            if tier_check.tier == "tier2_grounded_stream":
                effective_mode = "deterministic"
                fallback_used = True
                fallback_reason = route_fallback_reason

        if effective_mode == "llm_stream":
            # GroundingContextBuilder ONLY receives sanitized wire transcript, never raw_text.
            grounded_req = self._context_builder.build(
                outcome,
                sanitized_transcript=handoff.text,
                language=handoff.language,
            )
            if grounded_req is None:
                effective_mode = "deterministic"
                fallback_used = True
                fallback_reason = "grounding_validation_failed"

        llm_permit: Optional[CircuitPermit] = None
        if (
            effective_mode == "llm_stream"
            and grounded_req is not None
            and active_llm_provider is not None
            and self._circuit_registry is not None
        ):
            try:
                llm_permit = self._circuit_registry.acquire_permit("llm", active_llm_provider_name)
            except ProviderCircuitOpenError:
                effective_mode = "deterministic"
                fallback_used = True
                fallback_reason = "circuit_open"
            else:
                async def _release_llm_permit(p: CircuitPermit = llm_permit) -> None:
                    p.release()

                token.register_cleanup(_release_llm_permit)

        agent_payload: dict[str, Any] = {
            "intent": result.intent,
            "sub_action": result.sub_action,
            "agent": result.agent_name,
            "status": result.status,
            "response_mode_effective": effective_mode,
            "session_ended": result.session_ended,
            "structured_data": result.structured_data,
        }
        if result.error is not None:
            agent_payload["error"] = result.error.model_dump()

        session.send_control_event(
            "turn.agent_result",
            agent_payload,
            turn_id=handoff.turn_id,
            response_id=response_id,
            generation_id=token.generation_id,
            fenced=False,
            cancel_token=token,
        )

        if effective_mode == "deterministic" or grounded_req is None or active_llm_provider is None:
            if llm_permit is not None:
                llm_permit.release()
                llm_permit = None
            start_ok = session.send_control_event(
                "llm.response_start",
                {"mode": "deterministic", "model": None, "provider": "deterministic"},
                turn_id=handoff.turn_id,
                response_id=response_id,
                generation_id=token.generation_id,
                fenced=False,
                cancel_token=token,
            )
            if start_ok:
                end_payload: dict[str, Any] = {
                    "full_text": result.response_text,
                    "provider": "deterministic",
                    "ttft_ms": None,
                    "total_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    "grounded": True,
                    "fallback_used": fallback_used,
                }
                if fallback_reason is not None:
                    end_payload["fallback_reason"] = fallback_reason
                session.send_control_event(
                    "llm.response_end",
                    end_payload,
                    turn_id=handoff.turn_id,
                    response_id=response_id,
                    generation_id=token.generation_id,
                    fenced=False,
                    cancel_token=token,
                )
                if token.history_context is not None and self._is_active(session, token):
                    token.history_context.llm_completed = True
            if result.session_ended:
                # Split lockout from token detachment and share one deadline (M24-H7).
                session.begin_goodbye_drain(token)
                goodbye_deadline = (
                    time.perf_counter() + self._settings.tts_goodbye_drain_timeout_seconds
                )
                if start_ok and tts_enabled and tts_route is not None and self._is_active(session, token):
                    await self._synthesize_deterministic_tts(
                        session=session,
                        route=tts_route,
                        text=result.response_text,
                        parent_token=token,
                        turn_id=handoff.turn_id,
                        response_id=response_id,
                        started_at=started,
                        language=handoff.language,
                        deadline=goodbye_deadline,
                    )
                if self._is_active(session, token):
                    drain_timeout = (
                        max(0.0, goodbye_deadline - time.perf_counter())
                        if tts_enabled
                        else 0.5
                    )
                    await session.drain_downlink(timeout=drain_timeout)
                if (
                    not token.is_cancelled
                    and session.state not in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)
                ):
                    session.request_close(WS_CLOSE_NORMAL, "goodbye", emit_ended=True)
            elif start_ok and tts_enabled and tts_route is not None:
                await self._synthesize_deterministic_tts(
                    session=session,
                    route=tts_route,
                    text=result.response_text,
                    parent_token=token,
                    turn_id=handoff.turn_id,
                    response_id=response_id,
                    started_at=started,
                    language=handoff.language,
                )
            if token.history_context is not None and self._is_active(session, token):
                token.history_context.response_completed = True
            return

        # Tier 2 — Grounded token streaming (optionally overlapped with dual-task streaming TTS)
        stream_started = time.perf_counter()
        start_ok = session.send_control_event(
            "llm.response_start",
            {
                "mode": "llm_stream",
                "model": active_llm_provider.model_name,
                "provider": active_llm_provider_name,
            },
            turn_id=handoff.turn_id,
            response_id=response_id,
            generation_id=token.generation_id,
            fenced=False,
            cancel_token=token,
        )
        if not start_ok:
            if llm_permit is not None:
                llm_permit.release()
                llm_permit = None
            return

        sanitizer = StreamOutputSanitizer(
            intent=result.intent,
            verified_facts=grounded_req.context.verified_facts,
            max_output_chars=self._settings.llm_stream_max_output_chars,
        )
        token_index = 0
        ttft_ms: Optional[float] = None
        accumulated_parts: list[str] = []
        finish_reason: Optional[str] = None
        stream_fallback_reason: Optional[str] = None

        clause_buffer: Optional[SentenceClauseBuffer] = None
        clause_queue: Optional[asyncio.Queue[Optional[str]]] = None
        tts_stopped_event: Optional[asyncio.Event] = None
        tts_state: Optional[_TTSTurnState] = None
        tts_consumer_task: Optional[asyncio.Task[None]] = None
        buffer_deadline: Optional[float] = None
        max_delay_s = self._settings.tts_buffer_max_delay_ms / 1000.0

        if tts_enabled and tts_route is not None:
            try:
                clause_buffer = self._make_clause_buffer()
                clause_queue = asyncio.Queue(maxsize=_CLAUSE_QUEUE_MAXSIZE)
                tts_stopped_event = asyncio.Event()
                tts_state = _TTSTurnState(tts_token=token.create_child())
                tts_consumer_task = session.spawn_tracked_task(
                    self._run_tts_consumer(
                        session=session,
                        route=tts_route,
                        clause_queue=clause_queue,
                        tts_stopped_event=tts_stopped_event,
                        parent_token=token,
                        state=tts_state,
                        turn_id=handoff.turn_id,
                        response_id=response_id,
                        source_mode="llm_stream",
                        started_at=started,
                        language=handoff.language,
                        emit_end_event=False,
                    ),
                    name=f"tts-recv-{session.session_id}-{response_id}",
                )
                tts_state.tts_token.attach_task(tts_consumer_task)
            except Exception:
                if llm_permit is not None:
                    llm_permit.release()
                    llm_permit = None
                raise

        provider_gen: Optional[Any] = None
        stream_task: Optional[asyncio.Task[None]] = None
        stall_handle: Optional[asyncio.TimerHandle] = None
        pending_stall_put: Optional[asyncio.Task[bool]] = None
        stream_finished = False
        handoff_cancelled = False
        loop = asyncio.get_running_loop()

        def _cancel_stall_timer() -> None:
            nonlocal stall_handle
            if stall_handle is not None:
                stall_handle.cancel()
                stall_handle = None

        def _on_stall_timer() -> None:
            nonlocal stall_handle, buffer_deadline, pending_stall_put
            stall_handle = None
            if (
                stream_finished
                or stream_fallback_reason is not None
                or not self._is_active(session, token)
                or clause_buffer is None
                or clause_queue is None
                or tts_stopped_event is None
                or tts_stopped_event.is_set()
                or token.cancel_event.is_set()
            ):
                return
            partial = clause_buffer.flush_pending_on_timeout()
            buffer_deadline = None
            if not partial:
                return
            if not clause_queue.full() and pending_stall_put is None:
                try:
                    clause_queue.put_nowait(partial)
                    return
                except asyncio.QueueFull:
                    pass
            if pending_stall_put is None:
                pending_stall_put = loop.create_task(
                    _put_clause_or_stop(
                        clause_queue,
                        partial,
                        tts_stopped_event=tts_stopped_event,
                        cancel_event=token.cancel_event,
                    )
                )

        def _arm_stall_timer_if_needed() -> None:
            nonlocal buffer_deadline, stall_handle
            if clause_buffer is None or clause_buffer.pending_char_count == 0:
                buffer_deadline = None
                _cancel_stall_timer()
                return
            if (
                stream_finished
                or stream_fallback_reason is not None
                or not self._is_active(session, token)
                or (tts_stopped_event is not None and tts_stopped_event.is_set())
            ):
                _cancel_stall_timer()
                return
            if pending_stall_put is not None:
                return
            if buffer_deadline is None:
                buffer_deadline = time.perf_counter() + max_delay_s
            if stall_handle is None:
                stall_handle = loop.call_later(
                    max(0.0, buffer_deadline - time.perf_counter()),
                    _on_stall_timer,
                )

        async def _consume_llm_stream() -> None:
            nonlocal finish_reason, stream_fallback_reason, ttft_ms, token_index
            nonlocal pending_stall_put, stream_finished, buffer_deadline
            assert provider_gen is not None
            try:
                async for chunk in provider_gen:
                    if not self._is_active(session, token):
                        _cancel_stall_timer()
                        break
                    if chunk.finish_reason is not None:
                        finish_reason = chunk.finish_reason
                    if not chunk.text:
                        continue
                    san_res = sanitizer.feed(chunk.text)
                    if san_res.tripped_reason is not None:
                        stream_fallback_reason = san_res.tripped_reason
                        _cancel_stall_timer()
                        break
                    if san_res.emit_text:
                        enqueued = session.send_control_event(
                            "llm.token",
                            {"delta": san_res.emit_text, "index": token_index},
                            turn_id=handoff.turn_id,
                            response_id=response_id,
                            generation_id=token.generation_id,
                            fenced=True,
                            cancel_token=token,
                        )
                        if not enqueued:
                            _cancel_stall_timer()
                            if self._is_active(session, token):
                                stream_fallback_reason = "llm_downlink_backpressure"
                            break
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - stream_started) * 1000.0, 2)
                        accumulated_parts.append(san_res.emit_text)
                        if token.history_context is not None:
                            token.history_context.emitted_parts.append(san_res.emit_text)
                        token_index += 1
                        if (
                            clause_buffer is not None
                            and clause_queue is not None
                            and tts_stopped_event is not None
                        ):
                            if pending_stall_put is not None:
                                await asyncio.gather(pending_stall_put, return_exceptions=True)
                                pending_stall_put = None
                            if not self._is_active(session, token):
                                break
                            ready_clauses = clause_buffer.feed(san_res.emit_text)
                            if ready_clauses:
                                # Disarm stall timer across suspended puts so clauses stay FIFO (M31-G2-H2).
                                _cancel_stall_timer()
                                for clause in ready_clauses:
                                    await _put_clause_or_stop(
                                        clause_queue,
                                        clause,
                                        tts_stopped_event=tts_stopped_event,
                                        cancel_event=token.cancel_event,
                                    )
                            _arm_stall_timer_if_needed()
            finally:
                stream_finished = True
                buffer_deadline = None
                _cancel_stall_timer()

        try:
            provider_gen = active_llm_provider.stream_response(grounded_req, cancel_token=token)
            stream_task = asyncio.create_task(_consume_llm_stream())
            token.attach_task(stream_task)
            try:
                # Shield so raw handoff_task.cancel() wakes outer finally immediately for Gap G4
                # synchronous TTS stop BEFORE stream_task.cancel() unwinds a slow provider_gen finally.
                await asyncio.shield(stream_task)
            except asyncio.CancelledError:
                cur = asyncio.current_task()
                if (cur is not None and cur.cancelling() > 0) or not token.is_cancelled:
                    handoff_cancelled = True
                    raise
                # Only suppress when token.cancel() fired on an unattached direct caller (M31-G2-H1).

            if stream_fallback_reason is None and self._is_active(session, token):
                if pending_stall_put is not None:
                    await asyncio.gather(pending_stall_put, return_exceptions=True)
                    pending_stall_put = None
                if self._is_active(session, token):
                    tail_res = sanitizer.flush()
                    if tail_res.tripped_reason is not None:
                        stream_fallback_reason = tail_res.tripped_reason
                    elif tail_res.emit_text:
                        enqueued = session.send_control_event(
                            "llm.token",
                            {"delta": tail_res.emit_text, "index": token_index},
                            turn_id=handoff.turn_id,
                            response_id=response_id,
                            generation_id=token.generation_id,
                            fenced=True,
                            cancel_token=token,
                        )
                        if not enqueued:
                            if self._is_active(session, token):
                                stream_fallback_reason = "llm_downlink_backpressure"
                        else:
                            if ttft_ms is None:
                                ttft_ms = round((time.perf_counter() - stream_started) * 1000.0, 2)
                            accumulated_parts.append(tail_res.emit_text)
                            if token.history_context is not None:
                                token.history_context.emitted_parts.append(tail_res.emit_text)
                            token_index += 1
                            if (
                                clause_buffer is not None
                                and clause_queue is not None
                                and tts_stopped_event is not None
                            ):
                                for clause in clause_buffer.feed(tail_res.emit_text):
                                    await _put_clause_or_stop(
                                        clause_queue,
                                        clause,
                                        tts_stopped_event=tts_stopped_event,
                                        cancel_event=token.cancel_event,
                                    )
        except StreamingLLMError as exc:
            stream_fallback_reason = exc.code
            if llm_permit is not None and not token.is_cancelled:
                llm_permit.record_failure(
                    normalize_provider_error(
                        exc,
                        layer="llm",
                        provider=active_llm_provider_name,
                        partial_output_emitted=token_index > 0,
                    )
                )
            logger.warning(
                "Streaming LLM failed; falling back to deterministic summary",
                extra={
                    "event": "llm.stream_fallback",
                    "data": {
                        "code": exc.code,
                        "retryable": exc.retryable,
                        "status_code": exc.status_code,
                        "tokens_emitted": token_index,
                    },
                },
            )
        except asyncio.CancelledError:
            handoff_cancelled = True
            raise
        except Exception as exc:
            stream_fallback_reason = "llm_provider_error"
            if llm_permit is not None and not token.is_cancelled:
                llm_permit.record_failure(
                    normalize_provider_error(
                        exc,
                        layer="llm",
                        provider=active_llm_provider_name,
                        partial_output_emitted=token_index > 0,
                    )
                )
            logger.warning(
                "Unexpected streaming LLM exception; falling back to deterministic summary",
                extra={
                    "event": "llm.stream_fallback",
                    "data": {
                        "code": "llm_provider_error",
                        "error_type": type(exc).__name__,
                        "tokens_emitted": token_index,
                    },
                },
            )
        finally:
            stream_finished = True
            buffer_deadline = None
            _cancel_stall_timer()
            if llm_permit is not None and (handoff_cancelled or not self._is_active(session, token)):
                llm_permit.release()
            is_cancelled_exit = handoff_cancelled or not self._is_active(session, token)
            # Gap G4 / M25-M3: synchronously stop TTS token, signal sender stop, and cancel
            # consumer task BEFORE awaiting stream_task, pending_stall_put, or
            # provider_gen.aclose() so a slow SSE unwind/close can never delay TTS stop.
            if is_cancelled_exit:
                if tts_stopped_event is not None:
                    tts_stopped_event.set()
                if tts_state is not None:
                    tts_state.tts_token.cancel(token.reason or "cancelled")
                if tts_consumer_task is not None and not tts_consumer_task.done():
                    tts_consumer_task.cancel()
                logger.info(
                    "Streaming LLM cancelled",
                    extra={
                        "event": "llm.cancelled",
                        "data": {
                            "generation_id": token.generation_id,
                            "response_id": response_id,
                            "tokens_emitted": token_index,
                            "reason": token.reason or "cancelled",
                        },
                    },
                )
            if stream_task is not None and not stream_task.done():
                stream_task.cancel()
            if (
                pending_stall_put is not None
                and not pending_stall_put.done()
                and (is_cancelled_exit or stream_fallback_reason is not None)
            ):
                pending_stall_put.cancel()
            _stream_task = stream_task
            _pending_stall_put = pending_stall_put
            _provider_gen = provider_gen
            _tts_consumer_task = tts_consumer_task if is_cancelled_exit else None
            pending_stall_put = None
            if is_cancelled_exit:
                tts_consumer_task = None

            if _stream_task is not None and not _stream_task.done():
                _stream_task.add_done_callback(_retrieve_task_exception)
            if _pending_stall_put is not None and not _pending_stall_put.done():
                _pending_stall_put.add_done_callback(_retrieve_task_exception)
            if _tts_consumer_task is not None and not _tts_consumer_task.done():
                _tts_consumer_task.add_done_callback(_retrieve_task_exception)

            async def _outer_cleanup() -> None:
                if _stream_task is not None:
                    try:
                        await drain_tasks_shielded([_stream_task], timeout=0.4)
                    except Exception:
                        pass
                if _pending_stall_put is not None:
                    try:
                        await drain_tasks_shielded([_pending_stall_put], timeout=0.15)
                    except Exception:
                        pass
                if _provider_gen is not None:
                    try:
                        await asyncio.wait_for(_provider_gen.aclose(), timeout=0.25)
                    except Exception as exc:
                        logger.warning(
                            "Failed closing LLM provider generator",
                            extra={
                                "event": "llm.generator_close_error",
                                "data": {"error_type": type(exc).__name__},
                            },
                        )
                if _tts_consumer_task is not None:
                    try:
                        await drain_tasks_shielded([_tts_consumer_task], timeout=0.7)
                    except Exception:
                        pass

            try:
                await run_shielded_cleanup(_outer_cleanup(), timeout=1.8, suppress_exceptions=True)
            except asyncio.CancelledError:
                if llm_permit is not None:
                    llm_permit.release()
                if tts_stopped_event is not None:
                    tts_stopped_event.set()
                if tts_state is not None:
                    tts_state.tts_token.cancel(token.reason or "cancelled")
                if tts_consumer_task is not None and not tts_consumer_task.done():
                    tts_consumer_task.cancel()
                    tts_consumer_task.add_done_callback(_retrieve_task_exception)
                raise

        if not self._is_active(session, token):
            if llm_permit is not None:
                llm_permit.release()
            return

        full_text = "".join(accumulated_parts).strip()
        if stream_fallback_reason is None and not full_text:
            stream_fallback_reason = "llm_empty_output"

        if llm_permit is not None:
            if stream_fallback_reason is None:
                llm_permit.record_success()
            else:
                llm_permit.release()

        # Determine Case A vs Case B before emitting llm.response_end (M24-H4, M24-M8).
        case_a_retry = False
        if stream_fallback_reason is not None:
            if tts_consumer_task is not None and tts_state is not None and tts_route is not None:
                if not tts_state.tts_audio_started:
                    can_retry = (
                        not tts_state.tts_start_failed
                        and tts_state.tts_fallback_reason is None
                    )
                    # Case A: pre-audio fallback -> poison-discard old TTS session and re-synth if healthy.
                    tts_state.tts_token.cancel("llm_fallback_pre_audio_poisoned")
                    try:
                        await asyncio.gather(tts_consumer_task, return_exceptions=True)
                    except asyncio.CancelledError:
                        if not tts_consumer_task.done():
                            tts_consumer_task.cancel()
                        try:
                            await drain_tasks_shielded([tts_consumer_task], timeout=0.8)
                        except asyncio.CancelledError:
                            pass
                        raise
                    tts_consumer_task = None
                    case_a_retry = can_retry
                else:
                    # Case B: post-audio-start fallback -> purge queued hallucinated 0x02 frames.
                    if tts_state.tts_fallback_reason is None:
                        tts_state.tts_fallback_reason = "llm_fallback_after_audio_start"
                    tts_state.tts_token.cancel("llm_fallback_after_audio_start")
                    session.purge_stale_downlink()
                    try:
                        await asyncio.gather(tts_consumer_task, return_exceptions=True)
                    except asyncio.CancelledError:
                        if not tts_consumer_task.done():
                            tts_consumer_task.cancel()
                        try:
                            await drain_tasks_shielded([tts_consumer_task], timeout=0.8)
                        except asyncio.CancelledError:
                            pass
                        raise
                    tts_consumer_task = None
            end_payload = {
                "full_text": result.response_text,
                "provider": active_llm_provider_name,
                "ttft_ms": ttft_ms,
                "total_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "grounded": True,
                "fallback_used": True,
                "fallback_reason": stream_fallback_reason,
            }
        else:
            if (
                clause_buffer is not None
                and clause_queue is not None
                and tts_stopped_event is not None
                and tts_state is not None
            ):
                for tail_clause in clause_buffer.flush_final():
                    await _put_clause_or_stop(
                        clause_queue,
                        tail_clause,
                        tts_stopped_event=tts_stopped_event,
                        cancel_event=token.cancel_event,
                    )
                tts_state.text_truncated = clause_buffer.truncated
                await _put_clause_or_stop(
                    clause_queue,
                    None,
                    tts_stopped_event=tts_stopped_event,
                    cancel_event=token.cancel_event,
                )
            end_payload = {
                "full_text": full_text,
                "provider": active_llm_provider_name,
                "ttft_ms": ttft_ms,
                "total_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "grounded": True,
                "fallback_used": False,
            }
            if finish_reason is not None:
                end_payload["finish_reason"] = finish_reason

        session.send_control_event(
            "llm.response_end",
            end_payload,
            turn_id=handoff.turn_id,
            response_id=response_id,
            generation_id=token.generation_id,
            fenced=False,
            cancel_token=token,
        )
        if token.history_context is not None and self._is_active(session, token):
            token.history_context.llm_completed = True

        # Always await TTS completion before returning so _run_response_turn finally stays safe (M24-M1).
        if case_a_retry and tts_route is not None:
            await self._synthesize_deterministic_tts(
                session=session,
                route=tts_route,
                text=result.response_text,
                parent_token=token,
                turn_id=handoff.turn_id,
                response_id=response_id,
                started_at=started,
                language=handoff.language,
            )
        elif tts_consumer_task is not None and tts_state is not None and tts_route is not None:
            try:
                await asyncio.gather(tts_consumer_task, return_exceptions=True)
            except asyncio.CancelledError:
                if tts_stopped_event is not None:
                    tts_stopped_event.set()
                tts_state.tts_token.cancel(token.reason or "cancelled")
                if not tts_consumer_task.done():
                    tts_consumer_task.cancel()
                try:
                    await drain_tasks_shielded([tts_consumer_task], timeout=0.8)
                except asyncio.CancelledError:
                    pass
                raise
            self._emit_tts_audio_end(
                session=session,
                route=tts_route,
                parent_token=token,
                state=tts_state,
                turn_id=handoff.turn_id,
                response_id=response_id,
                started_at=started,
            )
        elif tts_state is not None and tts_route is not None:
            # Case B already awaited tts_consumer_task and purged stale audio above.
            self._emit_tts_audio_end(
                session=session,
                route=tts_route,
                parent_token=token,
                state=tts_state,
                turn_id=handoff.turn_id,
                response_id=response_id,
                started_at=started,
            )
        if token.history_context is not None and self._is_active(session, token):
            token.history_context.response_completed = True
