"""PostgreSQL and Redis integration tests for CustomerRepository and AuthAgent."""

import ast
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from app.agents import AuthAgent, OrderAgent
from app.contracts.agent_contracts import AgentInput, AuthContext, ExtractedEntities
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories import CustomerRepository, OrderRepository, normalize_mobile_number
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore


class _StubClassifier(IntentClassifier):
    def __init__(self, responses: list[IntentClassification]) -> None:
        self._responses = list(responses)

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        assert isinstance(session_state, SessionState)
        return self._responses.pop(0)


@pytest_asyncio.fixture
async def db_session_factory():
    await seed_database()
    settings = Settings()
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def redis_store() -> AsyncIterator[RedisSessionStore]:
    settings = Settings()
    client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(client, ttl_seconds=120, key_prefix="test:auth:")
    try:
        yield store
    finally:
        await close_redis_client(client)


def test_normalize_mobile_number_variants() -> None:
    assert normalize_mobile_number("9876543210") == "9876543210"
    assert normalize_mobile_number("+91 98765-43210") == "9876543210"
    assert normalize_mobile_number("09876543210") == "9876543210"
    assert normalize_mobile_number("0091 9876543210") is None  # 14 digits invalid
    assert normalize_mobile_number("091 9876543210") == "9876543210"
    assert (
        normalize_mobile_number("nine eight seven six five four three two one zero")
        == "9876543210"
    )
    assert normalize_mobile_number("12345") is None
    assert normalize_mobile_number("") is None
    assert normalize_mobile_number(None) is None


@pytest.mark.asyncio
async def test_auth_agent_verifies_registered_customer_from_entity_and_transcript(
    db_session_factory,
) -> None:
    agent = AuthAgent(CustomerRepository(db_session_factory))

    via_entity = await agent.execute(
        AgentInput(
            session_id="sess-auth-1",
            turn_id=1,
            user_transcript="My number is 9876543210",
            intent="auth",
            sub_action="verify_mobile",
            extracted_entities=ExtractedEntities(mobile_number="9876543210"),
        )
    )
    assert via_entity.status == "success"
    assert "Aarav" in via_entity.customer_response
    upd = via_entity.context_updates.auth_update
    assert upd is not None
    assert upd.is_authenticated is True
    assert upd.customer_name == "Aarav Sharma"
    assert upd.mobile_number == "9876543210"
    assert upd.mobile_number_masked == "******3210"
    assert upd.failed_attempts == 0

    via_transcript = await agent.execute(
        AgentInput(
            session_id="sess-auth-2",
            turn_id=1,
            user_transcript="It is +91 91234-56789",
            intent="auth",
            sub_action="verify_mobile",
        )
    )
    assert via_transcript.status == "success"
    assert "Priya" in via_transcript.customer_response
    assert via_transcript.context_updates.auth_update is not None
    assert via_transcript.context_updates.auth_update.mobile_number_masked == "******6789"


@pytest.mark.asyncio
async def test_auth_agent_missing_digits_requests_input_without_burning_attempt(
    db_session_factory,
) -> None:
    agent = AuthAgent(CustomerRepository(db_session_factory))
    output = await agent.execute(
        AgentInput(
            session_id="sess-auth-miss",
            turn_id=1,
            user_transcript="I forgot my phone",
            intent="auth",
            sub_action="verify_mobile",
        )
    )
    assert output.status == "needs_input"
    assert output.context_updates.auth_update is None


@pytest.mark.asyncio
async def test_auth_agent_unknown_mobile_increments_failures_and_locks_at_3(
    db_session_factory,
) -> None:
    agent = AuthAgent(CustomerRepository(db_session_factory), max_failed_attempts=3)

    for attempt_idx, expected_status, expected_code in (
        (0, "not_found", "customer_not_found"),
        (1, "not_found", "customer_not_found"),
        (2, "business_rule_violation", "auth_locked"),
    ):
        res = await agent.execute(
            AgentInput(
                session_id="sess-lock",
                turn_id=attempt_idx + 1,
                user_transcript="9000000000",
                intent="auth",
                sub_action="verify_mobile",
                extracted_entities=ExtractedEntities(mobile_number="9000000000"),
                auth_context=AuthContext(is_authenticated=False, failed_attempts=attempt_idx),
            )
        )
        assert res.status == expected_status
        assert res.error is not None and res.error.code == expected_code
        assert res.context_updates.auth_update is not None
        assert res.context_updates.auth_update.is_authenticated is False
        assert res.context_updates.auth_update.failed_attempts == attempt_idx + 1
        assert "9000000000" not in res.customer_response

    fourth = await agent.execute(
        AgentInput(
            session_id="sess-lock",
            turn_id=4,
            user_transcript="9876543210",
            intent="auth",
            sub_action="verify_mobile",
            extracted_entities=ExtractedEntities(mobile_number="9876543210"),
            auth_context=AuthContext(is_authenticated=False, failed_attempts=3),
        )
    )
    assert fourth.status == "business_rule_violation"
    assert fourth.error is not None and fourth.error.code == "auth_locked"


@pytest.mark.asyncio
async def test_auth_agent_already_authenticated_returns_success(db_session_factory) -> None:
    agent = AuthAgent(CustomerRepository(db_session_factory))
    res = await agent.execute(
        AgentInput(
            session_id="sess-already",
            turn_id=2,
            user_transcript="Verify me again",
            intent="auth",
            sub_action="verify_mobile",
            auth_context=AuthContext(
                is_authenticated=True,
                customer_id=1,
                customer_name="Aarav Sharma",
            ),
        )
    )
    assert res.status == "success"
    assert "already verified" in res.customer_response.lower()


@pytest.mark.asyncio
async def test_orchestrator_real_auth_resumes_protected_order_list(
    db_session_factory, redis_store: RedisSessionStore
) -> None:
    sid = f"auth-resume-{uuid4().hex}"
    await redis_store.create_session(sid)
    classifier = _StubClassifier(
        [
            IntentClassification(intent="order", sub_action="list", confidence=0.94),
            IntentClassification(
                intent="auth",
                sub_action="verify_mobile",
                confidence=0.97,
                entities=ExtractedEntities(mobile_number="9876543210"),
            ),
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_store,
        classifier=classifier,
        settings=Settings(),
        agents={
            "auth": AuthAgent(CustomerRepository(db_session_factory)),
            "order": OrderAgent(OrderRepository(db_session_factory)),
        },
    )

    try:
        t1 = await graph.run_turn(sid, "List my orders")
        assert t1.status == "requires_auth"

        t2 = await graph.run_turn(sid, "My mobile number is 9876543210")
        assert t2.status == "success"
        assert t2.intent == "order"
        assert t2.agent_name == "order_agent"
        assert "verified" in t2.response_text.lower()
        assert "ORD-1001" in t2.response_text

        saved = await redis_store.get_session(sid)
        assert saved is not None
        assert saved.auth.is_authenticated is True
        assert saved.auth.customer_name == "Aarav Sharma"
        assert saved.auth.mobile_number_masked == "******3210"
        assert saved.context.pending_intent is None
    finally:
        await redis_store.delete_session(sid)


@pytest.mark.asyncio
async def test_orchestrator_auth_lockout_blocks_subsequent_protected_request(
    db_session_factory, redis_store: RedisSessionStore
) -> None:
    sid = f"auth-lock-{uuid4().hex}"
    await redis_store.create_session(sid)
    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="auth",
                sub_action="verify_mobile",
                confidence=0.95,
                entities=ExtractedEntities(mobile_number="9000000001"),
            ),
            IntentClassification(
                intent="auth",
                sub_action="verify_mobile",
                confidence=0.95,
                entities=ExtractedEntities(mobile_number="9000000002"),
            ),
            IntentClassification(
                intent="auth",
                sub_action="verify_mobile",
                confidence=0.95,
                entities=ExtractedEntities(mobile_number="9000000003"),
            ),
            IntentClassification(intent="order", sub_action="list", confidence=0.95),
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_store,
        classifier=classifier,
        settings=Settings(auth_max_failed_attempts=3),
        agents={
            "auth": AuthAgent(CustomerRepository(db_session_factory), max_failed_attempts=3),
            "order": OrderAgent(OrderRepository(db_session_factory)),
        },
    )

    try:
        await graph.run_turn(sid, "9000000001")
        await graph.run_turn(sid, "9000000002")
        t3 = await graph.run_turn(sid, "9000000003")
        assert t3.error is not None and t3.error.code == "auth_locked"

        t4 = await graph.run_turn(sid, "List my orders")
        assert t4.status == "business_rule_violation"
        assert t4.error is not None and t4.error.code == "auth_locked"
    finally:
        await redis_store.delete_session(sid)


def test_auth_agent_stateless_no_redis_import() -> None:
    root = Path(__file__).resolve().parents[1] / "app"
    for rel in ("agents/auth_agent.py", "repositories/customer_repository.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("redis" not in alias.name.lower() for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "redis" not in node.module.lower()
