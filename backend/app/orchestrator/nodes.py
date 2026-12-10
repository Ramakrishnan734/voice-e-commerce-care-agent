"""LangGraph orchestrator nodes, auth policy gate, and single-writer persistence."""

import logging
import time
from typing import Literal

from app.contracts.agent_contracts import (
    AgentError,
    AgentInput,
    AgentOutput,
    BaseSubAgent,
    ExtractedEntities,
)
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.core.logging import set_session_id
from app.orchestrator.intent_classifier import IntentClassification, IntentClassifier
from app.orchestrator.state import OrchestratorGraphState
from app.services.session_store import RedisSessionStore, SessionNotFoundError

logger = logging.getLogger(__name__)

_DOMAIN_INTENTS = frozenset({"order", "complaint", "refund"})


def _default_sub_action(intent: str, entities: ExtractedEntities) -> str:
    """Return a sensible default sub_action when the LLM leaves it unset."""
    if intent == "order":
        return "track"
    if intent == "complaint":
        return "ticket_status" if entities.ticket_id else "raise_ticket"
    if intent == "refund":
        return "check_status"
    if intent == "auth":
        return "verify_mobile"
    return "track"


def should_require_auth(
    classification: IntentClassification,
    session_state: SessionState,
    settings: Settings,
) -> bool:
    """Enforce the approved authorization policy before dispatching domain sub-agents.

    Read-only `order.track` with an explicit `order_id` (or `last_order_id` in session)
    is allowed unauthenticated when `REQUIRE_AUTH_FOR_ORDER_TRACK_BY_ID=false`.
    Personal order listing, cancel, return, complaint, and refund require auth.
    """
    if classification.intent not in _DOMAIN_INTENTS:
        return False
    if session_state.auth.is_authenticated:
        return False

    if classification.intent == "order":
        sub_action = (classification.sub_action or "track").strip().lower()
        has_order_ref = bool(
            classification.entities.order_id or session_state.context.last_order_id
        )
        if (
            sub_action == "track"
            and not settings.require_auth_for_order_track_by_id
            and has_order_ref
        ):
            return False

    return True


def determine_route(
    classification: IntentClassification,
    session_state: SessionState,
    settings: Settings,
) -> str:
    """Compute the deterministic graph route from the pure-LLM classification."""
    if (
        classification.intent == "goodbye"
        and not classification.is_ambiguous
        and classification.confidence >= settings.intent_confidence_threshold
    ):
        return "goodbye"

    if (
        classification.intent in ("clarify", "out_of_scope")
        or classification.is_ambiguous
        or classification.confidence < settings.intent_confidence_threshold
    ):
        return "fallback"

    if classification.intent == "auth":
        return "auth"

    if should_require_auth(classification, session_state, settings):
        return "auth_required"

    return classification.intent


class UnimplementedSubAgent(BaseSubAgent):
    """Default placeholder for sub-agents not yet registered in early milestones."""

    def __init__(self, agent_name: str) -> None:
        self.agent_name = agent_name

    async def execute(self, request: AgentInput) -> AgentOutput:
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed=request.sub_action,
            status="error",
            customer_response=(
                "That support service is not available yet. Please try another request."
            ),
            error=AgentError(
                code="agent_not_implemented",
                message=f"Sub-agent '{self.agent_name}' is not registered yet.",
                retryable=False,
            ),
        )


class OrchestratorNodes:
    """Encapsulates all LangGraph node handlers and single-writer Redis persistence."""

    def __init__(
        self,
        *,
        session_store: RedisSessionStore,
        classifier: IntentClassifier,
        settings: Settings,
        agents: dict[str, BaseSubAgent],
    ) -> None:
        self._session_store = session_store
        self._classifier = classifier
        self._settings = settings
        self._agents = agents

    async def load_session_node(self, state: OrchestratorGraphState) -> dict:
        session_id = state["session_id"]
        set_session_id(session_id)
        started = time.perf_counter()
        session_state = await self._session_store.get_session(session_id)
        if session_state is None:
            raise SessionNotFoundError(session_id)

        latencies = dict(state.get("stage_latencies") or {})
        latencies["redis_read_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "session_state": session_state,
            "stage_latencies": latencies,
            "resumed_from_auth": False,
            "auth_prefix": "",
            "session_ended": False,
        }

    async def classify_intent_node(self, state: OrchestratorGraphState) -> dict:
        session_state = state["session_state"]
        transcript = state["user_transcript"]
        started = time.perf_counter()
        classification = await self._classifier.classify(transcript, session_state)
        llm_ms = round((time.perf_counter() - started) * 1000.0, 2)

        route = determine_route(classification, session_state, self._settings)
        latencies = dict(state.get("stage_latencies") or {})
        latencies["llm_routing_ms"] = llm_ms

        logger.info(
            "Orchestrator routed utterance",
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
        return {
            "classification": classification,
            "route": route,
            "stage_latencies": latencies,
        }

    @staticmethod
    def route_after_classification(state: OrchestratorGraphState) -> str:
        return state["route"]

    async def auth_required_node(self, state: OrchestratorGraphState) -> dict:
        session_state = state["session_state"]
        classification = state["classification"]

        if session_state.auth.failed_attempts >= self._settings.auth_max_failed_attempts:
            return {
                "session_state": session_state,
                "response_text": (
                    "Verification is locked for this call after too many failed attempts. "
                    "Please end the call and try again with your registered mobile number."
                ),
                "intent": classification.intent,
                "sub_action": classification.sub_action,
                "agent_name": "orchestrator",
                "status": "business_rule_violation",
                "session_ended": False,
                "structured_data": {"locked": True},
                "error": AgentError(
                    code="auth_locked",
                    message="Session authentication locked.",
                    retryable=False,
                ),
            }

        session_state.context.pending_intent = classification.intent
        session_state.context.pending_sub_action = classification.sub_action or _default_sub_action(
            classification.intent, classification.entities
        )
        session_state.context.pending_user_utterance = state["user_transcript"]
        session_state.context.pending_entities = classification.entities.model_dump(
            exclude_none=True
        )

        response_text = (
            "Before I can help with that, could you please share your registered "
            "10-digit mobile number to verify your account?"
        )
        return {
            "session_state": session_state,
            "response_text": response_text,
            "intent": classification.intent,
            "sub_action": classification.sub_action,
            "agent_name": "orchestrator",
            "status": "requires_auth",
            "session_ended": False,
            "structured_data": {"pending_intent": classification.intent},
            "error": None,
        }

    async def auth_agent_node(self, state: OrchestratorGraphState) -> dict:
        session_state = state["session_state"]
        classification = state["classification"]
        sub_action = classification.sub_action or "verify_mobile"

        agent_input = AgentInput(
            session_id=session_state.session_id,
            turn_id=session_state.turn_count + 1,
            user_transcript=state["user_transcript"],
            intent="auth",
            sub_action=sub_action,
            extracted_entities=classification.entities,
            auth_context=session_state.to_auth_context(),
            conversation_context=session_state.to_conversation_snapshot(),
        )

        started = time.perf_counter()
        try:
            output = await self._agents["auth"].execute(agent_input)
        except Exception as exc:
            logger.exception(
                "Auth sub-agent raised an unexpected exception",
                extra={"event": "agent.error", "data": {"agent": "auth_agent", "error": str(exc)}},
            )
            output = AgentOutput(
                agent_name="auth_agent",
                action_performed=sub_action,
                status="error",
                customer_response=(
                    "I ran into a temporary issue while verifying your account. "
                    "Please try again in a moment."
                ),
                error=AgentError(
                    code="agent_internal_error",
                    message="Unexpected authentication agent failure.",
                    retryable=True,
                ),
            )
        agent_ms = round((time.perf_counter() - started) * 1000.0, 2)

        latencies = dict(state.get("stage_latencies") or {})
        latencies["agent_ms"] = agent_ms

        if output.context_updates.auth_update is not None:
            upd = output.context_updates.auth_update
            session_state.auth.is_authenticated = upd.is_authenticated
            session_state.auth.customer_id = upd.customer_id
            session_state.auth.customer_name = upd.customer_name
            session_state.auth.mobile_number_masked = upd.mobile_number_masked
            session_state.auth.failed_attempts = upd.failed_attempts
            if upd.auth_stage is not None:
                session_state.auth.auth_stage = upd.auth_stage
            if upd.auth_method is not None:
                session_state.auth.auth_method = upd.auth_method
            if upd.authenticated_at is not None:
                session_state.auth.authenticated_at = upd.authenticated_at
            if upd.auth_expires_at is not None:
                session_state.auth.auth_expires_at = upd.auth_expires_at
            if upd.is_authenticated:
                session_state.context.clarification_count = 0

        logger.info(
            "Auth agent executed",
            extra={
                "event": "agent.executed",
                "data": {
                    "agent": output.agent_name,
                    "action": output.action_performed,
                    "status": output.status,
                    "latency_ms": agent_ms,
                },
            },
        )

        pending_intent = session_state.context.pending_intent
        should_resume = (
            session_state.auth.is_authenticated
            and output.status == "success"
            and pending_intent in _DOMAIN_INTENTS
        )
        auth_prefix = f"{output.customer_response.rstrip()} " if should_resume else ""

        return {
            "session_state": session_state,
            "agent_output": output,
            "resumed_from_auth": should_resume,
            "auth_prefix": auth_prefix,
            "response_text": output.customer_response,
            "intent": "auth",
            "sub_action": sub_action,
            "agent_name": output.agent_name,
            "status": output.status,
            "session_ended": False,
            "structured_data": output.structured_data,
            "error": output.error,
            "stage_latencies": latencies,
        }

    @staticmethod
    def route_after_auth(state: OrchestratorGraphState) -> str:
        if state.get("resumed_from_auth"):
            pending = state["session_state"].context.pending_intent
            if pending in _DOMAIN_INTENTS:
                return pending
        return "persist"

    async def _execute_domain_agent(
        self,
        state: OrchestratorGraphState,
        domain: Literal["order", "complaint", "refund"],
    ) -> dict:
        session_state = state["session_state"]
        classification = state["classification"]
        resumed = bool(state.get("resumed_from_auth"))

        if resumed:
            entities = ExtractedEntities.model_validate(
                session_state.context.pending_entities or {}
            )
            sub_action = session_state.context.pending_sub_action or _default_sub_action(
                domain, entities
            )
            transcript = session_state.context.pending_user_utterance or state["user_transcript"]
            session_state.context.pending_intent = None
            session_state.context.pending_sub_action = None
            session_state.context.pending_user_utterance = None
            session_state.context.pending_entities = None
        else:
            entities = classification.entities
            sub_action = classification.sub_action or _default_sub_action(domain, entities)
            transcript = state["user_transcript"]

        agent_input = AgentInput(
            session_id=session_state.session_id,
            turn_id=session_state.turn_count + 1,
            user_transcript=transcript,
            intent=domain,
            sub_action=sub_action,
            extracted_entities=entities,
            auth_context=session_state.to_auth_context(),
            conversation_context=session_state.to_conversation_snapshot(),
        )

        started = time.perf_counter()
        try:
            output = await self._agents[domain].execute(agent_input)
        except Exception as exc:
            logger.exception(
                "Domain sub-agent raised an unexpected exception",
                extra={
                    "event": "agent.error",
                    "data": {"agent": f"{domain}_agent", "action": sub_action, "error": str(exc)},
                },
            )
            output = AgentOutput(
                agent_name=f"{domain}_agent",
                action_performed=sub_action,
                status="error",
                customer_response=(
                    "I ran into a temporary issue while checking your details. "
                    "Please try again in a moment."
                ),
                error=AgentError(
                    code="agent_internal_error",
                    message=f"Unexpected {domain} agent failure.",
                    retryable=True,
                ),
            )
        agent_ms = round((time.perf_counter() - started) * 1000.0, 2)

        latencies = dict(state.get("stage_latencies") or {})
        latencies["agent_ms"] = round(latencies.get("agent_ms", 0.0) + agent_ms, 2)

        if output.context_updates.last_order_id:
            session_state.record_order_id(output.context_updates.last_order_id)
        if output.context_updates.last_ticket_id:
            session_state.context.last_ticket_id = output.context_updates.last_ticket_id
        if output.context_updates.last_refund_id:
            session_state.context.last_refund_id = output.context_updates.last_refund_id

        session_state.context.clarification_count = 0

        prefix = state.get("auth_prefix") or ""
        response_text = f"{prefix}{output.customer_response}".strip()

        logger.info(
            "Sub-agent executed",
            extra={
                "event": "agent.executed",
                "data": {
                    "agent": output.agent_name,
                    "action": output.action_performed,
                    "status": output.status,
                    "latency_ms": agent_ms,
                },
            },
        )

        return {
            "session_state": session_state,
            "agent_output": output,
            "response_text": response_text,
            "intent": domain,
            "sub_action": sub_action,
            "agent_name": output.agent_name,
            "status": output.status,
            "session_ended": False,
            "structured_data": output.structured_data,
            "error": output.error,
            "stage_latencies": latencies,
        }

    async def order_agent_node(self, state: OrchestratorGraphState) -> dict:
        return await self._execute_domain_agent(state, "order")

    async def complaint_agent_node(self, state: OrchestratorGraphState) -> dict:
        return await self._execute_domain_agent(state, "complaint")

    async def refund_agent_node(self, state: OrchestratorGraphState) -> dict:
        return await self._execute_domain_agent(state, "refund")

    async def fallback_node(self, state: OrchestratorGraphState) -> dict:
        session_state = state["session_state"]
        classification = state["classification"]

        if classification.intent == "out_of_scope":
            response_text = (
                "I can help with tracking, cancelling, or returning your orders, "
                "raising complaints, or checking and escalating refunds. "
                "How can I help with your order today?"
            )
            status = "out_of_scope"
        else:
            session_state.context.clarification_count += 1
            if session_state.context.clarification_count >= 2:
                session_state.context.clarification_count = 0
                response_text = (
                    "I want to make sure I get this right. I can help you track, cancel, or "
                    "return an order, raise a complaint, or check and escalate a refund. "
                    "Please tell me which of these you need, or say connect me to a human agent."
                )
                status = "clarification_limit"
            else:
                response_text = classification.clarification_question or (
                    "Could you please clarify whether you need help with an order, "
                    "a complaint, or a refund?"
                )
                status = "needs_clarification"

        return {
            "session_state": session_state,
            "response_text": response_text,
            "intent": classification.intent,
            "sub_action": classification.sub_action,
            "agent_name": "orchestrator",
            "status": status,
            "session_ended": False,
            "structured_data": {
                "clarification_count": session_state.context.clarification_count
            },
            "error": None,
        }

    async def goodbye_node(self, state: OrchestratorGraphState) -> dict:
        return {
            "response_text": "Thank you for calling customer care. Have a great day!",
            "intent": "goodbye",
            "sub_action": None,
            "agent_name": "orchestrator",
            "status": "ended",
            "session_ended": True,
            "structured_data": {},
            "error": None,
        }

    async def persist_session_node(self, state: OrchestratorGraphState) -> dict:
        """Single writer to Redis: either deletes ended sessions or saves updated state."""
        session_id = state["session_id"]
        session_state = state["session_state"]
        started = time.perf_counter()

        if state.get("session_ended"):
            await self._session_store.delete_session(session_id)
        else:
            session_state.context.active_intent = state.get("intent")
            session_state.context.active_action = state.get("sub_action")
            session_state.last_agent_result = {
                "agent_name": state.get("agent_name"),
                "status": state.get("status"),
                "intent": state.get("intent"),
                "sub_action": state.get("sub_action"),
            }
            session_state.append_turn(
                state["user_transcript"],
                state["response_text"],
                max_messages=self._settings.max_history_messages,
            )
            await self._session_store.save_session(session_state)

        latencies = dict(state.get("stage_latencies") or {})
        latencies["redis_write_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        return {"stage_latencies": latencies}
