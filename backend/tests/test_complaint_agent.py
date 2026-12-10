"""PostgreSQL and Redis integration tests for ComplaintRepository and ComplaintAgent."""

import ast
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.agents import AuthAgent, ComplaintAgent
from app.contracts.agent_contracts import AgentInput, AuthContext, ExtractedEntities
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.db.models import Complaint, Customer
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories import (
    ComplaintRepository,
    CustomerRepository,
    format_ticket_for_voice,
    normalize_ticket_id,
)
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
    store = RedisSessionStore(client, ttl_seconds=120, key_prefix="test:cmp:")
    try:
        yield store
    finally:
        await close_redis_client(client)


async def _delete_tickets(session_factory, ticket_ids: list[str]) -> None:
    if not ticket_ids:
        return
    async with session_factory() as session:
        async with session.begin():
            await session.execute(delete(Complaint).where(Complaint.ticket_id.in_(ticket_ids)))


def test_format_ticket_for_voice_and_normalization() -> None:
    assert format_ticket_for_voice("CMP-1001") == "C M P, 1 0 0 1"
    assert normalize_ticket_id("1001") == "CMP-1001"
    assert normalize_ticket_id("cmp 1001") == "CMP-1001"
    assert normalize_ticket_id("CMP-1002") == "CMP-1002"


@pytest.mark.asyncio
async def test_complaint_agent_raises_ticket_with_sequence_increment(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = ComplaintAgent(ComplaintRepository(session_factory))
    auth = _otp_auth(customer_ids["CUST-101"])
    created_ids: list[str] = []

    try:
        r1 = await agent.execute(
            AgentInput(
                session_id="sess-cmp-1",
                turn_id=1,
                user_transcript="The item in ORD-1003 arrived damaged",
                intent="complaint",
                sub_action="raise_ticket",
                extracted_entities=ExtractedEntities(
                    order_id="ORD-1003",
                    issue_type="damaged_item",
                    description="Box torn and item scuffed",
                ),
                auth_context=auth,
            )
        )
        assert r1.status == "success"
        t1 = r1.structured_data["ticket_id"]
        created_ids.append(t1)
        assert t1.startswith("CMP-")
        assert r1.context_updates.last_ticket_id == t1
        assert format_ticket_for_voice(t1) in r1.customer_response

        r2 = await agent.execute(
            AgentInput(
                session_id="sess-cmp-1",
                turn_id=2,
                user_transcript="Also missing laces in ORD-1003",
                intent="complaint",
                sub_action="raise_ticket",
                extracted_entities=ExtractedEntities(
                    order_id="ORD-1003",
                    issue_type="missing_item",
                ),
                auth_context=auth,
            )
        )
        assert r2.status == "success"
        t2 = r2.structured_data["ticket_id"]
        created_ids.append(t2)
        assert int(t2.split("-")[1]) == int(t1.split("-")[1]) + 1
    finally:
        await _delete_tickets(session_factory, created_ids)


@pytest.mark.asyncio
async def test_complaint_agent_prevents_duplicate_open_complaint(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = ComplaintAgent(ComplaintRepository(session_factory))
    auth = _otp_auth(customer_ids["CUST-101"])
    created_ids: list[str] = []

    try:
        first = await agent.execute(
            AgentInput(
                session_id="sess-dup",
                turn_id=1,
                user_transcript="Wrong item delivered for ORD-1003",
                intent="complaint",
                sub_action="raise_ticket",
                extracted_entities=ExtractedEntities(
                    order_id="ORD-1003",
                    issue_type="wrong_item",
                ),
                auth_context=auth,
            )
        )
        assert first.status == "success"
        t1 = first.structured_data["ticket_id"]
        created_ids.append(t1)

        dup = await agent.execute(
            AgentInput(
                session_id="sess-dup",
                turn_id=2,
                user_transcript="Raise another wrong item complaint for ORD-1003",
                intent="complaint",
                sub_action="raise_ticket",
                extracted_entities=ExtractedEntities(
                    order_id="ORD-1003",
                    issue_type="wrong_item",
                ),
                auth_context=auth,
            )
        )
        assert dup.status == "business_rule_violation"
        assert dup.error is not None and dup.error.code == "duplicate_open_complaint"
        assert dup.context_updates.last_ticket_id == t1
        assert format_ticket_for_voice(t1) in dup.customer_response
    finally:
        await _delete_tickets(session_factory, created_ids)


@pytest.mark.asyncio
async def test_complaint_agent_rejects_unauthorized_or_other_customers_order(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = ComplaintAgent(ComplaintRepository(session_factory))

    unauth = await agent.execute(
        AgentInput(
            session_id="sess-unauth",
            turn_id=1,
            user_transcript="Raise complaint on ORD-1003",
            intent="complaint",
            sub_action="raise_ticket",
            extracted_entities=ExtractedEntities(order_id="ORD-1003", issue_type="damaged_item"),
            auth_context=AuthContext(is_authenticated=False),
        )
    )
    assert unauth.status == "requires_auth"

    other_order = await agent.execute(
        AgentInput(
            session_id="sess-other",
            turn_id=1,
            user_transcript="Raise complaint on ORD-1006",
            intent="complaint",
            sub_action="raise_ticket",
            extracted_entities=ExtractedEntities(order_id="ORD-1006", issue_type="damaged_item"),
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
    )
    assert other_order.status == "not_found"


@pytest.mark.asyncio
async def test_complaint_agent_checks_ticket_status_by_id_and_latest(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = ComplaintAgent(ComplaintRepository(session_factory))

    by_id = await agent.execute(
        AgentInput(
            session_id="sess-stat",
            turn_id=1,
            user_transcript="Check status of CMP-1001",
            intent="complaint",
            sub_action="ticket_status",
            extracted_entities=ExtractedEntities(ticket_id="CMP-1001"),
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
    )
    assert by_id.status == "success"
    assert "under review" in by_id.customer_response.lower()
    assert by_id.context_updates.last_ticket_id == "CMP-1001"

    wrong_owner = await agent.execute(
        AgentInput(
            session_id="sess-stat-2",
            turn_id=1,
            user_transcript="Check status of CMP-1001",
            intent="complaint",
            sub_action="ticket_status",
            extracted_entities=ExtractedEntities(ticket_id="CMP-1001"),
            auth_context=_otp_auth(customer_ids["CUST-102"]),
        )
    )
    assert wrong_owner.status == "not_found"


@pytest.mark.asyncio
async def test_orchestrator_auth_then_complaint_and_followup_status(
    db_env, redis_store: RedisSessionStore
) -> None:
    session_factory, _ = db_env
    sid = f"cmp-flow-{uuid4().hex}"
    await redis_store.create_session(sid)
    created_ids: list[str] = []

    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="complaint",
                sub_action="raise_ticket",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1003", issue_type="damaged_item"),
            ),
            IntentClassification(
                intent="auth",
                sub_action="verify_mobile",
                confidence=0.98,
                entities=ExtractedEntities(mobile_number="9876543210"),
            ),
            IntentClassification(
                intent="complaint",
                sub_action="ticket_status",
                confidence=0.93,
                entities=ExtractedEntities(),
            ),
        ]
    )
    otp_delivery = MockOTPDeliveryService()
    secret = f"test-cmp-secret-{uuid4().hex}-padding"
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
            "complaint": ComplaintAgent(ComplaintRepository(session_factory)),
        },
        otp_delivery=otp_delivery,
    )

    try:
        t1 = await graph.run_turn(sid, "My order ORD-1003 arrived damaged")
        assert t1.status == "requires_auth"

        t2 = await graph.run_turn(sid, "My mobile number is 9876543210")
        assert t2.status == "otp_required"
        code = otp_delivery.get_dev_otp(sid)
        assert code is not None

        t2_verify = await graph.verify_otp_for_session(sid, code)
        assert t2_verify.status == "success"
        assert t2_verify.intent == "complaint"
        assert t2_verify.agent_name == "complaint_agent"
        ticket_id = t2_verify.structured_data["ticket_id"]
        created_ids.append(ticket_id)
        assert format_ticket_for_voice(ticket_id) in t2_verify.response_text

        t3 = await graph.run_turn(sid, "What is the status of my complaint?")
        assert t3.status == "success"
        assert t3.structured_data["ticket_id"] == ticket_id
        assert "open" in t3.response_text.lower()
    finally:
        await redis_store.delete_session(sid)
        await _delete_tickets(session_factory, created_ids)


@pytest.mark.asyncio
async def test_complaint_agent_missing_order_id_requests_input(db_env) -> None:
    session_factory, customer_ids = db_env
    agent = ComplaintAgent(ComplaintRepository(session_factory))
    res = await agent.execute(
        AgentInput(
            session_id="sess-no-ord",
            turn_id=1,
            user_transcript="My package is damaged",
            intent="complaint",
            sub_action="raise_ticket",
            auth_context=_otp_auth(customer_ids["CUST-101"]),
        )
    )
    assert res.status == "needs_input"


def test_complaint_agent_stateless_no_redis_import() -> None:
    root = Path(__file__).resolve().parents[1] / "app"
    for rel in ("agents/complaint_agent.py", "repositories/complaint_repository.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("redis" not in alias.name.lower() for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "redis" not in node.module.lower()
