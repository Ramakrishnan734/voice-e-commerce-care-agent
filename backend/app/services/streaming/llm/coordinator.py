"""Response lifecycle coordinator bridging STT handoffs to grounded LLM streaming over WS."""

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Optional

from app.core.config import Settings
from app.core.logging import set_stream_context
from app.orchestrator.graph import OrchestratorGraph
from app.services.session_store import SessionLockTimeoutError, SessionStoreError
from app.services.streaming.lifecycle import StreamLifecycleState, TurnCancellationToken
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import StreamingLLMError
from app.services.streaming.llm.grounding import (
    GroundedStreamRequest,
    GroundingContextBuilder,
    GroundingPolicyEvaluator,
    StreamOutputSanitizer,
)
from app.services.streaming.protocol import WS_CLOSE_NORMAL
from app.services.streaming.stt.events import STTTranscriptHandoff

if TYPE_CHECKING:
    from app.services.streaming.session_manager import StreamingSession

logger = logging.getLogger(__name__)

_UNCLEAR_AUDIO_PROMPT = "I didn't catch that clearly. Could you please repeat?"


class StreamingResponseCoordinator:
    """Coordinates split-lock orchestration, Tier 1/2 grounding, and ordered WS text streaming."""

    def __init__(
        self,
        *,
        orchestrator: OrchestratorGraph,
        llm_provider: StreamingLLMProvider,
        settings: Settings,
        policy_evaluator: Optional[GroundingPolicyEvaluator] = None,
        context_builder: Optional[GroundingContextBuilder] = None,
    ) -> None:
        self._orchestrator = orchestrator
        self._llm_provider = llm_provider
        self._settings = settings
        self._policy_evaluator = policy_evaluator or GroundingPolicyEvaluator()
        self._context_builder = context_builder or GroundingContextBuilder(
            max_context_chars=settings.llm_stream_max_context_chars
        )

    @property
    def is_llm_streaming_ready(self) -> bool:
        return bool(self._settings.streaming_llm_enabled and self._llm_provider.is_configured)

    @property
    def model_name(self) -> Optional[str]:
        return self._llm_provider.model_name if self.is_llm_streaming_ready else None

    def _is_active(self, session: "StreamingSession", token: TurnCancellationToken) -> bool:
        return not token.is_cancelled and session.state not in (
            StreamLifecycleState.ENDED,
            StreamLifecycleState.CLOSED,
        )

    async def handle_transcript_handoff(
        self,
        *,
        session: "StreamingSession",
        handoff: STTTranscriptHandoff,
        response_id: str,
        token: TurnCancellationToken,
    ) -> None:
        """Process one finalized STT handoff into ordered v2.0 WS response events."""
        set_stream_context(
            session_id=session.session_id,
            turn_id=handoff.turn_id,
            response_id=response_id,
            generation_id=token.generation_id,
        )
        started = time.perf_counter()
        if not self._is_active(session, token):
            return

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
            return

        # Phase 1 + Phase 2 split-lock commit (uses internal raw_text for spoken mobile OTP auth).
        try:
            outcome = await self._orchestrator.run_streaming_turn_commit(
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

        # If cancelled while committing, response.interrupted was already emitted by canceller.
        if not self._is_active(session, token):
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

        decision = self._policy_evaluator.evaluate(
            session.response_mode,  # type: ignore[arg-type]
            outcome,
            streaming_llm_enabled=self._settings.streaming_llm_enabled,
            provider_configured=self._llm_provider.is_configured,
        )

        effective_mode = decision.effective_mode
        fallback_used = False
        fallback_reason: Optional[str] = None
        grounded_req: Optional[GroundedStreamRequest] = None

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

        # Priority lifecycle frames use fenced=False + cancel_token=token so downlink backpressure
        # evicts older fenced tokens instead of dropping headers/terminals while cancellation still
        # suppresses stale frames cleanly (H1).
        session.send_control_event(
            "turn.agent_result",
            agent_payload,
            turn_id=handoff.turn_id,
            response_id=response_id,
            generation_id=token.generation_id,
            fenced=False,
            cancel_token=token,
        )

        if effective_mode == "deterministic" or grounded_req is None:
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
                end_payload: dict[str, Any] = {
                    "full_text": result.response_text,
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
            if result.session_ended:
                # Lock out new_turn supersession while draining goodbye frames (M3).
                session.begin_goodbye_drain(token)
                await session.drain_downlink(timeout=0.5)
                if session.state not in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED):
                    session.request_close(WS_CLOSE_NORMAL, "goodbye", emit_ended=True)
            return

        # Tier 2 — Grounded token streaming
        stream_started = time.perf_counter()
        start_ok = session.send_control_event(
            "llm.response_start",
            {"mode": "llm_stream", "model": self._llm_provider.model_name},
            turn_id=handoff.turn_id,
            response_id=response_id,
            generation_id=token.generation_id,
            fenced=False,
            cancel_token=token,
        )
        if not start_ok:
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

        provider_gen = self._llm_provider.stream_response(grounded_req, cancel_token=token)
        try:
            async for chunk in provider_gen:
                if not self._is_active(session, token):
                    return
                if chunk.finish_reason is not None:
                    finish_reason = chunk.finish_reason
                if not chunk.text:
                    continue
                san_res = sanitizer.feed(chunk.text)
                if san_res.tripped_reason is not None:
                    stream_fallback_reason = san_res.tripped_reason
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
                        if not self._is_active(session, token):
                            return
                        stream_fallback_reason = "llm_downlink_backpressure"
                        break
                    # Record ttft_ms ONLY after the first visible token is successfully enqueued (L2).
                    if ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - stream_started) * 1000.0, 2)
                    accumulated_parts.append(san_res.emit_text)
                    token_index += 1

            if stream_fallback_reason is None and self._is_active(session, token):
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
                        if not self._is_active(session, token):
                            return
                        stream_fallback_reason = "llm_downlink_backpressure"
                    else:
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - stream_started) * 1000.0, 2)
                        accumulated_parts.append(tail_res.emit_text)
                        token_index += 1
        except StreamingLLMError as exc:
            stream_fallback_reason = exc.code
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
            raise
        except Exception as exc:
            stream_fallback_reason = "llm_provider_error"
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
            try:
                await provider_gen.aclose()
            except Exception as exc:
                logger.warning(
                    "Failed closing LLM provider generator",
                    extra={"event": "llm.generator_close_error", "data": {"error_type": type(exc).__name__}},
                )

        if not self._is_active(session, token):
            return

        full_text = "".join(accumulated_parts).strip()
        if stream_fallback_reason is None and not full_text:
            stream_fallback_reason = "llm_empty_output"

        total_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if stream_fallback_reason is not None:
            end_payload = {
                "full_text": result.response_text,
                "ttft_ms": ttft_ms,
                "total_ms": total_ms,
                "grounded": True,
                "fallback_used": True,
                "fallback_reason": stream_fallback_reason,
            }
        else:
            end_payload = {
                "full_text": full_text,
                "ttft_ms": ttft_ms,
                "total_ms": total_ms,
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
