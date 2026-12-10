"""Compiled LangGraph state machine for the Voice E-commerce Orchestrator."""

from datetime import datetime, timezone
import logging
import time
from typing import Optional

from langgraph.graph import END, START, StateGraph

from app.agents.auth_agent import AuthAgent
from app.contracts.agent_contracts import AgentError, AgentOutput, BaseSubAgent, ExtractedEntities
from app.core.config import Settings
from app.core.logging import set_session_id
from app.orchestrator.intent_classifier import IntentClassifier
from app.orchestrator.nodes import (
    OrchestratorNodes,
    UnimplementedSubAgent,
    _default_sub_action,
    apply_auth_update,
)
from app.orchestrator.state import OrchestratorGraphState, OrchestratorResult
from app.services.otp import OTPDeliveryService
from app.services.session_store import RedisSessionStore, SessionNotFoundError

logger = logging.getLogger(__name__)

_DOMAIN_INTENTS = frozenset({"order", "complaint", "refund"})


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
        self._graph = self._compile_graph()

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
            if session_state is None:
                raise SessionNotFoundError(session_id)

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
                await self._session_store.save_session(session_state)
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
            await self._session_store.save_session(session_state)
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
            if session_state is None:
                raise SessionNotFoundError(session_id)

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
                await self._session_store.save_session(session_state)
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
            await self._session_store.save_session(session_state)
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
