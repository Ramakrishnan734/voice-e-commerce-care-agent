"""Stateless Complaint sub-agent for raising and checking e-commerce support tickets."""

from typing import Optional

from app.contracts.agent_contracts import (
    AgentError,
    AgentInput,
    AgentOutput,
    BaseSubAgent,
    ContextUpdates,
)
from app.repositories.complaint_repository import (
    ComplaintOrderNotFoundError,
    ComplaintRepository,
    DuplicateOpenComplaintError,
    format_ticket_for_voice,
    normalize_ticket_id,
)
from app.repositories.order_repository import normalize_order_id

_ISSUE_VOICE_MAP: dict[str, str] = {
    "damaged_item": "damaged item",
    "wrong_item": "wrong item",
    "missing_item": "missing item",
    "defective": "defective item",
    "other": "order issue",
}

_COMPLAINT_STATUS_VOICE_MAP: dict[str, str] = {
    "open": "open and assigned to support",
    "in_review": "currently under review",
    "resolved": "resolved",
    "closed": "closed",
}


class ComplaintAgent(BaseSubAgent):
    """Stateless sub-agent backed by `ComplaintRepository`."""

    agent_name: str = "complaint_agent"

    def __init__(self, repository: ComplaintRepository) -> None:
        self._repo = repository

    async def execute(self, request: AgentInput) -> AgentOutput:
        """Dispatch complaint workflows deterministically without touching Redis."""
        if not request.auth_context.is_otp_verified() or request.auth_context.customer_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed=request.sub_action,
                status="requires_auth",
                customer_response=(
                    "Please verify your account using your registered mobile number and "
                    "verification code before I handle a complaint."
                ),
            )

        action = (request.sub_action or "raise_ticket").strip().lower()
        if action in ("raise_ticket", "raise", "create"):
            return await self._handle_raise_ticket(request)
        if action in ("ticket_status", "check_status", "status"):
            return await self._handle_ticket_status(request)

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed=action,
            status="needs_input",
            customer_response=(
                "I can help you raise a complaint for an order or check an existing ticket status. "
                "Which would you like to do?"
            ),
        )

    async def _handle_raise_ticket(self, request: AgentInput) -> AgentOutput:
        customer_id = request.auth_context.customer_id
        assert customer_id is not None

        raw_order_id = (
            request.extracted_entities.order_id or request.conversation_context.last_order_id
        )
        if not raw_order_id or not raw_order_id.strip():
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="raise_ticket",
                status="needs_input",
                customer_response="Which order ID is this complaint for?",
            )

        order_id = normalize_order_id(raw_order_id)
        description = request.extracted_entities.description or request.user_transcript

        try:
            complaint = await self._repo.create_complaint(
                order_id=order_id,
                customer_id=customer_id,
                issue_type=request.extracted_entities.issue_type,
                description=description,
            )
        except ComplaintOrderNotFoundError:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="raise_ticket",
                status="not_found",
                customer_response=(
                    f"I couldn't find order {order_id} on your account. "
                    "Please double-check the order number."
                ),
                error=AgentError(code="order_not_found", message=f"Order {order_id} not found."),
            )
        except DuplicateOpenComplaintError as exc:
            spoken_existing = format_ticket_for_voice(exc.ticket_id)
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="raise_ticket",
                status="business_rule_violation",
                customer_response=(
                    f"You already have an active complaint ticket {spoken_existing} "
                    f"for order {exc.order_id} regarding this issue."
                ),
                structured_data={
                    "ticket_id": exc.ticket_id,
                    "order_id": exc.order_id,
                    "issue_type": exc.issue_type,
                },
                context_updates=ContextUpdates(
                    last_order_id=exc.order_id,
                    last_ticket_id=exc.ticket_id,
                ),
                error=AgentError(
                    code="duplicate_open_complaint",
                    message=str(exc),
                    retryable=False,
                ),
            )

        spoken_ticket = format_ticket_for_voice(complaint.ticket_id)
        spoken_issue = _ISSUE_VOICE_MAP.get(complaint.issue_type, "order issue")

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="raise_ticket",
            status="success",
            customer_response=(
                f"I have raised a complaint for your {spoken_issue} on order {complaint.order_id}. "
                f"Your ticket reference is {spoken_ticket}."
            ),
            structured_data={
                "ticket_id": complaint.ticket_id,
                "order_id": complaint.order_id,
                "issue_type": complaint.issue_type,
                "status": complaint.status,
            },
            context_updates=ContextUpdates(
                last_order_id=complaint.order_id,
                last_ticket_id=complaint.ticket_id,
            ),
        )

    async def _handle_ticket_status(self, request: AgentInput) -> AgentOutput:
        customer_id = request.auth_context.customer_id
        assert customer_id is not None

        raw_ticket = (
            request.extracted_entities.ticket_id or request.conversation_context.last_ticket_id
        )
        complaint: Optional[object] = None
        if raw_ticket and raw_ticket.strip():
            ticket_id = normalize_ticket_id(raw_ticket)
            complaint = await self._repo.get_by_ticket_id(ticket_id, customer_id)
            if complaint is None:
                return AgentOutput(
                    agent_name=self.agent_name,
                    action_performed="ticket_status",
                    status="not_found",
                    customer_response=(
                        f"I couldn't find complaint ticket {format_ticket_for_voice(ticket_id)} "
                        "on your account."
                    ),
                    error=AgentError(
                        code="complaint_not_found",
                        message=f"Complaint {ticket_id} not found.",
                    ),
                )
        else:
            complaint = await self._repo.get_latest_by_customer(customer_id)
            if complaint is None:
                return AgentOutput(
                    agent_name=self.agent_name,
                    action_performed="ticket_status",
                    status="not_found",
                    customer_response="You don't have any complaint tickets on your account.",
                )

        spoken_ticket = format_ticket_for_voice(complaint.ticket_id)
        status_phrase = _COMPLAINT_STATUS_VOICE_MAP.get(
            complaint.status, complaint.status.replace("_", " ")
        )

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="ticket_status",
            status="success",
            customer_response=(
                f"Complaint ticket {spoken_ticket} for order {complaint.order_id} "
                f"is {status_phrase}."
            ),
            structured_data={
                "ticket_id": complaint.ticket_id,
                "order_id": complaint.order_id,
                "issue_type": complaint.issue_type,
                "status": complaint.status,
            },
            context_updates=ContextUpdates(
                last_order_id=complaint.order_id,
                last_ticket_id=complaint.ticket_id,
            ),
        )
