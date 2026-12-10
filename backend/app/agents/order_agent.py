"""Stateless Order sub-agent implementing track, list, cancel, and return workflows."""

from datetime import date, datetime
from typing import Optional

from app.contracts.agent_contracts import (
    AgentError,
    AgentInput,
    AgentOutput,
    BaseSubAgent,
    ContextUpdates,
)
from app.db.models import Order
from app.repositories.order_repository import (
    OrderBusinessRuleError,
    OrderNotFoundError,
    OrderRepository,
    normalize_order_id,
)

_STATUS_VOICE_MAP: dict[str, str] = {
    "placed": "placed and awaiting confirmation",
    "confirmed": "confirmed",
    "packed": "packed and ready to ship",
    "shipped": "shipped and in transit",
    "delivered": "delivered",
    "cancelled": "cancelled",
    "return_requested": "scheduled for return pickup",
    "returned": "returned",
}


def format_order_status_for_voice(status: str) -> str:
    """Convert internal snake_case order status into natural spoken phrasing."""
    return _STATUS_VOICE_MAP.get(status, status.replace("_", " "))


def format_date_for_voice(value: Optional[date | datetime]) -> str:
    """Format a date or datetime for natural TTS playback (e.g. 'December 12')."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        value = value.date()
    return f"{value.strftime('%B')} {value.day}"


def _order_summary_dict(order: Order) -> dict:
    return {
        "order_id": order.order_id,
        "item_name": order.item_name,
        "status": order.status,
        "payment_status": order.payment_status,
        "estimated_delivery": order.estimated_delivery.isoformat()
        if order.estimated_delivery
        else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "tracking_number": order.tracking_number,
    }


def _order_public_summary_dict(order: Order) -> dict:
    """Restricted order summary for unauthenticated tracking (omits sensitive fields)."""
    return {
        "order_id": order.order_id,
        "item_name": order.item_name,
        "status": order.status,
        "estimated_delivery": order.estimated_delivery.isoformat()
        if order.estimated_delivery
        else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
    }


class OrderAgent(BaseSubAgent):
    """Canonical stateless sub-agent backed by `OrderRepository`."""

    agent_name: str = "order_agent"

    def __init__(self, repository: OrderRepository) -> None:
        self._repo = repository

    @staticmethod
    def _resolve_order_id(request: AgentInput) -> Optional[str]:
        raw = request.extracted_entities.order_id or request.conversation_context.last_order_id
        if raw and raw.strip():
            return normalize_order_id(raw)
        return None

    async def execute(self, request: AgentInput) -> AgentOutput:
        """Dispatch order sub-actions deterministically without touching Redis."""
        action = (request.sub_action or "track").strip().lower()
        if action == "track":
            return await self._handle_track(request)
        if action == "list":
            return await self._handle_list(request)
        if action == "cancel":
            return await self._handle_cancel(request)
        if action == "return":
            return await self._handle_return(request)

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed=action,
            status="needs_input",
            customer_response=(
                "I can help you track, list, cancel, or return an order. "
                "Which would you like to do?"
            ),
        )

    async def _handle_track(self, request: AgentInput) -> AgentOutput:
        order_id = self._resolve_order_id(request)
        is_auth = request.auth_context.is_otp_verified()
        customer_id = request.auth_context.customer_id

        if order_id is not None:
            order = await self._repo.get_by_order_id(order_id)
            if order is None or (is_auth and customer_id is not None and order.customer_id != customer_id):
                return AgentOutput(
                    agent_name=self.agent_name,
                    action_performed="track",
                    status="not_found",
                    customer_response=(
                        f"I couldn't find an order with ID {order_id}. "
                        "Please double-check the order number."
                    ),
                    error=AgentError(
                        code="order_not_found",
                        message=f"Order {order_id} was not found.",
                        retryable=False,
                    ),
                )

            status_phrase = format_order_status_for_voice(order.status)
            if order.status == "delivered" and order.delivered_at is not None:
                timing = f" It was delivered on {format_date_for_voice(order.delivered_at)}."
            elif order.status in ("placed", "confirmed", "packed", "shipped") and order.estimated_delivery:
                timing = f" Estimated delivery is {format_date_for_voice(order.estimated_delivery)}."
            else:
                timing = ""

            summary = _order_summary_dict(order) if is_auth else _order_public_summary_dict(order)
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="track",
                status="success",
                customer_response=(
                    f"Order {order.order_id} for {order.item_name} is currently {status_phrase}.{timing}"
                ),
                structured_data=summary,
                context_updates=ContextUpdates(last_order_id=order.order_id),
            )

        if not is_auth or customer_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="track",
                status="requires_auth",
                customer_response=(
                    "Please verify your account with your registered mobile number or provide "
                    "your specific order ID so I can check your order status."
                ),
            )

        latest = await self._repo.get_latest_by_customer(customer_id)
        if latest is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="track",
                status="not_found",
                customer_response="You don't have any orders on your account yet.",
            )

        status_phrase = format_order_status_for_voice(latest.status)
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="track",
            status="success",
            customer_response=(
                f"Your latest order {latest.order_id} for {latest.item_name} is currently {status_phrase}."
            ),
            structured_data=_order_summary_dict(latest),
            context_updates=ContextUpdates(last_order_id=latest.order_id),
        )

    async def _handle_list(self, request: AgentInput) -> AgentOutput:
        if not request.auth_context.is_otp_verified() or request.auth_context.customer_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="list",
                status="requires_auth",
                customer_response=(
                    "Please verify your account using your registered 10-digit mobile number "
                    "and verification code so I can list your orders."
                ),
            )

        orders = await self._repo.list_by_customer(request.auth_context.customer_id, limit=5)
        if not orders:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="list",
                status="not_found",
                customer_response="You don't have any orders on your account yet.",
            )

        parts = [
            f"{order.order_id} for {order.item_name}, which is {format_order_status_for_voice(order.status)}"
            for order in orders[:3]
        ]
        summary = "; ".join(parts)
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="list",
            status="success",
            customer_response=f"Here are your recent orders: {summary}.",
            structured_data={"orders": [_order_summary_dict(o) for o in orders]},
            context_updates=ContextUpdates(last_order_id=orders[0].order_id),
        )

    async def _handle_cancel(self, request: AgentInput) -> AgentOutput:
        if not request.auth_context.is_otp_verified() or request.auth_context.customer_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="cancel",
                status="requires_auth",
                customer_response=(
                    "Please verify your account using your registered mobile number and "
                    "verification code before I cancel an order."
                ),
            )

        order_id = self._resolve_order_id(request)
        if order_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="cancel",
                status="needs_input",
                customer_response="Which order ID would you like me to cancel?",
            )

        try:
            order, refund = await self._repo.cancel_order(order_id, request.auth_context.customer_id)
        except OrderNotFoundError:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="cancel",
                status="not_found",
                customer_response=(
                    f"I couldn't find order {order_id} on your account. "
                    "Please double-check the order number."
                ),
                error=AgentError(code="order_not_found", message=f"Order {order_id} not found."),
            )
        except OrderBusinessRuleError as exc:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="cancel",
                status="business_rule_violation",
                customer_response=exc.message,
                structured_data={"order_id": exc.order_id, "current_status": exc.current_status},
                context_updates=ContextUpdates(last_order_id=exc.order_id),
                error=AgentError(code=exc.code, message=exc.message),
            )

        if refund is not None:
            expected_phrase = format_date_for_voice(refund.expected_by)
            reply = (
                f"Order {order.order_id} for {order.item_name} has been cancelled. "
                f"A refund of {refund.amount:.0f} rupees under reference {refund.refund_id} "
                f"has been initiated and is expected by {expected_phrase}."
            )
        else:
            reply = (
                f"Order {order.order_id} for {order.item_name} has been cancelled. "
                "Since it was cash on delivery, no refund is needed."
            )

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="cancel",
            status="success",
            customer_response=reply,
            structured_data={
                **_order_summary_dict(order),
                "refund_id": refund.refund_id if refund else None,
            },
            context_updates=ContextUpdates(
                last_order_id=order.order_id,
                last_refund_id=refund.refund_id if refund else None,
            ),
        )

    async def _handle_return(self, request: AgentInput) -> AgentOutput:
        if not request.auth_context.is_otp_verified() or request.auth_context.customer_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="return",
                status="requires_auth",
                customer_response=(
                    "Please verify your account using your registered mobile number and "
                    "verification code before I start a return."
                ),
            )

        order_id = self._resolve_order_id(request)
        if order_id is None:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="return",
                status="needs_input",
                customer_response="Which order ID would you like to return?",
            )

        try:
            order = await self._repo.request_return(order_id, request.auth_context.customer_id)
        except OrderNotFoundError:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="return",
                status="not_found",
                customer_response=(
                    f"I couldn't find order {order_id} on your account. "
                    "Please double-check the order number."
                ),
                error=AgentError(code="order_not_found", message=f"Order {order_id} not found."),
            )
        except OrderBusinessRuleError as exc:
            return AgentOutput(
                agent_name=self.agent_name,
                action_performed="return",
                status="business_rule_violation",
                customer_response=exc.message,
                structured_data={"order_id": exc.order_id, "current_status": exc.current_status},
                context_updates=ContextUpdates(last_order_id=exc.order_id),
                error=AgentError(code=exc.code, message=exc.message),
            )

        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="return",
            status="success",
            customer_response=(
                f"Your return request for order {order.order_id} ({order.item_name}) "
                "has been submitted. Pickup details will be sent shortly."
            ),
            structured_data=_order_summary_dict(order),
            context_updates=ContextUpdates(last_order_id=order.order_id),
        )
