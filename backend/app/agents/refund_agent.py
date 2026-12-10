"""Stateless Refund sub-agent for checking refund status and SLA-gated escalation."""

from typing import Optional

from app.agents.order_agent import format_date_for_voice
from app.contracts.agent_contracts import (
    AgentError,
    AgentInput,
    AgentOutput,
    BaseSubAgent,
    ContextUpdates,
)
from app.db.models import Refund
from app.repositories.order_repository import normalize_order_id
from app.repositories.refund_repository import (
    RefundBusinessRuleError,
    RefundNotFoundError,
    RefundRepository,
    normalize_refund_id,
)

_REFUND_STATUS_VOICE_MAP: dict[str, str] = {
    "pending": "pending",
    "processing": "currently processing",
    "completed": "completed",
    "failed": "failed",
    "escalated": "escalated to our priority billing team",
}


def _refund_summary_dict(refund: Refund) -> dict:
    return {
        "refund_id": refund.refund_id,
        "order_id": refund.order_id,
        "amount": float(refund.amount),
        "status": refund.status,
        "expected_by": refund.expected_by.isoformat() if refund.expected_by else None,
        "is_escalated": refund.is_escalated,
    }


class RefundAgent(BaseSubAgent):
    """Stateless sub-agent backed by `RefundRepository`."""

    agent_name: str = "refund_agent"

    def __init__(self, repository: RefundRepository) -> None:
        self._repo = repository

    async def execute(self, request: AgentInput) -> AgentOutput:
        """Dispatch refund status and escalation workflows without touching Redis."""
        if not request.auth_context.is_otp_verified() or request.auth_context.customer_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed=request.sub_action,
                status="requires_auth",
                customer_response=(
                    "Please verify your account using your registered mobile number and "
                    "verification code before I check or escalate a refund."
                ),
            )

        action = (request.sub_action or "check_status").strip().lower()
        if action in ("check_status", "status", "track"):
            return await self._handle_check_status(request)
        if action == "escalate":
            return await self._handle_escalate(request)

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed=action,
            status="needs_input",
            customer_response=(
                "I can check your refund status or escalate a delayed refund. "
                "Which would you like to do?"
            ),
        )

    async def _resolve_refund_for_read(self, request: AgentInput) -> Optional[Refund]:
        customer_id = request.auth_context.customer_id
        assert customer_id is not None

        if request.extracted_entities.refund_id:
            return await self._repo.get_by_refund_id(
                request.extracted_entities.refund_id, customer_id
            )
        if request.extracted_entities.order_id:
            return await self._repo.get_by_order_id(
                request.extracted_entities.order_id, customer_id
            )
        if request.conversation_context.last_refund_id:
            return await self._repo.get_by_refund_id(
                request.conversation_context.last_refund_id, customer_id
            )
        if request.conversation_context.last_order_id:
            return await self._repo.get_by_order_id(
                request.conversation_context.last_order_id, customer_id
            )
        return await self._repo.get_latest_by_customer(customer_id)

    async def _handle_check_status(self, request: AgentInput) -> AgentOutput:
        refund = await self._resolve_refund_for_read(request)
        if refund is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="check_status",
                status="not_found",
                customer_response="I couldn't find a matching refund on your account.",
                error=AgentError(code="refund_not_found", message="Refund not found."),
            )

        status_phrase = _REFUND_STATUS_VOICE_MAP.get(refund.status, refund.status)
        if refund.status in ("pending", "processing") and refund.expected_by is not None:
            timing = f" It was expected by {format_date_for_voice(refund.expected_by)}."
        else:
            timing = ""

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="check_status",
            status="success",
            customer_response=(
                f"Refund {refund.refund_id} for order {refund.order_id} of "
                f"{refund.amount:.0f} rupees is currently {status_phrase}.{timing}"
            ),
            structured_data=_refund_summary_dict(refund),
            context_updates=ContextUpdates(
                last_order_id=refund.order_id,
                last_refund_id=refund.refund_id,
            ),
        )

    async def _handle_escalate(self, request: AgentInput) -> AgentOutput:
        customer_id = request.auth_context.customer_id
        assert customer_id is not None

        raw_refund = (
            request.extracted_entities.refund_id or request.conversation_context.last_refund_id
        )
        raw_order = (
            request.extracted_entities.order_id or request.conversation_context.last_order_id
        )

        refund_id = normalize_refund_id(raw_refund) if raw_refund and raw_refund.strip() else None
        order_id = normalize_order_id(raw_order) if raw_order and raw_order.strip() else None

        if refund_id is None and order_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="escalate",
                status="needs_input",
                customer_response="Which refund ID or order ID would you like me to escalate?",
            )

        try:
            refund = await self._repo.escalate_refund(
                customer_id=customer_id,
                refund_id=refund_id,
                order_id=order_id,
                reason=request.extracted_entities.description or request.user_transcript,
            )
        except RefundNotFoundError as exc:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="escalate",
                status="not_found",
                customer_response=(
                    f"I couldn't find a refund matching {exc.reference} on your account."
                ),
                error=AgentError(code="refund_not_found", message=str(exc)),
            )
        except RefundBusinessRuleError as exc:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="escalate",
                status="business_rule_violation",
                customer_response=exc.message,
                structured_data={"refund_id": exc.refund_id, "current_status": exc.current_status},
                context_updates=ContextUpdates(last_refund_id=exc.refund_id),
                error=AgentError(code=exc.code, message=exc.message),
            )

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="escalate",
            status="success",
            customer_response=(
                f"I have escalated refund {refund.refund_id} for order {refund.order_id} "
                "to our priority billing team. They will follow up within 24 hours."
            ),
            structured_data=_refund_summary_dict(refund),
            context_updates=ContextUpdates(
                last_order_id=refund.order_id,
                last_refund_id=refund.refund_id,
            ),
        )
