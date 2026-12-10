"""PostgreSQL and Redis integration tests for OrderRepository and OrderAgent."""

import ast
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.agents.order_agent import OrderAgent
from app.contracts.agent_contracts import (
    AgentInput,
    AuthContext,
    ConversationContextSnapshot,
    ExtractedEntities,
)
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.db.models import Customer, Order, Refund
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories.order_repository import OrderRepository
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore


class _StubClassifier(IntentClassifier):
    def __init__(self, responses: list[IntentClassification]) -> None:
        self._responses = list(responses)

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        assert isinstance(session_state, SessionState)
        return self._responses.pop(0)


@pytest_asyncio.fixture
async def db_env():
    await seed_database()
    settings = Settings()
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    try:
        async with session_factory() as session:
            customers = (await session.execute(select(Customer))).scalars().all()
            customer_ids = {c.customer_code: c.id for c in customers}
        yield session_factory, customer_ids
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def redis_store() -> AsyncIterator[RedisSessionStore]:
    settings = Settings()
    client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(client, ttl_seconds=120, key_prefix="test:order:")
    try:
        yield store
    finally:
        await close_redis_client(client)


async def _insert_temp_order(
    session_factory,
    *,
    order_id: str,
    customer_id: int,
    status: str,
    payment_status: str,
    delivered_days_ago: int | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    delivered_at = (
        now - timedelta(days=delivered_days_ago) if delivered_days_ago is not None else None
    )
    async with session_factory() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.order_id == order_id))
            await session.execute(delete(Order).where(Order.order_id == order_id))
            session.add(
                Order(
                    order_id=order_id,
                    customer_id=customer_id,
                    item_name="Test Wireless Keyboard",
                    item_category="Electronics",
                    amount=Decimal("2999.00"),
                    status=status,
                    payment_status=payment_status,
                    order_date=now - timedelta(days=2),
                    estimated_delivery=(now + timedelta(days=3)).date(),
                    delivered_at=delivered_at,
                    return_window_days=7,
                    tracking_number="TRK-TEST-01",
                )
            )


def _otp_auth(customer_id: int, customer_name: str | None = None) -> AuthContext:
    now = datetime.now(timezone.utc)
    return AuthContext(
        is_authenticated=True,
        auth_stage="verified",
        auth_method="otp_verified",
        customer_id=customer_id,
        customer_name=customer_name,
        authenticated_at=now,
        auth_expires_at=now + timedelta(minutes=15),
    )


async def _cleanup_temp_order(session_factory, order_id: str) -> None:
    async with session_factory() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.order_id == order_id))
            await session.execute(delete(Order).where(Order.order_id == order_id))


@pytest.mark.asyncio
async def test_order_agent_track_explicit_id_unauthenticated_no_pii(db_env) -> None:
    session_factory, _ = db_env
    agent = OrderAgent(OrderRepository(session_factory))

    output = await agent.execute(
        AgentInput(
            session_id="sess-track",
            turn_id=1,
            user_transcript="Where is my order ORD-1002?",
            intent="order",
            sub_action="track",
            extracted_entities=ExtractedEntities(order_id="ORD-1002"),
            auth_context=AuthContext(is_authenticated=False),
        )
    )

    assert output.status == "success"
    assert output.context_updates.last_order_id == "ORD-1002"
    assert "Apple Watch Series 10" in output.customer_response
    assert "shipped" in output.customer_response.lower()
    assert "Aarav" not in output.customer_response
    assert "9876543210" not in output.customer_response
    assert "example.com" not in output.customer_response
    # Decision 4: backend omits sensitive tracking_number & payment_status before OTP verification
    assert "tracking_number" not in output.structured_data
    assert "payment_status" not in output.structured_data
    assert output.structured_data["order_id"] == "ORD-1002"
    assert output.structured_data["status"] == "shipped"


@pytest.mark.asyncio
async def test_order_agent_track_normalizes_spoken_order_id(db_env) -> None:
    session_factory, _ = db_env
    agent = OrderAgent(OrderRepository(session_factory))

    for spoken in ("ord 1002", "1002"):
        output = await agent.execute(
            AgentInput(
                session_id="sess-norm",
                turn_id=1,
                user_transcript=f"Track {spoken}",
                intent="order",
                sub_action="track",
                extracted_entities=ExtractedEntities(order_id=spoken),
                auth_context=AuthContext(is_authenticated=False),
            )
        )
        assert output.status == "success"
        assert output.context_updates.last_order_id == "ORD-1002"


@pytest.mark.asyncio
async def test_order_agent_track_not_found_and_wrong_owner(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = OrderAgent(OrderRepository(session_factory))

    missing = await agent.execute(
        AgentInput(
            session_id="sess-miss",
            turn_id=1,
            user_transcript="Track ORD-9999",
            intent="order",
            sub_action="track",
            extracted_entities=ExtractedEntities(order_id="ORD-9999"),
        )
    )
    assert missing.status == "not_found"

    wrong_owner = await agent.execute(
        AgentInput(
            session_id="sess-owner",
            turn_id=1,
            user_transcript="Track ORD-1006",
            intent="order",
            sub_action="track",
            extracted_entities=ExtractedEntities(order_id="ORD-1006"),
            auth_context=_otp_auth(customer_ids["CUST-101"], "Aarav Sharma"),
        )
    )
    assert wrong_owner.status == "not_found"


@pytest.mark.asyncio
async def test_order_agent_list_and_latest_for_authenticated_customer(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = OrderAgent(OrderRepository(session_factory))
    auth = _otp_auth(customer_ids["CUST-101"], "Aarav Sharma")

    listed = await agent.execute(
        AgentInput(
            session_id="sess-list",
            turn_id=1,
            user_transcript="List my orders",
            intent="order",
            sub_action="list",
            auth_context=auth,
        )
    )
    assert listed.status == "success"
    assert len(listed.structured_data["orders"]) == 3
    assert listed.context_updates.last_order_id == "ORD-1001"

    latest = await agent.execute(
        AgentInput(
            session_id="sess-latest",
            turn_id=2,
            user_transcript="Track my latest order",
            intent="order",
            sub_action="track",
            auth_context=auth,
        )
    )
    assert latest.status == "success"
    assert latest.context_updates.last_order_id == "ORD-1001"
    # OTP-verified tracking includes sensitive fields omitted for unauthenticated callers
    assert "tracking_number" in latest.structured_data
    assert "payment_status" in latest.structured_data


@pytest.mark.asyncio
async def test_order_agent_cancel_paid_order_creates_pending_refund_atomically(db_env) -> None:
    session_factory, customer_ids = db_env
    temp_id = "ORD-T901"
    await _insert_temp_order(
        session_factory,
        order_id=temp_id,
        customer_id=customer_ids["CUST-101"],
        status="confirmed",
        payment_status="paid",
    )
    agent = OrderAgent(OrderRepository(session_factory))

    try:
        output = await agent.execute(
            AgentInput(
                session_id="sess-cancel-paid",
                turn_id=1,
                user_transcript=f"Cancel {temp_id}",
                intent="order",
                sub_action="cancel",
                extracted_entities=ExtractedEntities(order_id=temp_id),
                auth_context=_otp_auth(customer_ids["CUST-101"]),
            )
        )
        assert output.status == "success"
        refund_id = output.context_updates.last_refund_id
        assert refund_id is not None and refund_id.startswith("REF-")
        assert refund_id in output.customer_response

        async with session_factory() as session:
            order = (
                await session.execute(select(Order).where(Order.order_id == temp_id))
            ).scalar_one()
            refund = (
                await session.execute(select(Refund).where(Refund.order_id == temp_id))
            ).scalar_one()
            assert order.status == "cancelled"
            assert order.payment_status == "refund_pending"
            assert refund.refund_id == refund_id
            assert refund.status == "pending"
            assert refund.amount == Decimal("2999.00")
    finally:
        await _cleanup_temp_order(session_factory, temp_id)


@pytest.mark.asyncio
async def test_order_agent_cancel_cod_order_does_not_create_refund(db_env) -> None:
    session_factory, customer_ids = db_env
    temp_id = "ORD-T902"
    await _insert_temp_order(
        session_factory,
        order_id=temp_id,
        customer_id=customer_ids["CUST-103"],
        status="packed",
        payment_status="cod_pending",
    )
    agent = OrderAgent(OrderRepository(session_factory))

    try:
        output = await agent.execute(
            AgentInput(
                session_id="sess-cancel-cod",
                turn_id=1,
                user_transcript=f"Cancel {temp_id}",
                intent="order",
                sub_action="cancel",
                extracted_entities=ExtractedEntities(order_id=temp_id),
                auth_context=_otp_auth(customer_ids["CUST-103"]),
            )
        )
        assert output.status == "success"
        assert output.context_updates.last_refund_id is None
        assert "no refund is needed" in output.customer_response.lower()

        async with session_factory() as session:
            refund = (
                await session.execute(select(Refund).where(Refund.order_id == temp_id))
            ).scalar_one_or_none()
            assert refund is None
    finally:
        await _cleanup_temp_order(session_factory, temp_id)


@pytest.mark.asyncio
async def test_order_agent_cancel_rejects_shipped_and_delivered_orders(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = OrderAgent(OrderRepository(session_factory))
    auth = _otp_auth(customer_ids["CUST-101"])

    for oid in ("ORD-1002", "ORD-1003"):
        output = await agent.execute(
            AgentInput(
                session_id="sess-rej",
                turn_id=1,
                user_transcript=f"Cancel {oid}",
                intent="order",
                sub_action="cancel",
                extracted_entities=ExtractedEntities(order_id=oid),
                auth_context=auth,
            )
        )
        assert output.status == "business_rule_violation"
        assert output.error is not None
        assert output.error.code == "cancel_not_allowed"


@pytest.mark.asyncio
async def test_order_agent_return_eligible_order_and_rejects_expired_or_unshipped(db_env) -> None:
    session_factory, customer_ids = db_env
    temp_id = "ORD-T903"
    await _insert_temp_order(
        session_factory,
        order_id=temp_id,
        customer_id=customer_ids["CUST-101"],
        status="delivered",
        payment_status="paid",
        delivered_days_ago=2,
    )
    agent = OrderAgent(OrderRepository(session_factory))

    try:
        ok = await agent.execute(
            AgentInput(
                session_id="sess-ret-ok",
                turn_id=1,
                user_transcript=f"Return {temp_id}",
                intent="order",
                sub_action="return",
                extracted_entities=ExtractedEntities(order_id=temp_id),
                auth_context=_otp_auth(customer_ids["CUST-101"]),
            )
        )
        assert ok.status == "success"
        assert "return request" in ok.customer_response.lower()

        expired = await agent.execute(
            AgentInput(
                session_id="sess-ret-exp",
                turn_id=1,
                user_transcript="Return ORD-1004",
                intent="order",
                sub_action="return",
                extracted_entities=ExtractedEntities(order_id="ORD-1004"),
                auth_context=_otp_auth(customer_ids["CUST-102"]),
            )
        )
        assert expired.status == "business_rule_violation"
        assert expired.error is not None and expired.error.code == "return_window_expired"

        not_delivered = await agent.execute(
            AgentInput(
                session_id="sess-ret-ship",
                turn_id=1,
                user_transcript="Return ORD-1002",
                intent="order",
                sub_action="return",
                extracted_entities=ExtractedEntities(order_id="ORD-1002"),
                auth_context=_otp_auth(customer_ids["CUST-101"]),
            )
        )
        assert not_delivered.status == "business_rule_violation"
        assert (
            not_delivered.error is not None
            and not_delivered.error.code == "return_not_delivered"
        )
    finally:
        await _cleanup_temp_order(session_factory, temp_id)


@pytest.mark.asyncio
async def test_orchestrator_multiturn_track_then_cancel_it_against_real_postgres_and_redis(
    db_env, redis_store: RedisSessionStore
) -> None:
    session_factory, customer_ids = db_env
    temp_id = "ORD-T904"
    await _insert_temp_order(
        session_factory,
        order_id=temp_id,
        customer_id=customer_ids["CUST-101"],
        status="confirmed",
        payment_status="paid",
    )

    sid = f"mt-{uuid4().hex}"
    now = datetime.now(timezone.utc)
    state = await redis_store.create_session(sid)
    state.auth.is_authenticated = True
    state.auth.auth_stage = "verified"
    state.auth.auth_method = "otp_verified"
    state.auth.customer_id = customer_ids["CUST-101"]
    state.auth.customer_name = "Aarav Sharma"
    state.auth.authenticated_at = now
    state.auth.auth_expires_at = now + timedelta(minutes=15)
    await redis_store.save_session(state)

    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id=temp_id),
            ),
            IntentClassification(
                intent="order",
                sub_action="cancel",
                confidence=0.94,
                entities=ExtractedEntities(),
            ),
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_store,
        classifier=classifier,
        settings=Settings(),
        agents={"order": OrderAgent(OrderRepository(session_factory))},
    )

    try:
        t1 = await graph.run_turn(sid, f"Where is my order {temp_id}?")
        assert t1.status == "success"
        assert temp_id in t1.response_text

        t2 = await graph.run_turn(sid, "Cancel it")
        assert t2.status == "success"
        assert "cancelled" in t2.response_text.lower()

        saved = await redis_store.get_session(sid)
        assert saved is not None
        assert saved.context.last_order_id == temp_id
        assert saved.context.last_refund_id is not None
        assert saved.turn_count == 2
    finally:
        await redis_store.delete_session(sid)
        await _cleanup_temp_order(session_factory, temp_id)


def test_order_agent_stateless_no_redis_import() -> None:
    root = Path(__file__).resolve().parents[1] / "app"
    for rel in ("agents/order_agent.py", "repositories/order_repository.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("redis" not in alias.name.lower() for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "redis" not in node.module.lower()
