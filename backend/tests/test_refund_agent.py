"""PostgreSQL and Redis integration tests for RefundRepository and RefundAgent."""

import ast
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.agents import AuthAgent, RefundAgent
from app.contracts.agent_contracts import AgentInput, AuthContext, ExtractedEntities
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.db.models import Customer, Refund
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories import CustomerRepository, RefundRepository
from app.services.otp import MockOTPDeliveryService
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore


def _otp_auth(customer_id: int) -> AuthContext:
    now = datetime.now(timezone.utc)
    return AuthContext(
        is_authenticated=True,
        auth_stage="verified",
        auth_method="otp_verified",
        customer_id=customer_id,
        authenticated_at=now,
        auth_expires_at=now + timedelta(minutes=15),
    )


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
    store = RedisSessionStore(client, ttl_seconds=120, key_prefix="test:ref:")
    try:
        yield store
    finally:
        await close_redis_client(client)


async def _insert_temp_refund(
    session_factory,
    *,
    refund_id: str,
    order_id: str,
    customer_id: int,
    status: str,
    initiated_days_ago: int,
    expected_offset_days: int,
) -> None:
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.refund_id == refund_id))
            session.add(
                Refund(
                    refund_id=refund_id,
                    order_id=order_id,
                    customer_id=customer_id,
                    amount=Decimal("1499.00"),
                    status=status,
                    initiated_at=now - timedelta(days=initiated_days_ago),
                    expected_by=now.date() + timedelta(days=expected_offset_days),
                    is_escalated=False,
                )
            )


async def _delete_temp_refunds(session_factory, refund_ids: list[str]) -> None:
    if not refund_ids:
        return
    async with session_factory() as session:
        async with session.begin():
            await session.execute(delete(Refund).where(Refund.refund_id.in_(refund_ids)))


@pytest.mark.asyncio
async def test_refund_agent_check_status_by_refund_id_order_id_and_ownership(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = RefundAgent(RefundRepository(session_factory))
    priya_auth = _otp_auth(customer_ids["CUST-102"])

    by_ref = await agent.execute(
        AgentInput(
            session_id="sess-ref-1",
            turn_id=1,
            user_transcript="What is the status of REF-5001?",
            intent="refund",
            sub_action="check_status",
            extracted_entities=ExtractedEntities(refund_id="REF-5001"),
            auth_context=priya_auth,
        )
    )
    assert by_ref.status == "success"
    assert "REF-5001" in by_ref.customer_response
    assert "1499" in by_ref.customer_response
    assert by_ref.context_updates.last_refund_id == "REF-5001"
    assert by_ref.context_updates.last_order_id == "ORD-1005"

    by_order = await agent.execute(
        AgentInput(
            session_id="sess-ref-2",
            turn_id=1,
            user_transcript="Check refund for ORD-1005",
            intent="refund",
            sub_action="check_status",
            extracted_entities=ExtractedEntities(order_id="ORD-1005"),
            auth_context=priya_auth,
        )
    )
    assert by_order.status == "success"
    assert by_order.structured_data["refund_id"] == "REF-5001"

    wrong_owner = await agent.execute(
        AgentInput(
            session_id="sess-ref-3",
            turn_id=1,
            user_transcript="Check REF-5001",
            intent="refund",
            sub_action="check_status",
            extracted_entities=ExtractedEntities(refund_id="REF-5001"),
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
    )
    assert wrong_owner.status == "not_found"


@pytest.mark.asyncio
async def test_refund_agent_escalates_delayed_and_failed_refunds(db_env) -> None:
    session_factory, customer_ids = db_env
    await _insert_temp_refund(
        session_factory,
        refund_id="REF-T901",
        order_id="ORD-1005",
        customer_id=customer_ids["CUST-102"],
        status="pending",
        initiated_days_ago=6,
        expected_offset_days=-2,
    )
    await _insert_temp_refund(
        session_factory,
        refund_id="REF-T902",
        order_id="ORD-1004",
        customer_id=customer_ids["CUST-102"],
        status="failed",
        initiated_days_ago=1,
        expected_offset_days=2,
    )
    agent = RefundAgent(RefundRepository(session_factory))
    priya_auth = _otp_auth(customer_ids["CUST-102"])

    try:
        r1 = await agent.execute(
            AgentInput(
                session_id="sess-esc-1",
                turn_id=1,
                user_transcript="Escalate REF-T901",
                intent="refund",
                sub_action="escalate",
                extracted_entities=ExtractedEntities(refund_id="REF-T901"),
                auth_context=priya_auth,
            )
        )
        assert r1.status == "success"
        assert "priority billing team" in r1.customer_response.lower()

        r2 = await agent.execute(
            AgentInput(
                session_id="sess-esc-2",
                turn_id=1,
                user_transcript="Escalate failed REF-T902",
                intent="refund",
                sub_action="escalate",
                extracted_entities=ExtractedEntities(refund_id="REF-T902"),
                auth_context=priya_auth,
            )
        )
        assert r2.status == "success"

        async with session_factory() as session:
            for rid in ("REF-T901", "REF-T902"):
                row = (
                    await session.execute(select(Refund).where(Refund.refund_id == rid))
                ).scalar_one()
                assert row.status == "escalated"
                assert row.is_escalated is True
                assert row.escalated_at is not None
    finally:
        await _delete_temp_refunds(session_factory, ["REF-T901", "REF-T902"])


@pytest.mark.asyncio
async def test_refund_agent_rejects_completed_within_sla_and_already_escalated(db_env) -> None:
    session_factory, customer_ids = db_env
    await _insert_temp_refund(
        session_factory,
        refund_id="REF-T903",
        order_id="ORD-1005",
        customer_id=customer_ids["CUST-102"],
        status="pending",
        initiated_days_ago=1,
        expected_offset_days=4,
    )
    agent = RefundAgent(RefundRepository(session_factory))
    priya_auth = _otp_auth(customer_ids["CUST-102"])

    try:
        completed = await agent.execute(
            AgentInput(
                session_id="sess-rej-1",
                turn_id=1,
                user_transcript="Escalate REF-5002",
                intent="refund",
                sub_action="escalate",
                extracted_entities=ExtractedEntities(refund_id="REF-5002"),
                auth_context=priya_auth,
            )
        )
        assert completed.status == "business_rule_violation"
        assert completed.error is not None and completed.error.code == "refund_already_completed"

        within_sla = await agent.execute(
            AgentInput(
                session_id="sess-rej-2",
                turn_id=1,
                user_transcript="Escalate REF-T903",
                intent="refund",
                sub_action="escalate",
                extracted_entities=ExtractedEntities(refund_id="REF-T903"),
                auth_context=priya_auth,
            )
        )
        assert within_sla.status == "business_rule_violation"
        assert within_sla.error is not None and within_sla.error.code == "refund_within_sla"

        await _insert_temp_refund(
            session_factory,
            refund_id="REF-T903",
            order_id="ORD-1005",
            customer_id=customer_ids["CUST-102"],
            status="pending",
            initiated_days_ago=5,
            expected_offset_days=-1,
        )
        first_esc = await agent.execute(
            AgentInput(
                session_id="sess-rej-3",
                turn_id=1,
                user_transcript="Escalate REF-T903",
                intent="refund",
                sub_action="escalate",
                extracted_entities=ExtractedEntities(refund_id="REF-T903"),
                auth_context=priya_auth,
            )
        )
        assert first_esc.status == "success"

        second_esc = await agent.execute(
            AgentInput(
                session_id="sess-rej-3",
                turn_id=2,
                user_transcript="Escalate REF-T903 again",
                intent="refund",
                sub_action="escalate",
                extracted_entities=ExtractedEntities(refund_id="REF-T903"),
                auth_context=priya_auth,
            )
        )
        assert second_esc.status == "business_rule_violation"
        assert second_esc.error is not None and second_esc.error.code == "refund_already_escalated"
    finally:
        await _delete_temp_refunds(session_factory, ["REF-T903"])


@pytest.mark.asyncio
async def test_refund_agent_requires_auth_and_missing_reference(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = RefundAgent(RefundRepository(session_factory))

    unauth = await agent.execute(
        AgentInput(
            session_id="sess-unauth",
            turn_id=1,
            user_transcript="Check REF-5001",
            intent="refund",
            sub_action="check_status",
            auth_context=AuthContext(is_authenticated=False),
        )
    )
    assert unauth.status == "requires_auth"

    missing_ref = await agent.execute(
        AgentInput(
            session_id="sess-miss-ref",
            turn_id=1,
            user_transcript="Escalate my refund",
            intent="refund",
            sub_action="escalate",
            auth_context=_otp_auth(customer_ids["CUST-102"]),
        )
    )
    assert missing_ref.status == "needs_input"


@pytest.mark.asyncio
async def test_orchestrator_multiturn_auth_refund_status_then_escalate_it(
    db_env, redis_store: RedisSessionStore
) -> None:
    session_factory, customer_ids = db_env
    await _insert_temp_refund(
        session_factory,
        refund_id="REF-T904",
        order_id="ORD-1005",
        customer_id=customer_ids["CUST-102"],
        status="pending",
        initiated_days_ago=6,
        expected_offset_days=-2,
    )

    sid = f"ref-mt-{uuid4().hex}"
    await redis_store.create_session(sid)

    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="refund",
                sub_action="check_status",
                confidence=0.95,
                entities=ExtractedEntities(refund_id="REF-T904"),
            ),
            IntentClassification(
                intent="auth",
                sub_action="verify_mobile",
                confidence=0.98,
                entities=ExtractedEntities(mobile_number="9123456789"),
            ),
            IntentClassification(
                intent="refund",
                sub_action="escalate",
                confidence=0.94,
                entities=ExtractedEntities(),
            ),
        ]
    )
    otp_delivery = MockOTPDeliveryService()
    secret = f"test-ref-secret-{uuid4().hex}-padding"
    settings = Settings(otp_secret_key=secret)
    graph = OrchestratorGraph(
        session_store=redis_store,
        classifier=classifier,
        settings=settings,
        agents={
            "auth": AuthAgent(
                CustomerRepository(session_factory),
                otp_delivery=otp_delivery,
                otp_secret_key=secret,
            ),
            "refund": RefundAgent(RefundRepository(session_factory)),
        },
        otp_delivery=otp_delivery,
    )

    try:
        t1 = await graph.run_turn(sid, "What is the status of REF-T904?")
        assert t1.status == "requires_auth"

        t2 = await graph.run_turn(sid, "My number is 9123456789")
        assert t2.status == "otp_required"
        code = otp_delivery.get_dev_otp(sid)
        assert code is not None

        t2_verify = await graph.verify_otp_for_session(sid, code)
        assert t2_verify.status == "success"
        assert t2_verify.intent == "refund"
        assert t2_verify.agent_name == "refund_agent"
        assert "REF-T904" in t2_verify.response_text

        t3 = await graph.run_turn(sid, "Please escalate it")
        assert t3.status == "success"
        assert "escalated" in t3.response_text.lower()
        assert t3.structured_data["status"] == "escalated"

        saved = await redis_store.get_session(sid)
        assert saved is not None
        assert saved.context.last_refund_id == "REF-T904"
    finally:
        await redis_store.delete_session(sid)
        await _delete_temp_refunds(session_factory, ["REF-T904"])


def test_refund_agent_stateless_no_redis_import() -> None:
    root = Path(__file__).resolve().parents[1] / "app"
    for rel in ("agents/refund_agent.py", "repositories/refund_repository.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("redis" not in alias.name.lower() for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "redis" not in node.module.lower()
