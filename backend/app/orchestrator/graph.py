"""Compiled LangGraph state machine for the Voice E-commerce Orchestrator."""

import asyncio
from datetime import datetime, timezone
import logging
import time
from typing import Literal, Optional

from langgraph.graph import END, START, StateGraph

from app.core.async_safety import drain_tasks_shielded

from app.agents.auth_agent import AuthAgent
from app.contracts.agent_contracts import (
    AgentError,
    AgentOutput,
    BaseSubAgent,
    DeliveryStatus,
    ExtractedEntities,
)
from app.core.config import Settings
from app.core.logging import set_session_id
from app.orchestrator.intent_classifier import IntentClassifier
from app.orchestrator.nodes import (
    OrchestratorNodes,
    UnimplementedSubAgent,
    _default_sub_action,
    apply_auth_update,
    determine_route,
    downgrade_expired_auth,
    format_interrupted_assistant_text,
)
from app.orchestrator.state import OrchestratorGraphState, OrchestratorResult, StreamingTurnOutcome
from app.services.otp import OTPDeliveryService
from app.services.session_store import (
    RedisSessionStore,
    SessionLockTimeoutError,
    SessionNotFoundError,
    SessionStoreError,
    SessionVersionConflictError,
)
from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.protocol import (
    TIER1_DETERMINISTIC_SUB_ACTIONS,
    resolve_effective_response_mode,
    validate_optimistic_commit,
)

logger = logging.getLogger(__name__)

_DOMAIN_INTENTS = frozenset({"order", "complaint", "refund"})
_TIER1_MUTATION_ACTIONS = TIER1_DETERMINISTIC_SUB_ACTIONS | frozenset({"raise", "create"})


def _is_tier1_state(route: str, state: OrchestratorGraphState) -> bool:
    """Classify whether a committed Phase 2 state is Tier 1 deterministic (matches GroundingPolicyEvaluator)."""
    if state.get("session_ended"):
        return True
    if state.get("resumed_from_auth") or route in (
        "auth",
        "auth_required",
        "otp_pending_guard",
        "goodbye",
    ):
        return True
    status = str(state.get("status") or "")
    if status == "clarification_limit":
        return True
    raw_sub = str(state.get("sub_action") or "").strip().lower()
    canonical_action = str(state.get("action_performed") or "").strip().lower()
    if raw_sub in _TIER1_MUTATION_ACTIONS or canonical_action in _TIER1_MUTATION_ACTIONS:
        return True
    intent = str(state.get("intent") or "")
    if route == "fallback" or intent in ("clarify", "out_of_scope"):
        if intent == "auth":
            return True
        return status not in ("needs_clarification", "out_of_scope")
    effective = resolve_effective_response_mode(
        requested_mode="llm_stream",
        route=route,
        intent=intent,
        sub_action=canonical_action or raw_sub or None,
        agent_name=str(state.get("agent_name") or ""),
        status=status,
    )
    return effective == "deterministic"


class OrchestratorGraph:
    """Compiles and executes the LangGraph orchestrator topology with single-writer Redis ownership."""

    def __init__(
        self,
        *,
        session_store: RedisSessionStore,
        classifier: IntentClassifier,
        settings: Settings,
        agents: Optional[dict[str, BaseSubAgent]] = None,
        otp_delivery: Optional[OTPDeliveryService] = None,
    ) -> None:
        self._session_store = session_store
        self._classifier = classifier
        self._settings = settings
        self._otp_delivery = otp_delivery
        self._agents: dict[str, BaseSubAgent] = {
            "auth": UnimplementedSubAgent("auth_agent"),
            "order": UnimplementedSubAgent("order_agent"),
            "complaint": UnimplementedSubAgent("complaint_agent"),
            "refund": UnimplementedSubAgent("refund_agent"),
        }
        if agents:
            self._agents.update(agents)

        self._nodes = OrchestratorNodes(
            session_store=session_store,
            classifier=classifier,
            settings=settings,
            agents=self._agents,
            otp_delivery=otp_delivery,
        )
        self._inflight_commits: set[asyncio.Task[StreamingTurnOutcome]] = set()
        self._graph = self._compile_graph()

    async def wait_for_inflight_commits(self, timeout: float = 5.0) -> None:
        """Wait briefly for any shielded Phase 2 commit tasks before Redis/DB teardown."""
        pending = [t for t in list(self._inflight_commits) if not t.done()]
        if not pending:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            pass

    def register_agent(self, intent: str, agent: BaseSubAgent) -> None:
        """Register or replace a stateless sub-agent implementation at startup."""
        self._agents[intent] = agent

    def _compile_graph(self):
        graph = StateGraph(OrchestratorGraphState)

        graph.add_node("load_session", self._nodes.load_session_node)
        graph.add_node("classify_intent", self._nodes.classify_intent_node)
        graph.add_node("otp_pending_guard", self._nodes.otp_pending_guard_node)
        graph.add_node("auth_required", self._nodes.auth_required_node)
        graph.add_node("auth_agent", self._nodes.auth_agent_node)
        graph.add_node("order_agent", self._nodes.order_agent_node)
        graph.add_node("complaint_agent", self._nodes.complaint_agent_node)
        graph.add_node("refund_agent", self._nodes.refund_agent_node)
        graph.add_node("fallback", self._nodes.fallback_node)
        graph.add_node("goodbye", self._nodes.goodbye_node)
        graph.add_node("persist_session", self._nodes.persist_session_node)

        graph.add_edge(START, "load_session")
        graph.add_edge("load_session", "classify_intent")

        graph.add_conditional_edges(
            "classify_intent",
            self._nodes.route_after_classification,
            {
                "otp_pending_guard": "otp_pending_guard",
                "auth_required": "auth_required",
                "auth": "auth_agent",
                "order": "order_agent",
                "complaint": "complaint_agent",
                "refund": "refund_agent",
                "fallback": "fallback",
                "goodbye": "goodbye",
            },
        )

        graph.add_conditional_edges(
            "auth_agent",
            self._nodes.route_after_auth,
            {
                "order": "order_agent",
                "complaint": "complaint_agent",
                "refund": "refund_agent",
                "persist": "persist_session",
            },
        )

        graph.add_edge("otp_pending_guard", "persist_session")
        graph.add_edge("auth_required", "persist_session")
        graph.add_edge("order_agent", "persist_session")
        graph.add_edge("complaint_agent", "persist_session")
        graph.add_edge("refund_agent", "persist_session")
        graph.add_edge("fallback", "persist_session")
        graph.add_edge("goodbye", "persist_session")
        graph.add_edge("persist_session", END)

        return graph.compile()

    async def run_turn(self, session_id: str, transcript: str) -> OrchestratorResult:
        """Execute one serialized voice turn for an active session."""
        started = time.perf_counter()
        async with self._session_store.session_lock(session_id):
            final_state = await self._graph.ainvoke(
                {
                    "session_id": session_id,
                    "user_transcript": transcript,
                }
            )
        latencies = dict(final_state.get("stage_latencies") or {})
        latencies["orchestrator_total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)

        return OrchestratorResult(
            session_id=session_id,
            response_text=final_state["response_text"],
            intent=final_state["intent"],
            sub_action=final_state.get("sub_action"),
            agent_name=final_state["agent_name"],
            status=final_state["status"],
            session_ended=bool(final_state.get("session_ended", False)),
            structured_data=dict(final_state.get("structured_data") or {}),
            latency_ms=latencies,
            error=final_state.get("error"),
        )

    async def run_streaming_turn_commit(
        self,
        session_id: str,
        transcript: str,
        *,
        cancel_token: TurnCancellationToken,
        response_id: Optional[str] = None,
    ) -> StreamingTurnOutcome:
        """Execute Phase 1 (unlocked classify) and Phase 2 (short shielded CAS commit)."""
        set_session_id(session_id)
        started = time.perf_counter()
        latencies: dict[str, float] = {}

        if cancel_token.is_cancelled:
            return StreamingTurnOutcome(committed=False, superseded_reason="cancelled", latency_ms=latencies)

        # Phase 1 — UNLOCKED snapshot read + pure-LLM intent classification
        t_read = time.perf_counter()
        snapshot = await self._session_store.get_session(session_id)
        latencies["redis_read_ms"] = round((time.perf_counter() - t_read) * 1000.0, 2)
        if snapshot is None or snapshot.status != "active":
            return StreamingTurnOutcome(committed=False, superseded_reason="session_ended", latency_ms=latencies)

        # Capture base_meta BEFORE downgrading expired auth on local classifier copy (H-3).
        base_meta = snapshot.to_snapshot_meta()
        classifier_snapshot = snapshot.model_copy(deep=True)
        downgrade_expired_auth(classifier_snapshot)

        t_classify = time.perf_counter()
        classify_task = asyncio.create_task(self._classifier.classify(transcript, classifier_snapshot))
        cancel_wait_task = asyncio.create_task(cancel_token.cancel_event.wait())
        drain_deadline: Optional[float] = None
        try:
            done, pending = await asyncio.wait(
                {classify_task, cancel_wait_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                drain_deadline = time.monotonic() + 1.5
                remaining = max(0.0, drain_deadline - time.monotonic())
                await drain_tasks_shielded(list(pending), timeout=remaining)

            if cancel_wait_task in done and cancel_token.is_cancelled:
                return StreamingTurnOutcome(
                    committed=False,
                    superseded_reason="cancelled",
                    latency_ms=latencies,
                )
            classification = classify_task.result()
        except asyncio.CancelledError:
            unfinished = [t for t in (classify_task, cancel_wait_task) if not t.done()]
            for task in unfinished:
                task.cancel()
            if unfinished:
                if drain_deadline is None:
                    drain_deadline = time.monotonic() + 1.5
                remaining = max(0.0, drain_deadline - time.monotonic())
                try:
                    await drain_tasks_shielded(unfinished, timeout=remaining)
                except asyncio.CancelledError:
                    pass
            if cancel_token.is_cancelled:
                return StreamingTurnOutcome(
                    committed=False,
                    superseded_reason="cancelled",
                    latency_ms=latencies,
                )
            raise
        latencies["llm_routing_ms"] = round((time.perf_counter() - t_classify) * 1000.0, 2)

        if cancel_token.is_cancelled:
            return StreamingTurnOutcome(committed=False, superseded_reason="cancelled", latency_ms=latencies)

        # Phase 2 — SHORT LOCKED optimistic validation + shielded commit
        async def _execute_phase2_commit() -> StreamingTurnOutcome:
            async with self._session_store.session_lock(
                session_id,
                ttl_seconds=self._settings.streaming_session_lock_ttl_seconds,
                wait_timeout=self._settings.streaming_session_lock_wait_seconds,
            ):
                latest = await self._session_store.get_session(session_id)
                can_commit, reason, expected_cas_version = validate_optimistic_commit(
                    base=base_meta,
                    latest=latest.to_snapshot_meta() if latest is not None else None,
                )
                if not can_commit or latest is None or expected_cas_version is None:
                    return StreamingTurnOutcome(
                        committed=False,
                        superseded_reason=reason,
                        latency_ms=latencies,
                    )

                if cancel_token.is_cancelled:
                    return StreamingTurnOutcome(
                        committed=False,
                        superseded_reason="cancelled",
                        latency_ms=latencies,
                    )

                downgrade_expired_auth(latest)
                route = determine_route(classification, latest, self._settings, transcript)
                logger.info(
                    "Orchestrator routed streaming utterance",
                    extra={
                        "event": "orchestrator.routed",
                        "data": {
                            "intent": classification.intent,
                            "sub_action": classification.sub_action,
                            "confidence": classification.confidence,
                            "route": route,
                            "is_ambiguous": classification.is_ambiguous,
                        },
                    },
                )
                state: OrchestratorGraphState = {
                    "session_id": session_id,
                    "user_transcript": transcript,
                    "session_state": latest,
                    "classification": classification,
                    "route": route,
                    "response_id": response_id,
                    "resumed_from_auth": False,
                    "auth_prefix": "",
                    "session_ended": False,
                    "stage_latencies": latencies,
                }
                if route == "otp_pending_guard":
                    state.update(await self._nodes.otp_pending_guard_node(state))
                elif route == "auth_required":
                    state.update(await self._nodes.auth_required_node(state))
                elif route == "auth":
                    state.update(await self._nodes.auth_agent_node(state))
                    next_route = self._nodes.route_after_auth(state)
                    if next_route == "order":
                        state.update(await self._nodes.order_agent_node(state))
                    elif next_route == "complaint":
                        state.update(await self._nodes.complaint_agent_node(state))
                    elif next_route == "refund":
                        state.update(await self._nodes.refund_agent_node(state))
                elif route == "order":
                    state.update(await self._nodes.order_agent_node(state))
                elif route == "complaint":
                    state.update(await self._nodes.complaint_agent_node(state))
                elif route == "refund":
                    state.update(await self._nodes.refund_agent_node(state))
                elif route == "goodbye":
                    state.update(await self._nodes.goodbye_node(state))
                else:
                    state.update(await self._nodes.fallback_node(state))

                # Pre-CAS atomic cancellation reconciliation (M25 H2 / D1 / D2):
                # Sub-agent DB/OTP outcome is preserved untouched; only history metadata is stamped.
                history_pre_stamped = False
                if cancel_token.is_cancelled and not state.get("session_ended"):
                    is_otp_guard = route == "otp_pending_guard"
                    is_tier1 = _is_tier1_state(route, state)
                    state["history_assistant_text"] = format_interrupted_assistant_text(
                        is_tier1_policy=is_tier1,
                        is_otp_pending_guard=is_otp_guard,
                        base_text=str(state.get("response_text") or ""),
                    )
                    state["assistant_delivery_status"] = "cancelled_before_output"
                    history_pre_stamped = True

                try:
                    persist_patch = await self._nodes.persist_session_state(
                        state,
                        expected_cas_version=expected_cas_version,
                    )
                    state.update(persist_patch)
                except SessionVersionConflictError as exc:
                    return StreamingTurnOutcome(
                        committed=False,
                        superseded_reason=exc.reason,
                        latency_ms=dict(state.get("stage_latencies") or latencies),
                    )
                except SessionNotFoundError:
                    if route == "auth" and self._otp_delivery is not None:
                        self._otp_delivery.clear_dev_otp(session_id)
                    return StreamingTurnOutcome(
                        committed=False,
                        superseded_reason="session_ended",
                        latency_ms=dict(state.get("stage_latencies") or latencies),
                    )

                final_latencies = dict(state.get("stage_latencies") or latencies)
                final_latencies["orchestrator_total_ms"] = round(
                    (time.perf_counter() - started) * 1000.0, 2
                )
                session_ended = bool(state.get("session_ended", False))
                committed_session = state["session_state"]
                result = OrchestratorResult(
                    session_id=session_id,
                    response_text=state["response_text"],
                    intent=state["intent"],
                    sub_action=state.get("sub_action"),
                    agent_name=state["agent_name"],
                    status=state["status"],
                    session_ended=session_ended,
                    structured_data=dict(state.get("structured_data") or {}),
                    latency_ms=final_latencies,
                    error=state.get("error"),
                )
                return StreamingTurnOutcome(
                    committed=True,
                    result=result,
                    route=route,
                    action_performed=state.get("action_performed"),
                    resumed_from_auth=bool(state.get("resumed_from_auth", False)),
                    state_version=None if session_ended else committed_session.state_version,
                    is_authenticated=committed_session.auth.is_valid_otp_session(),
                    history_pre_stamped=history_pre_stamped,
                    latency_ms=final_latencies,
                )

        # True asyncio shielding: sub-agent side effects + Redis CAS commit cannot be aborted
        # mid-flight by either token cancellation or raw asyncio.Task.cancel() (C-4).
        commit_task = asyncio.create_task(_execute_phase2_commit())
        self._inflight_commits.add(commit_task)
        commit_task.add_done_callback(self._inflight_commits.discard)
        cancelled_externally = False
        while not commit_task.done():
            try:
                await asyncio.shield(commit_task)
            except asyncio.CancelledError:
                cancelled_externally = True
        outcome = commit_task.result()
        if cancelled_externally and not cancel_token.is_cancelled:
            raise asyncio.CancelledError
        return outcome

    async def patch_interrupted_response_history(
        self,
        *,
        session_id: str,
        response_id: Optional[str],
        delivery_status: Literal["interrupted", "cancelled_before_output"],
        patched_content: str,
        lock_wait_timeout: float = 0.3,
    ) -> str:
        """Response-ID-anchored CAS history patch under mandatory `session_lock`.

        Never mutates `turn_count`, `auth`, `context`, or `last_agent_result`, and never
        calls `downgrade_expired_auth()`. Returns an outcome label and never raises.
        """
        prefix_chars = len(patched_content)

        def _log_outcome(outcome: str) -> str:
            logger.info(
                "History interruption patch completed",
                extra={
                    "event": "history.interruption_patched",
                    "data": {
                        "response_id": response_id,
                        "delivery_status": delivery_status,
                        "prefix_chars": prefix_chars,
                        "outcome": outcome,
                    },
                },
            )
            return outcome

        if not response_id:
            return _log_outcome("skipped_missing")

        try:
            async with self._session_store.session_lock(
                session_id,
                ttl_seconds=5,
                wait_timeout=lock_wait_timeout,
            ):
                latest = await self._session_store.get_session(session_id)
                if latest is None or latest.status != "active":
                    return _log_outcome("skipped_ended")

                target_turn = None
                for turn in reversed(latest.conversation_history):
                    if turn.role == "assistant" and turn.response_id == response_id:
                        target_turn = turn
                        break
                if target_turn is None:
                    return _log_outcome("skipped_missing")
                if target_turn.delivery_status != "completed":
                    return _log_outcome("skipped_already_patched")

                typed_status: DeliveryStatus = delivery_status
                target_turn.content = patched_content
                target_turn.delivery_status = typed_status

                await self._session_store.save_session_cas(
                    latest,
                    expected_version=latest.state_version,
                )
                return _log_outcome("patched")
        except SessionNotFoundError:
            return _log_outcome("skipped_ended")
        except SessionVersionConflictError:
            return _log_outcome("cas_conflict")
        except (SessionLockTimeoutError, SessionStoreError):
            return _log_outcome("timeout")

    async def _save_session_cas_or_clear_otp(
        self,
        session_state,
        *,
        expected_version: int,
    ) -> None:
        session_id = session_state.session_id
        try:
            await self._session_store.save_session_cas(
                session_state, expected_version=expected_version
            )
        except SessionNotFoundError:
            if self._otp_delivery is not None:
                self._otp_delivery.clear_dev_otp(session_id)
            raise
        except SessionVersionConflictError as exc:
            if self._otp_delivery is not None:
                self._otp_delivery.clear_dev_otp(session_id)
            if exc.reason == "session_ended":
                raise SessionNotFoundError(session_id) from exc
            raise

    async def verify_otp_for_session(
        self,
        session_id: str,
        otp_code: str,
        *,
        now: Optional[datetime] = None,
    ) -> OrchestratorResult:
        """Verify a typed 6-digit OTP under the session mutex and auto-resume pending intent."""
        set_session_id(session_id)
        started = time.perf_counter()
        latencies: dict[str, float] = {}
        current_time = now or datetime.now(timezone.utc)

        async with self._session_store.session_lock(session_id):
            t_read = time.perf_counter()
            session_state = await self._session_store.get_session(session_id)
            latencies["redis_read_ms"] = round((time.perf_counter() - t_read) * 1000.0, 2)
            if session_state is None or session_state.status != "active":
                if self._otp_delivery is not None:
                    self._otp_delivery.clear_dev_otp(session_id)
                raise SessionNotFoundError(session_id)
            loaded_version = session_state.state_version

            auth_agent = self._agents.get("auth")
            if not isinstance(auth_agent, AuthAgent):
                raise RuntimeError("AuthAgent is not registered in OrchestratorGraph.")

            challenge = session_state.auth.otp_challenge
            mobile_hmac = challenge.mobile_hmac if challenge is not None else None

            if mobile_hmac and await self._session_store.is_otp_failure_locked(
                mobile_hmac, max_failures=self._settings.otp_max_failures_per_window
            ):
                session_state.auth.auth_stage = "locked"
                session_state.auth.otp_challenge = None
                if self._otp_delivery is not None:
                    self._otp_delivery.clear_dev_otp(session_id)
                t_write = time.perf_counter()
                await self._save_session_cas_or_clear_otp(
                    session_state, expected_version=loaded_version
                )
                latencies["redis_write_ms"] = round((time.perf_counter() - t_write) * 1000.0, 2)
                latencies["orchestrator_total_ms"] = round(
                    (time.perf_counter() - started) * 1000.0, 2
                )
                return OrchestratorResult(
                    session_id=session_id,
                    response_text=(
                        "Verification is temporarily locked due to too many failed attempts. "
                        "Please try again later."
                    ),
                    intent="auth",
                    sub_action="verify_otp",
                    agent_name="orchestrator",
                    status="business_rule_violation",
                    session_ended=False,
                    structured_data={"locked": True},
                    latency_ms=latencies,
                    error=AgentError(
                        code="auth_locked",
                        message="Cross-session OTP verification lockout active.",
                        retryable=False,
                    ),
                )

            t_agent = time.perf_counter()
            try:
                output = await auth_agent.verify_typed_otp(
                    session_id=session_id,
                    otp_code=otp_code,
                    auth_context=session_state.to_auth_context(),
                    now=current_time,
                )
            except Exception as exc:
                logger.exception(
                    "Auth sub-agent failed unexpectedly during OTP verification",
                    extra={"event": "agent.error", "data": {"agent": "auth_agent", "error": str(exc)}},
                )
                output = AgentOutput(
                    agent_name="auth_agent",
                    action_performed="verify_otp",
                    status="error",
                    customer_response=(
                        "I ran into a temporary issue while verifying your code. "
                        "Please try again in a moment."
                    ),
                    error=AgentError(
                        code="agent_internal_error",
                        message="Unexpected authentication verification error.",
                        retryable=True,
                    ),
                )
            latencies["agent_ms"] = round((time.perf_counter() - t_agent) * 1000.0, 2)

            if output.context_updates.auth_update is not None:
                apply_auth_update(session_state, output.context_updates.auth_update)

            # Update cross-session failure counters strictly from backend result.
            if mobile_hmac:
                if output.status == "success":
                    await self._session_store.clear_otp_failures(mobile_hmac)
                elif output.error and output.error.code in ("invalid_otp", "auth_locked"):
                    cross_locked, _ = await self._session_store.record_otp_failure(
                        mobile_hmac,
                        max_failures=self._settings.otp_max_failures_per_window,
                        window_seconds=self._settings.otp_rate_limit_window_seconds,
                    )
                    if cross_locked and session_state.auth.auth_stage != "locked":
                        session_state.auth.auth_stage = "locked"
                        session_state.auth.otp_challenge = None
                        if self._otp_delivery is not None:
                            self._otp_delivery.clear_dev_otp(session_id)
                        output.status = "business_rule_violation"
                        output.customer_response = (
                            "Verification is temporarily locked due to too many failed attempts. "
                            "Please try again later."
                        )
                        output.structured_data = {"locked": True, "attempts_remaining": 0}
                        output.error = AgentError(
                            code="auth_locked",
                            message="Cross-session OTP verification lockout active.",
                            retryable=False,
                        )

            logger.info(
                "Typed OTP verification completed",
                extra={
                    "event": "auth.otp_verify",
                    "data": {
                        "status": output.status,
                        "error_code": output.error.code if output.error else None,
                    },
                },
            )

            # Auto-resume paused domain intent on verified OTP.
            result_intent = "auth"
            result_sub_action: Optional[str] = "verify_otp"
            result_agent = output.agent_name
            result_status = output.status
            result_text = output.customer_response
            result_data = dict(output.structured_data)
            result_error = output.error

            pending_intent = session_state.context.pending_intent
            if (
                output.status == "success"
                and session_state.auth.is_valid_otp_session(current_time)
                and pending_intent in _DOMAIN_INTENTS
            ):
                entities = ExtractedEntities.model_validate(
                    session_state.context.pending_entities or {}
                )
                pending_sub = session_state.context.pending_sub_action or _default_sub_action(
                    pending_intent, entities
                )
                pending_utterance = (
                    session_state.context.pending_user_utterance or f"{pending_intent} {pending_sub}"
                )
                session_state.context.pending_intent = None
                session_state.context.pending_sub_action = None
                session_state.context.pending_user_utterance = None
                session_state.context.pending_entities = None

                auth_prefix = f"{output.customer_response.rstrip()} "
                domain_out = await self._nodes.execute_domain_agent(
                    session_state=session_state,
                    domain=pending_intent,  # type: ignore[arg-type]
                    entities=entities,
                    sub_action=pending_sub,
                    transcript=pending_utterance,
                    auth_prefix=auth_prefix,
                    stage_latencies=latencies,
                )
                result_intent = domain_out["intent"]
                result_sub_action = domain_out["sub_action"]
                result_agent = domain_out["agent_name"]
                result_status = domain_out["status"]
                result_text = domain_out["response_text"]
                # Preserve verified customer metadata alongside resumed domain data for UI context strip
                result_data = {
                    **{
                        k: v
                        for k, v in output.structured_data.items()
                        if k in ("customer_name", "mobile_number_masked")
                    },
                    **domain_out["structured_data"],
                }
                result_error = domain_out["error"]
                latencies = domain_out["stage_latencies"]

            session_state.context.active_intent = result_intent
            session_state.context.active_action = result_sub_action
            session_state.last_agent_result = {
                "agent_name": result_agent,
                "status": result_status,
                "intent": result_intent,
                "sub_action": result_sub_action,
            }
            # Never store plaintext OTP in conversation_history
            session_state.append_turn(
                "[Entered verification code]",
                result_text,
                max_messages=self._settings.max_history_messages,
            )

            t_write = time.perf_counter()
            await self._save_session_cas_or_clear_otp(
                session_state, expected_version=loaded_version
            )
            latencies["redis_write_ms"] = round((time.perf_counter() - t_write) * 1000.0, 2)
            latencies["orchestrator_total_ms"] = round(
                (time.perf_counter() - started) * 1000.0, 2
            )

            return OrchestratorResult(
                session_id=session_id,
                response_text=result_text,
                intent=result_intent,
                sub_action=result_sub_action,
                agent_name=result_agent,
                status=result_status,
                session_ended=False,
                structured_data=result_data,
                latency_ms=latencies,
                error=result_error,
            )

    async def resend_otp_for_session(
        self,
        session_id: str,
        *,
        now: Optional[datetime] = None,
    ) -> OrchestratorResult:
        """Rotate and resend an OTP challenge under session lock with cooldown & rate limits."""
        set_session_id(session_id)
        started = time.perf_counter()
        latencies: dict[str, float] = {}
        current_time = now or datetime.now(timezone.utc)

        async with self._session_store.session_lock(session_id):
            t_read = time.perf_counter()
            session_state = await self._session_store.get_session(session_id)
            latencies["redis_read_ms"] = round((time.perf_counter() - t_read) * 1000.0, 2)
            if session_state is None or session_state.status != "active":
                if self._otp_delivery is not None:
                    self._otp_delivery.clear_dev_otp(session_id)
                raise SessionNotFoundError(session_id)
            loaded_version = session_state.state_version

            auth_agent = self._agents.get("auth")
            if not isinstance(auth_agent, AuthAgent):
                raise RuntimeError("AuthAgent is not registered in OrchestratorGraph.")

            challenge = session_state.auth.otp_challenge
            mobile_hmac = challenge.mobile_hmac if challenge is not None else None

            if mobile_hmac and await self._session_store.is_otp_failure_locked(
                mobile_hmac, max_failures=self._settings.otp_max_failures_per_window
            ):
                session_state.auth.auth_stage = "locked"
                session_state.auth.otp_challenge = None
                if self._otp_delivery is not None:
                    self._otp_delivery.clear_dev_otp(session_id)
                await self._save_session_cas_or_clear_otp(
                    session_state, expected_version=loaded_version
                )
                latencies["orchestrator_total_ms"] = round(
                    (time.perf_counter() - started) * 1000.0, 2
                )
                return OrchestratorResult(
                    session_id=session_id,
                    response_text=(
                        "Verification is temporarily locked due to too many failed attempts. "
                        "Please try again later."
                    ),
                    intent="auth",
                    sub_action="resend_otp",
                    agent_name="orchestrator",
                    status="business_rule_violation",
                    session_ended=False,
                    structured_data={"locked": True},
                    latency_ms=latencies,
                    error=AgentError(
                        code="auth_locked",
                        message="Cross-session OTP verification lockout active.",
                        retryable=False,
                    ),
                )

            # Only count cross-session send throttle if challenge is past cooldown and under max resends
            cooldown_elapsed = (
                challenge is not None
                and (current_time - challenge.sent_at).total_seconds()
                >= self._settings.otp_resend_cooldown_seconds
                and challenge.resend_count < self._settings.otp_max_resends
            )
            if mobile_hmac and cooldown_elapsed:
                send_allowed, _ = await self._session_store.check_and_increment_otp_send(
                    mobile_hmac,
                    max_sends=self._settings.otp_max_sends_per_window,
                    window_seconds=self._settings.otp_rate_limit_window_seconds,
                )
                if not send_allowed:
                    latencies["orchestrator_total_ms"] = round(
                        (time.perf_counter() - started) * 1000.0, 2
                    )
                    return OrchestratorResult(
                        session_id=session_id,
                        response_text=(
                            "Too many verification codes have been requested recently. "
                            "Please wait a few minutes before trying again."
                        ),
                        intent="auth",
                        sub_action="resend_otp",
                        agent_name="orchestrator",
                        status="business_rule_violation",
                        session_ended=False,
                        structured_data={"rate_limited": True},
                        latency_ms=latencies,
                        error=AgentError(
                            code="otp_rate_limited",
                            message="OTP send rate limit exceeded.",
                            retryable=True,
                        ),
                    )

            t_agent = time.perf_counter()
            try:
                output = await auth_agent.resend_otp(
                    session_id=session_id,
                    auth_context=session_state.to_auth_context(),
                    now=current_time,
                )
            except Exception as exc:
                logger.exception(
                    "Auth sub-agent failed unexpectedly during OTP resend",
                    extra={"event": "agent.error", "data": {"agent": "auth_agent", "error": str(exc)}},
                )
                output = AgentOutput(
                    agent_name="auth_agent",
                    action_performed="resend_otp",
                    status="error",
                    customer_response=(
                        "I ran into a temporary issue while sending a new verification code. "
                        "Please try again in a moment."
                    ),
                    error=AgentError(
                        code="agent_internal_error",
                        message="Unexpected authentication resend error.",
                        retryable=True,
                    ),
                )
            latencies["agent_ms"] = round((time.perf_counter() - t_agent) * 1000.0, 2)

            if output.context_updates.auth_update is not None:
                apply_auth_update(session_state, output.context_updates.auth_update)

            t_write = time.perf_counter()
            await self._save_session_cas_or_clear_otp(
                session_state, expected_version=loaded_version
            )
            latencies["redis_write_ms"] = round((time.perf_counter() - t_write) * 1000.0, 2)
            latencies["orchestrator_total_ms"] = round(
                (time.perf_counter() - started) * 1000.0, 2
            )

            return OrchestratorResult(
                session_id=session_id,
                response_text=output.customer_response,
                intent="auth",
                sub_action="resend_otp",
                agent_name=output.agent_name,
                status=output.status,
                session_ended=False,
                structured_data=dict(output.structured_data),
                latency_ms=latencies,
                error=output.error,
            )
