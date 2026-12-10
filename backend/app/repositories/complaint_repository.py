"""PostgreSQL repository for complaint tickets (`CMP-XXXX`) with duplicate prevention."""

import logging
import re
from typing import Optional

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Complaint, Order
from app.repositories.order_repository import normalize_order_id

logger = logging.getLogger(__name__)

VALID_ISSUE_TYPES: frozenset[str] = frozenset(
    {"damaged_item", "wrong_item", "missing_item", "defective", "other"}
)
ACTIVE_COMPLAINT_STATUSES: frozenset[str] = frozenset({"open", "in_review"})
_CMP_PATTERN = re.compile(r"^CMP[\s_-]*(\d+)$")


class ComplaintOrderNotFoundError(Exception):
    """Raised when the referenced order does not exist or belongs to another customer."""

    def __init__(self, order_id: str) -> None:
        super().__init__(f"Order not found for complaint: {order_id}")
        self.order_id = order_id


class DuplicateOpenComplaintError(Exception):
    """Raised when an open/in-review complaint already exists for (order_id, issue_type)."""

    def __init__(self, ticket_id: str, order_id: str, issue_type: str) -> None:
        super().__init__(
            f"An active complaint ({ticket_id}) already exists for order {order_id} ({issue_type})."
        )
        self.ticket_id = ticket_id
        self.order_id = order_id
        self.issue_type = issue_type


class ComplaintNotFoundError(Exception):
    """Raised when a complaint ticket is not found or does not belong to the customer."""

    def __init__(self, ticket_id: str) -> None:
        super().__init__(f"Complaint ticket not found: {ticket_id}")
        self.ticket_id = ticket_id


def normalize_ticket_id(raw: str) -> str:
    """Normalize spoken or typed ticket IDs (e.g. 'cmp 1001' or '1001' -> 'CMP-1001')."""
    cleaned = raw.strip().upper()
    if cleaned.isdigit() and 3 <= len(cleaned) <= 6:
        return f"CMP-{cleaned}"
    match = _CMP_PATTERN.match(cleaned)
    if match:
        return f"CMP-{match.group(1)}"
    return cleaned


def normalize_issue_type(raw: Optional[str]) -> str:
    """Normalize issue type into one of the 5 PostgreSQL CHECK constraint values."""
    if not raw or not raw.strip():
        return "other"
    cleaned = raw.strip().lower().replace(" ", "_").replace("-", "_")
    if cleaned in VALID_ISSUE_TYPES:
        return cleaned
    if "damage" in cleaned or "broken" in cleaned:
        return "damaged_item"
    if "wrong" in cleaned:
        return "wrong_item"
    if "missing" in cleaned:
        return "missing_item"
    if "defect" in cleaned or "not_working" in cleaned or "faulty" in cleaned:
        return "defective"
    return "other"


def format_ticket_for_voice(ticket_id: str) -> str:
    """Format 'CMP-1001' as 'C M P, 1 0 0 1' for clear TTS playback."""
    if "-" in ticket_id:
        prefix, num = ticket_id.split("-", 1)
        return f"{' '.join(prefix)}, {' '.join(num)}"
    return " ".join(ticket_id)


class ComplaintRepository:
    """Stateless PostgreSQL repository for the `complaints` table and `complaint_ticket_seq`."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def find_open_duplicate(
        self, order_id: str, customer_id: int, issue_type: str
    ) -> Optional[Complaint]:
        """Check for an active (`open` or `in_review`) complaint on `(order_id, issue_type)`."""
        normalized_order = normalize_order_id(order_id)
        normalized_issue = normalize_issue_type(issue_type)
        async with self._session_factory() as session:
            result = await session.execute(
                select(Complaint)
                .where(
                    Complaint.order_id == normalized_order,
                    Complaint.customer_id == customer_id,
                    Complaint.issue_type == normalized_issue,
                    Complaint.status.in_(ACTIVE_COMPLAINT_STATUSES),
                )
                .limit(1)
            )
            return result.scalar_one_or_none()

    async def create_complaint(
        self,
        *,
        order_id: str,
        customer_id: int,
        issue_type: Optional[str],
        description: str,
    ) -> Complaint:
        """Create a sequence-backed `CMP-XXXX` complaint after ownership & duplicate checks."""
        normalized_order = normalize_order_id(order_id)
        normalized_issue = normalize_issue_type(issue_type)

        async with self._session_factory() as session:
            async with session.begin():
                order = (
                    await session.execute(
                        select(Order)
                        .where(
                            Order.order_id == normalized_order,
                            Order.customer_id == customer_id,
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if order is None:
                    raise ComplaintOrderNotFoundError(normalized_order)

                existing = (
                    await session.execute(
                        select(Complaint)
                        .where(
                            Complaint.order_id == normalized_order,
                            Complaint.customer_id == customer_id,
                            Complaint.issue_type == normalized_issue,
                            Complaint.status.in_(ACTIVE_COMPLAINT_STATUSES),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    raise DuplicateOpenComplaintError(
                        ticket_id=existing.ticket_id,
                        order_id=normalized_order,
                        issue_type=normalized_issue,
                    )

                seq_val = int(
                    (await session.execute(text("SELECT nextval('complaint_ticket_seq')"))).scalar_one()
                )
                ticket_id = f"CMP-{seq_val}"

                complaint = Complaint(
                    ticket_id=ticket_id,
                    order_id=normalized_order,
                    customer_id=customer_id,
                    issue_type=normalized_issue,
                    description=description.strip() or f"Customer reported {normalized_issue}",
                    status="open",
                )
                session.add(complaint)
                await session.flush()

            logger.info(
                "Complaint ticket created",
                extra={
                    "event": "db.query",
                    "data": {
                        "table": "complaints",
                        "action": "create_complaint",
                        "ticket_id": complaint.ticket_id,
                        "order_id": normalized_order,
                        "issue_type": normalized_issue,
                    },
                },
            )
            return complaint

    async def get_by_ticket_id(self, ticket_id: str, customer_id: int) -> Optional[Complaint]:
        """Fetch a complaint ticket owned by `customer_id`."""
        normalized = normalize_ticket_id(ticket_id)
        async with self._session_factory() as session:
            result = await session.execute(
                select(Complaint).where(
                    Complaint.ticket_id == normalized,
                    Complaint.customer_id == customer_id,
                )
            )
            return result.scalar_one_or_none()

    async def get_latest_by_customer(self, customer_id: int) -> Optional[Complaint]:
        """Fetch the most recent complaint ticket for `customer_id`."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Complaint)
                .where(Complaint.customer_id == customer_id)
                .order_by(desc(Complaint.created_at))
                .limit(1)
            )
            return result.scalar_one_or_none()
