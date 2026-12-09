"""PostgreSQL repository package exports."""

from app.repositories.complaint_repository import (
    ComplaintNotFoundError,
    ComplaintOrderNotFoundError,
    ComplaintRepository,
    DuplicateOpenComplaintError,
    format_ticket_for_voice,
    normalize_issue_type,
    normalize_ticket_id,
)
from app.repositories.customer_repository import CustomerRepository, normalize_mobile_number
from app.repositories.order_repository import (
    OrderBusinessRuleError,
    OrderNotFoundError,
    OrderRepository,
    normalize_order_id,
)
from app.repositories.refund_repository import (
    RefundBusinessRuleError,
    RefundNotFoundError,
    RefundRepository,
    normalize_refund_id,
)

__all__ = [
    "ComplaintNotFoundError",
    "ComplaintOrderNotFoundError",
    "ComplaintRepository",
    "CustomerRepository",
    "DuplicateOpenComplaintError",
    "OrderBusinessRuleError",
    "OrderNotFoundError",
    "OrderRepository",
    "RefundBusinessRuleError",
    "RefundNotFoundError",
    "RefundRepository",
    "format_ticket_for_voice",
    "normalize_issue_type",
    "normalize_mobile_number",
    "normalize_order_id",
    "normalize_refund_id",
    "normalize_ticket_id",
]
