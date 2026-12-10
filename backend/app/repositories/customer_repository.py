"""PostgreSQL repository for customer authentication lookups (mobile number, no OTP)."""

import logging
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import mask_mobile_number
from app.db.models import Customer

logger = logging.getLogger(__name__)

_SPOKEN_DIGITS: dict[str, str] = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}


def normalize_mobile_number(raw: Optional[str]) -> Optional[str]:
    """Normalize a spoken or formatted mobile number to 10 digits, or return None.

    Strips `+91` / `91` country code, leading `0`, spaces, hyphens, and punctuation.
    Also handles spoken digit words (e.g. 'nine eight seven six five four three two one zero').
    """
    if not raw or not raw.strip():
        return None

    digits = re.sub(r"\D", "", raw)
    if len(digits) < 10:
        tokens = re.findall(r"[a-z]+|\d+", raw.lower())
        converted = "".join(
            _SPOKEN_DIGITS[tok] if tok in _SPOKEN_DIGITS else (tok if tok.isdigit() else "")
            for tok in tokens
        )
        if len(converted) >= 10:
            digits = converted

    if len(digits) == 13 and digits.startswith("091"):
        digits = digits[3:]
    elif len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]

    if len(digits) == 10 and digits.isdigit():
        return digits
    return None


class CustomerRepository:
    """Stateless PostgreSQL repository for the `customers` table."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_by_mobile(self, mobile_number: str) -> Optional[Customer]:
        """Look up a registered customer by normalized 10-digit mobile number."""
        normalized = normalize_mobile_number(mobile_number)
        if normalized is None:
            return None

        async with self._session_factory() as session:
            result = await session.execute(
                select(Customer).where(Customer.mobile_number == normalized)
            )
            customer = result.scalar_one_or_none()
            logger.info(
                "Customer lookup by mobile",
                extra={
                    "event": "db.query",
                    "data": {
                        "table": "customers",
                        "action": "get_by_mobile",
                        "mobile_masked": mask_mobile_number(normalized),
                        "found": customer is not None,
                    },
                },
            )
            return customer

    async def get_verified_by_mobile(self, mobile_number: str) -> Optional[Customer]:
        """Look up a registered customer whose mobile number is explicitly verified."""
        normalized = normalize_mobile_number(mobile_number)
        if normalized is None:
            return None

        async with self._session_factory() as session:
            result = await session.execute(
                select(Customer).where(
                    Customer.mobile_number == normalized,
                    Customer.is_phone_verified.is_(True),
                )
            )
            customer = result.scalar_one_or_none()
            logger.info(
                "Verified customer lookup by mobile",
                extra={
                    "event": "db.query",
                    "data": {
                        "table": "customers",
                        "action": "get_verified_by_mobile",
                        "mobile_masked": mask_mobile_number(normalized),
                        "found": customer is not None,
                    },
                },
            )
            return customer

    async def get_by_id(self, customer_id: int) -> Optional[Customer]:
        """Look up a registered customer by primary key ID."""
        async with self._session_factory() as session:
            result = await session.execute(select(Customer).where(Customer.id == customer_id))
            return result.scalar_one_or_none()
