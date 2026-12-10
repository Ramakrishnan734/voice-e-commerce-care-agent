"""Idempotent PostgreSQL schema initializer and mock e-commerce data seeder."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import Complaint, Customer, Order, Refund
from app.db.session import create_engine_and_session_factory

_INIT_SQL_PATH = Path(__file__).resolve().parent / "init.sql"


async def _ensure_schema(session: AsyncSession) -> None:
    """Apply `init.sql` statements idempotently."""
    sql_text = _INIT_SQL_PATH.read_text(encoding="utf-8")
    statements = [stmt.strip() for stmt in sql_text.split(";") if stmt.strip()]
    for stmt in statements:
        await session.execute(text(stmt))


async def seed_database(database_url: Optional[str] = None) -> dict[str, int]:
    """Ensure schema exists and idempotently seed customers, orders, complaints, and refunds."""
    settings = get_settings()
    engine, session_factory = create_engine_and_session_factory(
        database_url or settings.database_url
    )
    now = datetime.now(timezone.utc)
    today = now.date()

    try:
        async with session_factory() as session:
            async with session.begin():
                await _ensure_schema(session)

                customers_data = [
                    {
                        "customer_code": "CUST-101",
                        "full_name": "Aarav Sharma",
                        "mobile_number": "9876543210",
                        "email": "aarav.sharma@example.com",
                        "is_phone_verified": True,
                    },
                    {
                        "customer_code": "CUST-102",
                        "full_name": "Priya Nair",
                        "mobile_number": "9123456789",
                        "email": "priya.nair@example.com",
                        "is_phone_verified": True,
                    },
                    {
                        "customer_code": "CUST-103",
                        "full_name": "Rohan Verma",
                        "mobile_number": "9988776655",
                        "email": "rohan.verma@example.com",
                        "is_phone_verified": True,
                    },
                ]
                await session.execute(
                    pg_insert(Customer)
                    .values(customers_data)
                    .on_conflict_do_nothing(index_elements=["customer_code"])
                )
                await session.execute(
                    text(
                        "UPDATE customers SET is_phone_verified = TRUE "
                        "WHERE customer_code IN ('CUST-101', 'CUST-102', 'CUST-103')"
                    )
                )

                customer_rows = (
                    await session.execute(select(Customer.customer_code, Customer.id))
                ).all()
                customer_map = {code: cid for code, cid in customer_rows}

                orders_data = [
                    {
                        "order_id": "ORD-1001",
                        "customer_id": customer_map["CUST-101"],
                        "item_name": "Sony WH-1000XM5 Headphones",
                        "item_category": "Electronics",
                        "amount": Decimal("24999.00"),
                        "status": "confirmed",
                        "payment_status": "paid",
                        "order_date": now - timedelta(days=1),
                        "estimated_delivery": today + timedelta(days=3),
                        "delivered_at": None,
                        "return_window_days": 7,
                        "tracking_number": "TRK-88001",
                    },
                    {
                        "order_id": "ORD-1002",
                        "customer_id": customer_map["CUST-101"],
                        "item_name": "Apple Watch Series 10",
                        "item_category": "Electronics",
                        "amount": Decimal("46900.00"),
                        "status": "shipped",
                        "payment_status": "paid",
                        "order_date": now - timedelta(days=3),
                        "estimated_delivery": today + timedelta(days=2),
                        "delivered_at": None,
                        "return_window_days": 7,
                        "tracking_number": "TRK-88002",
                    },
                    {
                        "order_id": "ORD-1003",
                        "customer_id": customer_map["CUST-101"],
                        "item_name": "Nike Air Zoom Pegasus 41",
                        "item_category": "Footwear",
                        "amount": Decimal("11895.00"),
                        "status": "delivered",
                        "payment_status": "paid",
                        "order_date": now - timedelta(days=5),
                        "estimated_delivery": today - timedelta(days=2),
                        "delivered_at": now - timedelta(days=2),
                        "return_window_days": 7,
                        "tracking_number": "TRK-88003",
                    },
                    {
                        "order_id": "ORD-1004",
                        "customer_id": customer_map["CUST-102"],
                        "item_name": "Kindle Paperwhite 16GB",
                        "item_category": "Electronics",
                        "amount": Decimal("16999.00"),
                        "status": "delivered",
                        "payment_status": "paid",
                        "order_date": now - timedelta(days=20),
                        "estimated_delivery": today - timedelta(days=15),
                        "delivered_at": now - timedelta(days=15),
                        "return_window_days": 7,
                        "tracking_number": "TRK-88004",
                    },
                    {
                        "order_id": "ORD-1005",
                        "customer_id": customer_map["CUST-102"],
                        "item_name": "Prestige Electric Kettle 1.5L",
                        "item_category": "Home Appliances",
                        "amount": Decimal("1499.00"),
                        "status": "cancelled",
                        "payment_status": "refund_pending",
                        "order_date": now - timedelta(days=8),
                        "estimated_delivery": None,
                        "delivered_at": None,
                        "return_window_days": 7,
                        "tracking_number": "TRK-88005",
                    },
                    {
                        "order_id": "ORD-1006",
                        "customer_id": customer_map["CUST-103"],
                        "item_name": "Logitech MX Master 3S Mouse",
                        "item_category": "Accessories",
                        "amount": Decimal("8995.00"),
                        "status": "packed",
                        "payment_status": "cod_pending",
                        "order_date": now - timedelta(days=1),
                        "estimated_delivery": today + timedelta(days=4),
                        "delivered_at": None,
                        "return_window_days": 7,
                        "tracking_number": "TRK-88006",
                    },
                ]
                await session.execute(
                    pg_insert(Order)
                    .values(orders_data)
                    .on_conflict_do_nothing(index_elements=["order_id"])
                )

                complaints_data = [
                    {
                        "ticket_id": "CMP-1001",
                        "order_id": "ORD-1003",
                        "customer_id": customer_map["CUST-101"],
                        "issue_type": "defective",
                        "description": "Left shoe sole has minor stitching defect",
                        "status": "in_review",
                    }
                ]
                await session.execute(
                    pg_insert(Complaint)
                    .values(complaints_data)
                    .on_conflict_do_nothing(index_elements=["ticket_id"])
                )
                await session.execute(
                    text(
                        "SELECT setval('complaint_ticket_seq', "
                        "GREATEST((SELECT last_value FROM complaint_ticket_seq), 1001), true)"
                    )
                )

                refunds_data = [
                    {
                        "refund_id": "REF-5001",
                        "order_id": "ORD-1005",
                        "customer_id": customer_map["CUST-102"],
                        "amount": Decimal("1499.00"),
                        "status": "pending",
                        "initiated_at": now - timedelta(days=6),
                        "expected_by": today - timedelta(days=2),
                        "is_escalated": False,
                    },
                    {
                        "refund_id": "REF-5002",
                        "order_id": "ORD-1004",
                        "customer_id": customer_map["CUST-102"],
                        "amount": Decimal("16999.00"),
                        "status": "completed",
                        "initiated_at": now - timedelta(days=10),
                        "expected_by": today - timedelta(days=5),
                        "is_escalated": False,
                    },
                ]
                await session.execute(
                    pg_insert(Refund)
                    .values(refunds_data)
                    .on_conflict_do_nothing(index_elements=["refund_id"])
                )

                counts = {
                    "customers": int(
                        (await session.execute(select(func.count()).select_from(Customer))).scalar_one()
                    ),
                    "orders": int(
                        (await session.execute(select(func.count()).select_from(Order))).scalar_one()
                    ),
                    "complaints": int(
                        (await session.execute(select(func.count()).select_from(Complaint))).scalar_one()
                    ),
                    "refunds": int(
                        (await session.execute(select(func.count()).select_from(Refund))).scalar_one()
                    ),
                }
                return counts
    finally:
        await engine.dispose()


if __name__ == "__main__":
    summary = asyncio.run(seed_database())
    print(f"Seed complete: {summary}")
