"""PostgreSQL repository for refund status lookups and SLA-enforced escalations."""

from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Refund
from app.repositories.order_repository import normalize_order_id

logger = logging.getLogger(__name__)

ESCALATABLE_STATUSES: frozenset[str] = frozenset({"pending", "processing", "failed"})
PENDING_ESCALATION_MIN_DAYS = 3
_REF_PATTERN = re.compile(r"^REF[\s_-]*(\d+)$")


class RefundNotFoundError(Exception):
    """Raised when a refund record is missing or belongs to another customer."""

    def __init__(self, reference: str) -> None:
        super().__init__(f"Refund not found: {reference}")
        self.reference = reference


class RefundBusinessRuleError(Exception):
    """Raised when deterministic refund escalation eligibility rules reject an action."""

    def __init__(
        self,
        code: str,
        message: str,
        refund_id: str,
        current_status: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.refund_id = refund_id
        self.current_status = current_status


def normalize_refund_id(raw: str) -> str:
    """Normalize spoken or typed refund IDs (e.g. 'ref 5001' or '5001' -> 'REF-5001')."""
    cleaned = raw.strip().upper()
    if cleaned.isdigit() and 3 <= len(cleaned) <= 6:
        return f"REF-{cleaned}"
    match = _REF_PATTERN.match(cleaned)
    if match:
        return f"REF-{match.group(1)}"
    return cleaned


class RefundRepository:
    """Stateless PostgreSQL repository for the `refunds` table."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_by_refund_id(self, refund_id: str, customer_id: int) -> Optional[Refund]:
        """Fetch a refund by normalized `refund_id` owned by `customer_id`."""
        normalized = normalize_refund_id(refund_id)
        async with self._session_factory() as session:
            result = await session.execute(
                select(Refund).where(
                    Refund.refund_id == normalized,
                    Refund.customer_id == customer_id,
                )
            )
            return result.scalar_one_or_none()

    async def get_by_order_id(self, order_id: str, customer_id: int) -> Optional[Refund]:
        """Fetch the latest refund for `(order_id, customer_id)`."""
        normalized_order = normalize_order_id(order_id)
        async with self._session_factory() as session:
            result = await session.execute(
                select(Refund)
                .where(
                    Refund.order_id == normalized_order,
                    Refund.customer_id == customer_id,
                )
                .order_by(desc(Refund.initiated_at))
                .limit(1)
            )
            return result.scalar_one_or_none()

    async def get_latest_by_customer(self, customer_id: int) -> Optional[Refund]:
        """Fetch the most recent refund for `customer_id`."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Refund)
                .where(Refund.customer_id == customer_id)
                .order_by(desc(Refund.initiated_at))
                .limit(1)
            )
            return result.scalar_one_or_none()

    async def escalate_refund(
        self,
        *,
        customer_id: int,
        refund_id: Optional[str] = None,
        order_id: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> Refund:
        """Escalate an eligible delayed or failed refund inside a PostgreSQL transaction."""
        now = datetime.now(timezone.utc)
        today = now.date()

        async with self._session_factory() as session:
            async with session.begin():
                refund: Optional[Refund] = None
                reference = refund_id or order_id or "unknown"

                if refund_id:
                    norm_ref = normalize_refund_id(refund_id)
                    reference = norm_ref
                    refund = (
                        await session.execute(
                            select(Refund)
                            .where(
                                Refund.refund_id == norm_ref,
                                Refund.customer_id == customer_id,
                            )
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                elif order_id:
                    norm_ord = normalize_order_id(order_id)
                    reference = norm_ord
                    refund = (
                        await session.execute(
                            select(Refund)
                            .where(
                                Refund.order_id == norm_ord,
                                Refund.customer_id == customer_id,
                            )
                            .order_by(desc(Refund.initiated_at))
                            .limit(1)
                            .with_for_update()
                        )
                    ).scalar_one_or_none()

                if refund is None:
                    raise RefundNotFoundError(reference)

                if refund.is_escalated or refund.status == "escalated":
                    raise RefundBusinessRuleError(
                        code="refund_already_escalated",
                        message=(
                            f"Refund {refund.refund_id} for order {refund.order_id} has already "
                            "been escalated to our priority billing team."
                        ),
                        refund_id=refund.refund_id,
                        current_status=refund.status,
                    )

                if refund.status == "completed":
                    raise RefundBusinessRuleError(
                        code="refund_already_completed",
                        message=(
                            f"Refund {refund.refund_id} for order {refund.order_id} is already "
                            "completed and cannot be escalated."
                        ),
                        refund_id=refund.refund_id,
                        current_status=refund.status,
                    )

                if refund.status not in ESCALATABLE_STATUSES:
                    raise RefundBusinessRuleError(
                        code="refund_not_escalatable",
                        message=(
                            f"Refund {refund.refund_id} cannot be escalated in its current status "
                            f"({refund.status})."
                        ),
                        refund_id=refund.refund_id,
                        current_status=refund.status,
                    )

                sla_breached = (
                    (refund.expected_by is not None and today > refund.expected_by)
                    or refund.status == "failed"
                    or (now - refund.initiated_at) >= timedelta(days=PENDING_ESCALATION_MIN_DAYS)
                )
                if not sla_breached:
                    raise RefundBusinessRuleError(
                        code="refund_within_sla",
                        message=(
                            f"Refund {refund.refund_id} is still within its expected processing "
                            "window and is not eligible for escalation yet."
                        ),
                        refund_id=refund.refund_id,
                        current_status=refund.status,
                    )

                refund.status = "escalated"
                refund.is_escalated = True
                refund.escalated_at = now
                refund.escalation_reason = (
                    reason.strip() if reason and reason.strip() else "Customer requested escalation"
                )
                refund.updated_at = now
                await session.flush()

            logger.info(
                "Refund escalated",
                extra={
                    "event": "db.query",
                    "data": {
                        "table": "refunds",
                        "action": "escalate_refund",
                        "refund_id": refund.refund_id,
                        "order_id": refund.order_id,
                    },
                },
            )
            return refund
