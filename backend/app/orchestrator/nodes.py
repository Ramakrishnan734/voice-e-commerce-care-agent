"""LangGraph orchestrator nodes, OTP auth policy gate, and single-writer persistence."""

from datetime import datetime, timezone
import logging
import re
import time
from typing import Literal, Optional

from app.contracts.agent_contracts import (
    AgentError,
    AgentInput,
    AgentOutput,
    AuthUpdate,
    BaseSubAgent,
    ExtractedEntities,
)
from app.contracts.session_contracts import OTPChallengeState, SessionState
from app.core.config import Settings
from app.core.logging import sanitize_log_text, set_session_id
from app.orchestrator.intent_classifier import IntentClassification, IntentClassifier
from app.orchestrator.state import OrchestratorGraphState
from app.repositories.customer_repository import normalize_mobile_number
from app.services.otp import OTPDeliveryService, hash_mobile_for_rate_limit
from app.services.session_store import (
    RedisSessionStore,
    SessionNotFoundError,
    SessionVersionConflictError,
)

logger = logging.getLogger(__name__)

_DOMAIN_INTENTS = frozenset({"order", "complaint", "refund"})

SPOKEN_OTP_REJECTED_PROMPT = (
    "For your security, please enter the 6-digit verification code using the keypad on your screen."
)

INTERRUPTED_SUFFIX = " [interrupted]"
INTERRUPTED_BEFORE_SPEECH_TEXT = "[interrupted before speech]"
INTERRUPTED_BEFORE_AUDIO_TEXT = "[interrupted before audio]"


def format_interrupted_assistant_text(
    *,
    is_tier1_policy: bool,
    is_otp_pending_guard: bool = False,
    base_text: str = "",
    emitted_prefix: str = "",
    before_audio: bool = False,
    audio_chunks_sent: int = 0,
) -> str:
    """Format interrupted assistant conversation-history text per M25 D1 and §H.2–H.4.

    Never estimates heard text from TCP/WebSocket byte ratios.
    """
    if is_otp_pending_guard:
        if SPOKEN_OTP_REJECTED_PROMPT.endswith(INTERRUPTED_SUFFIX):
            return SPOKEN_OTP_REJECTED_PROMPT
        return f"{SPOKEN_OTP_REJECTED_PROMPT}{INTERRUPTED_SUFFIX}"

    if is_tier1_policy:
        cleaned_base = (base_text or "").rstrip()
        if not cleaned_base:
            return INTERRUPTED_BEFORE_SPEECH_TEXT
        if cleaned_base.endswith(INTERRUPTED_SUFFIX):
            return cleaned_base
        return f"{cleaned_base}{INTERRUPTED_SUFFIX}"

    # Tier 2 read-only: preserve sanitized emitted token prefix only.
    sanitized_prefix = sanitize_log_text(emitted_prefix or "").strip()
    if sanitized_prefix:
        if sanitized_prefix.endswith(INTERRUPTED_SUFFIX):
            return sanitized_prefix
        return f"{sanitized_prefix}{INTERRUPTED_SUFFIX}"
    if before_audio:
        return INTERRUPTED_BEFORE_AUDIO_TEXT
    if audio_chunks_sent > 0:
        sanitized_base = sanitize_log_text(base_text or "").strip()
        if sanitized_base:
            if sanitized_base.endswith(INTERRUPTED_SUFFIX):
                return sanitized_base
            return f"{sanitized_base}{INTERRUPTED_SUFFIX}"
    return INTERRUPTED_BEFORE_SPEECH_TEXT


def _default_sub_action(intent: str, entities: ExtractedEntities) -> str:
    """Return a sensible default sub_action when the LLM leaves it unset."""
    if intent == "order":
        return "track"
    if intent == "complaint":
        return "ticket_status" if entities.ticket_id else "raise_ticket"
    if intent == "refund":
        return "check_status"
    if intent == "auth":
        return "request_otp"
    return "track"


def apply_auth_update(session_state: SessionState, upd: AuthUpdate) -> None:
    """Apply an `AuthUpdate` from `AuthAgent` onto Redis-owned `SessionState`."""
    session_state.auth.is_authenticated = upd.is_authenticated
    if upd.auth_stage is not None:
        session_state.auth.auth_stage = upd.auth_stage
    elif upd.is_authenticated:
        session_state.auth.auth_stage = "verified"

    if upd.auth_method is not None:
        session_state.auth.auth_method = upd.auth_method
    elif not upd.is_authenticated:
        session_state.auth.auth_method = "none"

    if upd.is_authenticated:
        session_state.auth.customer_id = upd.customer_id
        session_state.auth.customer_name = upd.customer_name
        session_state.auth.authenticated_at = upd.authenticated_at
        session_state.auth.auth_expires_at = upd.auth_expires_at
        session_state.context.clarification_count = 0
    else:
        if upd.customer_id is None and upd.auth_stage in ("unauthenticated", "locked"):
            session_state.auth.customer_id = None
            session_state.auth.customer_name = None
            session_state.auth.authenticated_at = None
            session_state.auth.auth_expires_at = None

    if upd.mobile_number_masked is not None:
        session_state.auth.mobile_number_masked = upd.mobile_number_masked
    session_state.auth.failed_attempts = upd.failed_attempts

    if upd.clear_otp_challenge:
        session_state.auth.otp_challenge = None
    elif upd.otp_challenge is not None:
        session_state.auth.otp_challenge = OTPChallengeState(**upd.otp_challenge.model_dump())


def should_require_auth(
    classification: IntentClassification,
    session_state: SessionState,
    settings: Settings,
) -> bool:
    """Enforce deterministic OTP authorization policy before dispatching domain sub-agents.

    Read-only `order.track` with an explicit `order_id` (or `last_order_id` in session)
    is allowed unauthenticated when `REQUIRE_AUTH_FOR_ORDER_TRACK_BY_ID=false`
    (with sensitive fields stripped in `OrderAgent`).
    Personal order listing, cancel, return, complaint, and refund strictly require
    an active, unexpired `otp_verified` session.
    """
    if classification.intent not in _DOMAIN_INTENTS:
        return False
    if session_state.auth.is_valid_otp_session():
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
    transcript: str = "",
) -> str:
    """Compute the deterministic graph route from the pure-LLM classification."""
    if (
        classification.intent == "goodbye"
        and not classification.is_ambiguous
        and classification.confidence >= settings.intent_confidence_threshold
    ):
        return "goodbye"

    # When an OTP challenge is pending, refuse spoken OTPs and block bypass attempts.
    # Only allow switching to a DIFFERENT valid 10-digit mobile number explicitly spoken
    # in the current transcript (prevents LLM history carry-over & digit concatenation).
    if session_state.auth.auth_stage == "otp_pending":
        cleaned_for_phone = re.sub(r"(?i)\b(?:ord|ref|cmp)[-\s]?\d{3,6}\b", "", transcript)
        spoken_mobile = normalize_mobile_number(cleaned_for_phone)
        if classification.intent == "auth" and spoken_mobile is not None:
            new_hmac = hash_mobile_for_rate_limit(
                spoken_mobile, secret_key=settings.effective_otp_secret_key()
            )
            current_hmac = (
                session_state.auth.otp_challenge.mobile_hmac
                if session_state.auth.otp_challenge is not None
                else None
            )
            if new_hmac != current_hmac:
                return "auth"
        return "otp_pending_guard"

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


def downgrade_expired_auth(session_state: SessionState) -> bool:
    """Downgrade an expired OTP auth window deterministically before routing."""
    if (
        session_state.auth.is_authenticated
        and not session_state.auth.is_valid_otp_session()
    ):
        session_state.auth.is_authenticated = False
        session_state.auth.auth_stage = "unauthenticated"
        session_state.auth.auth_method = "none"
        session_state.auth.authenticated_at = None
        session_state.auth.auth_expires_at = None
        return True
    return False


class OrchestratorNodes:
    """Encapsulates all LangGraph node handlers and single-writer Redis persistence."""

    def __init__(
        self,
        *,
        session_store: RedisSessionStore,
        classifier: IntentClassifier,
        settings: Settings,
        agents: dict[str, BaseSubAgent],
        otp_delivery: Optional[OTPDeliveryService] = None,
    ) -> None:
        self._session_store = session_store
        self._classifier = classifier
        self._settings = settings
        self._agents = agents
        self._otp_delivery = otp_delivery

    async def load_session_node(self, state: OrchestratorGraphState) -> dict:
        session_id = state["session_id"]
        set_session_id(session_id)
        started = time.perf_counter()
        session_state = await self._session_store.get_session(session_id)
        if session_state is None or session_state.status != "active":
            raise SessionNotFoundError(session_id)

        downgrade_expired_auth(session_state)

        latencies = dict(state.get("stage_latencies") or {})
        latencies["redis_read_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "session_state": session_state,
            "loaded_state_version": session_state.state_version,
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

        route = determine_route(classification, session_state, self._settings, transcript)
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

    async def otp_pending_guard_node(self, state: OrchestratorGraphState) -> dict:
        """Refuse spoken OTPs and bypass attempts while a typed OTP challenge is pending."""
        session_state = state["session_state"]
        challenge = session_state.auth.otp_challenge
        attempts_remaining = (
            max(0, self._settings.otp_max_verify_attempts - challenge.verify_attempts)
            if challenge is not None
            else 0
        )
        now = datetime.now(timezone.utc)
        cooldown_remaining = 0
        if challenge is not None:
            elapsed = (now - challenge.sent_at).total_seconds()
            if elapsed < self._settings.otp_resend_cooldown_seconds:
                cooldown_remaining = max(
                    1, int(self._settings.otp_resend_cooldown_seconds - elapsed + 0.999)
                )

        return {
            "session_state": session_state,
            "response_text": SPOKEN_OTP_REJECTED_PROMPT,
            "intent": "auth",
            "sub_action": "verify_otp",
            "agent_name": "orchestrator",
            "status": "otp_required",
            "session_ended": False,
            "structured_data": {
                "otp_required": True,
                "spoken_otp_rejected": True,
                "attempts_remaining": attempts_remaining,
                "cooldown_remaining_seconds": cooldown_remaining,
            },
            "error": AgentError(
                code="spoken_otp_not_allowed",
                message="OTP must be entered through the on-screen 6-digit keypad.",
                retryable=True,
            ),
        }

    async def auth_required_node(self, state: OrchestratorGraphState) -> dict:
        session_state = state["session_state"]
        classification = state["classification"]

        if (
            session_state.auth.auth_stage == "locked"
            or session_state.auth.failed_attempts >= self._settings.auth_max_failed_attempts
        ):
            return {
                "session_state": session_state,
                "response_text": (
                    "Verification is locked for this call after too many failed attempts. "
                    "Please end the call and try again later."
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
            "10-digit mobile number so I can send a verification code?"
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
        sub_action = "request_otp"

        # Enforce cross-session Redis rate limits before invoking stateless AuthAgent.
        normalized_mobile = (
            normalize_mobile_number(classification.entities.mobile_number)
            or normalize_mobile_number(state["user_transcript"])
        )
        if normalized_mobile is not None and not session_state.auth.is_valid_otp_session():
            secret_key = self._settings.effective_otp_secret_key()
            mobile_hmac = hash_mobile_for_rate_limit(normalized_mobile, secret_key)

            if await self._session_store.is_otp_failure_locked(
                mobile_hmac, max_failures=self._settings.otp_max_failures_per_window
            ):
                session_state.auth.auth_stage = "locked"
                session_state.auth.otp_challenge = None
                if self._otp_delivery is not None:
                    self._otp_delivery.clear_dev_otp(session_state.session_id)
                return {
                    "session_state": session_state,
                    "response_text": (
                        "Verification is temporarily locked due to too many failed attempts. "
                        "Please try again later."
                    ),
                    "intent": "auth",
                    "sub_action": sub_action,
                    "agent_name": "orchestrator",
                    "status": "business_rule_violation",
                    "session_ended": False,
                    "structured_data": {"locked": True},
                    "error": AgentError(
                        code="auth_locked",
                        message="Cross-session verification lockout active.",
                        retryable=False,
                    ),
                }

            send_allowed, _ = await self._session_store.check_and_increment_otp_send(
                mobile_hmac,
                max_sends=self._settings.otp_max_sends_per_window,
                window_seconds=self._settings.otp_rate_limit_window_seconds,
            )
            if not send_allowed:
                return {
                    "session_state": session_state,
                    "response_text": (
                        "Too many verification codes have been requested recently. "
                        "Please wait a few minutes before trying again."
                    ),
                    "intent": "auth",
                    "sub_action": sub_action,
                    "agent_name": "orchestrator",
                    "status": "business_rule_violation",
                    "session_ended": False,
                    "structured_data": {"rate_limited": True},
                    "error": AgentError(
                        code="otp_rate_limited",
                        message="OTP send rate limit exceeded.",
                        retryable=True,
                    ),
                }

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
            apply_auth_update(session_state, output.context_updates.auth_update)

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
            session_state.auth.is_valid_otp_session()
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
            "action_performed": output.action_performed,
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

    async def execute_domain_agent(
        self,
        *,
        session_state: SessionState,
        domain: Literal["order", "complaint", "refund"],
        entities: ExtractedEntities,
        sub_action: str,
        transcript: str,
        auth_prefix: str = "",
        stage_latencies: Optional[dict[str, float]] = None,
    ) -> dict:
        """Shared deterministic domain sub-agent execution used by voice & post-OTP resume."""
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

        latencies = dict(stage_latencies or {})
        latencies["agent_ms"] = round(latencies.get("agent_ms", 0.0) + agent_ms, 2)

        if output.context_updates.last_order_id:
            session_state.record_order_id(output.context_updates.last_order_id)
        if output.context_updates.last_ticket_id:
            session_state.context.last_ticket_id = output.context_updates.last_ticket_id
        if output.context_updates.last_refund_id:
            session_state.context.last_refund_id = output.context_updates.last_refund_id

        session_state.context.clarification_count = 0
        response_text = f"{auth_prefix}{output.customer_response}".strip()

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
            "action_performed": output.action_performed,
            "agent_name": output.agent_name,
            "status": output.status,
            "session_ended": False,
            "structured_data": output.structured_data,
            "error": output.error,
            "stage_latencies": latencies,
        }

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

        return await self.execute_domain_agent(
            session_state=session_state,
            domain=domain,
            entities=entities,
            sub_action=sub_action,
            transcript=transcript,
            auth_prefix=state.get("auth_prefix") or "",
            stage_latencies=state.get("stage_latencies"),
        )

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

    async def persist_session_state(
        self,
        state: OrchestratorGraphState,
        *,
        expected_cas_version: Optional[int] = None,
    ) -> dict:
        """Single writer to Redis: scrubs PII, clears dev OTP on end, and saves or CAS-commits."""
        session_id = state["session_id"]
        session_state = state["session_state"]
        started = time.perf_counter()

        if state.get("session_ended"):
            await self._session_store.delete_session(session_id)
            if self._otp_delivery is not None:
                self._otp_delivery.clear_dev_otp(session_id)
        else:
            session_state.context.active_intent = state.get("intent")
            session_state.context.active_action = state.get("sub_action")
            session_state.last_agent_result = {
                "agent_name": state.get("agent_name"),
                "status": state.get("status"),
                "intent": state.get("intent"),
                "sub_action": state.get("sub_action"),
            }
            err = state.get("error")
            if err is not None and err.code == "spoken_otp_not_allowed":
                scrubbed_user = "[Spoken input ignored while verification code is pending]"
            else:
                scrubbed_user = sanitize_log_text(state["user_transcript"])
            assistant_text = state.get("history_assistant_text") or state["response_text"]
            delivery_status = state.get("assistant_delivery_status") or "completed"
            session_state.append_turn(
                scrubbed_user,
                assistant_text,
                max_messages=self._settings.max_history_messages,
                assistant_delivery_status=delivery_status,  # type: ignore[arg-type]
                response_id=state.get("response_id"),
            )
            cas_version = (
                expected_cas_version
                if expected_cas_version is not None
                else state.get("loaded_state_version")
            )
            if cas_version is not None:
                try:
                    await self._session_store.save_session_cas(
                        session_state,
                        expected_version=cas_version,
                    )
                except SessionNotFoundError:
                    if self._otp_delivery is not None:
                        self._otp_delivery.clear_dev_otp(session_id)
                    raise
                except SessionVersionConflictError as exc:
                    if self._otp_delivery is not None:
                        self._otp_delivery.clear_dev_otp(session_id)
                    if expected_cas_version is None and exc.reason == "session_ended":
                        raise SessionNotFoundError(session_id) from exc
                    raise
            else:
                if self._otp_delivery is not None:
                    self._otp_delivery.clear_dev_otp(session_id)
                raise SessionVersionConflictError(
                    session_id, -1, reason="missing_cas_version"
                )

        latencies = dict(state.get("stage_latencies") or {})
        latencies["redis_write_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        return {"stage_latencies": latencies}

    async def persist_session_node(self, state: OrchestratorGraphState) -> dict:
        """LangGraph persistence node delegating to shared `persist_session_state`."""
        return await self.persist_session_state(state, expected_cas_version=None)
