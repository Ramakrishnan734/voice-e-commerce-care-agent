"""PostgreSQL repository for deterministic order queries, cancellations, and returns."""

from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Optional

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Order, Refund

logger = logging.getLogger(__name__)

CANCELLABLE_STATUSES: frozenset[str] = frozenset({"placed", "confirmed", "packed"})
_ORD_PATTERN = re.compile(r"^ORD[\s_-]*(\d+)$")


class OrderNotFoundError(Exception):
    """Raised when an order does not exist or does not belong to the customer."""

    def __init__(self, order_id: str) -> None:
        super().__init__(f"Order not found: {order_id}")
        self.order_id = order_id


class OrderBusinessRuleError(Exception):
    """Raised when a deterministic cancellation or return rule blocks the action."""

    def __init__(
        self,
        code: str,
        message: str,
        order_id: str,
        current_status: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.order_id = order_id
        self.current_status = current_status


def normalize_order_id(raw: str) -> str:
    """Normalize spoken or typed order IDs (e.g. '1002' or 'ord 1002' -> 'ORD-1002')."""
    cleaned = raw.strip().upper()
    if cleaned.isdigit() and 3 <= len(cleaned) <= 6:
        return f"ORD-{cleaned}"
    match = _ORD_PATTERN.match(cleaned)
    if match:
        return f"ORD-{match.group(1)}"
    return cleaned


class OrderRepository:
    """Stateless PostgreSQL repository for `orders` and cancellation-triggered `refunds`."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_by_order_id(self, order_id: str) -> Optional[Order]:
        """Fetch an order by normalized `order_id`."""
        normalized = normalize_order_id(order_id)
        async with self._session_factory() as session:
            result = await session.execute(
                select(Order).where(Order.order_id == normalized)
            )
            order = result.scalar_one_or_none()
            logger.info(
                "Order lookup by ID",
                extra={
                    "event": "db.query",
                    "data": {"table": "orders", "action": "get_by_order_id", "found": order is not None},
                },
            )
            return order

    async def get_latest_by_customer(self, customer_id: int) -> Optional[Order]:
        """Fetch the most recent order for an authenticated customer."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Order)
                .where(Order.customer_id == customer_id)
                .order_by(desc(Order.order_date))
                .limit(1)
            )
            order = result.scalar_one_or_none()
            logger.info(
                "Latest order lookup for customer",
                extra={
                    "event": "db.query",
                    "data": {"table": "orders", "action": "get_latest_by_customer", "found": order is not None},
                },
            )
            return order

    async def list_by_customer(self, customer_id: int, limit: int = 5) -> list[Order]:
        """List recent orders for an authenticated customer."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Order)
                .where(Order.customer_id == customer_id)
                .order_by(desc(Order.order_date))
                .limit(limit)
            )
            orders = list(result.scalars().all())
            logger.info(
                "Customer order list query",
                extra={
                    "event": "db.query",
                    "data": {"table": "orders", "action": "list_by_customer", "count": len(orders)},
                },
            )
            return orders

    async def cancel_order(
        self, order_id: str, customer_id: int
    ) -> tuple[Order, Optional[Refund]]:
        """Cancel an eligible order and atomically create a pending refund if prepaid."""
        normalized = normalize_order_id(order_id)
        now = datetime.now(timezone.utc)

        async with self._session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    select(Order)
                    .where(Order.order_id == normalized, Order.customer_id == customer_id)
                    .with_for_update()
                )
                order = result.scalar_one_or_none()
                if order is None:
                    raise OrderNotFoundError(normalized)

                if order.status not in CANCELLABLE_STATUSES:
                    raise OrderBusinessRuleError(
                        code="cancel_not_allowed",
                        message=(
                            f"Order {order.order_id} cannot be cancelled because its status "
                            f"is {order.status}."
                        ),
                        order_id=order.order_id,
                        current_status=order.status,
                    )

                was_paid = order.payment_status == "paid"
                order.status = "cancelled"
                order.updated_at = now

                created_refund: Optional[Refund] = None
                if was_paid:
                    order.payment_status = "refund_pending"
                    await session.execute(text("SELECT pg_advisory_xact_lock(982451653)"))
                    next_num = int(
                        (
                            await session.execute(
                                text(
                                    "SELECT COALESCE(MAX(CAST(SUBSTRING(refund_id FROM 5) AS INTEGER)), 5000) + 1 "
                                    "FROM refunds WHERE refund_id ~ '^REF-[0-9]+$'"
                                )
                            )
                        ).scalar_one()
                    )
                    created_refund = Refund(
                        refund_id=f"REF-{next_num}",
                        order_id=order.order_id,
                        customer_id=customer_id,
                        amount=order.amount,
                        status="pending",
                        initiated_at=now,
                        expected_by=now.date() + timedelta(days=5),
                        is_escalated=False,
                        updated_at=now,
                    )
                    session.add(created_refund)

                await session.flush()

            logger.info(
                "Order cancelled",
                extra={
                    "event": "db.query",
                    "data": {
                        "table": "orders",
                        "action": "cancel_order",
                        "order_id": order.order_id,
                        "refund_created": created_refund is not None,
                    },
                },
            )
            return order, created_refund

    async def request_return(self, order_id: str, customer_id: int) -> Order:
        """Request a return for a delivered order within its return window."""
        normalized = normalize_order_id(order_id)
        now = datetime.now(timezone.utc)

        async with self._session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    select(Order)
                    .where(Order.order_id == normalized, Order.customer_id == customer_id)
                    .with_for_update()
                )
                order = result.scalar_one_or_none()
                if order is None:
                    raise OrderNotFoundError(normalized)

                if order.status in ("return_requested", "returned"):
                    raise OrderBusinessRuleError(
                        code="return_already_requested",
                        message=f"A return is already in progress or completed for {order.order_id}.",
                        order_id=order.order_id,
                        current_status=order.status,
                    )

                if order.status != "delivered" or order.delivered_at is None:
                    raise OrderBusinessRuleError(
                        code="return_not_delivered",
                        message=(
                            f"Order {order.order_id} cannot be returned because it has not been "
                            f"delivered yet (current status: {order.status})."
                        ),
                        order_id=order.order_id,
                        current_status=order.status,
                    )

                window_deadline = order.delivered_at + timedelta(days=order.return_window_days)
                if now > window_deadline:
                    raise OrderBusinessRuleError(
                        code="return_window_expired",
                        message=(
                            f"The {order.return_window_days}-day return window for order "
                            f"{order.order_id} has expired."
                        ),
                        order_id=order.order_id,
                        current_status=order.status,
                    )

                order.status = "return_requested"
                order.updated_at = now
                await session.flush()

            logger.info(
                "Order return requested",
                extra={
                    "event": "db.query",
                    "data": {"table": "orders", "action": "request_return", "order_id": order.order_id},
                },
            )
            return order
