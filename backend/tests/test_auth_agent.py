"""PostgreSQL and Redis integration tests for CustomerRepository and 2-step OTP AuthAgent."""

import ast
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from app.agents import AuthAgent, OrderAgent
from app.agents.auth_agent import ANTI_ENUMERATION_OTP_PROMPT
from app.contracts.agent_contracts import AgentInput, AuthContext, ExtractedEntities
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories import CustomerRepository, OrderRepository, normalize_mobile_number
from app.services.otp import MockOTPDeliveryService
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
async def test_auth_agent_issues_otp_and_verifies_typed_code_from_entity_and_transcript(
    db_session_factory,
) -> None:
    otp_delivery = MockOTPDeliveryService()
    secret = f"test-auth-secret-{uuid4().hex}-pad"
    agent = AuthAgent(
        CustomerRepository(db_session_factory),
        otp_delivery=otp_delivery,
        otp_secret_key=secret,
    )

    via_entity = await agent.execute(
        AgentInput(
            session_id="sess-auth-1",
            turn_id=1,
            user_transcript="My number is 9876543210",
            intent="auth",
            sub_action="request_otp",
            extracted_entities=ExtractedEntities(mobile_number="9876543210"),
        )
    )
    assert via_entity.status == "otp_required"
    assert via_entity.customer_response == ANTI_ENUMERATION_OTP_PROMPT
    upd = via_entity.context_updates.auth_update
    assert upd is not None
    assert upd.is_authenticated is False
    assert upd.auth_stage == "otp_pending"
    assert upd.otp_challenge is not None
    assert upd.otp_challenge.is_decoy is False
    assert upd.otp_challenge.pending_mobile_masked == "******3210"

    code1 = otp_delivery.get_dev_otp("sess-auth-1")
    assert code1 is not None and len(code1) == 6 and code1.isdigit()

    verified1 = await agent.verify_typed_otp(
        session_id="sess-auth-1",
        otp_code=code1,
        auth_context=AuthContext(
            is_authenticated=False,
            auth_stage="otp_pending",
            otp_challenge=upd.otp_challenge,
        ),
    )
    assert verified1.status == "success"
    assert "Aarav" in verified1.customer_response
    v_upd = verified1.context_updates.auth_update
    assert v_upd is not None
    assert v_upd.is_authenticated is True
    assert v_upd.auth_stage == "verified"
    assert v_upd.auth_method == "otp_verified"
    assert v_upd.customer_name == "Aarav Sharma"
    assert v_upd.mobile_number_masked == "******3210"
    assert v_upd.clear_otp_challenge is True
    assert otp_delivery.get_dev_otp("sess-auth-1") is None

    via_transcript = await agent.execute(
        AgentInput(
            session_id="sess-auth-2",
            turn_id=1,
            user_transcript="It is +91 91234-56789",
            intent="auth",
            sub_action="request_otp",
        )
    )
    assert via_transcript.status == "otp_required"
    assert via_transcript.customer_response == ANTI_ENUMERATION_OTP_PROMPT
    upd2 = via_transcript.context_updates.auth_update
    assert upd2 is not None and upd2.otp_challenge is not None
    code2 = otp_delivery.get_dev_otp("sess-auth-2")
    assert code2 is not None

    verified2 = await agent.verify_typed_otp(
        session_id="sess-auth-2",
        otp_code=code2,
        auth_context=AuthContext(
            is_authenticated=False,
            auth_stage="otp_pending",
            otp_challenge=upd2.otp_challenge,
        ),
    )
    assert verified2.status == "success"
    assert "Priya" in verified2.customer_response
    assert verified2.context_updates.auth_update is not None
    assert verified2.context_updates.auth_update.mobile_number_masked == "******6789"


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
            sub_action="request_otp",
        )
    )
    assert output.status == "needs_input"
    assert output.context_updates.auth_update is None


@pytest.mark.asyncio
async def test_auth_agent_unknown_mobile_returns_uniform_anti_enumeration_decoy_and_locks_at_3(
    db_session_factory,
) -> None:
    otp_delivery = MockOTPDeliveryService()
    agent = AuthAgent(
        CustomerRepository(db_session_factory),
        otp_delivery=otp_delivery,
        max_failed_attempts=3,
    )

    challenge_res = await agent.execute(
        AgentInput(
            session_id="sess-decoy",
            turn_id=1,
            user_transcript="9000000000",
            intent="auth",
            sub_action="request_otp",
            extracted_entities=ExtractedEntities(mobile_number="9000000000"),
            auth_context=AuthContext(is_authenticated=False),
        )
    )
    assert challenge_res.status == "otp_required"
    assert challenge_res.customer_response == ANTI_ENUMERATION_OTP_PROMPT
    assert "9000000000" not in challenge_res.customer_response
    assert otp_delivery.get_dev_otp("sess-decoy") is None
    assert challenge_res.context_updates.auth_update is not None
    challenge = challenge_res.context_updates.auth_update.otp_challenge
    assert challenge is not None and challenge.is_decoy is True

    current_challenge = challenge
    for attempt_idx, expected_status, expected_code in (
        (0, "otp_required", "invalid_otp"),
        (1, "otp_required", "invalid_otp"),
        (2, "business_rule_violation", "auth_locked"),
    ):
        res = await agent.verify_typed_otp(
            session_id="sess-decoy",
            otp_code="123456",
            auth_context=AuthContext(
                is_authenticated=False,
                auth_stage="otp_pending",
                failed_attempts=attempt_idx,
                otp_challenge=current_challenge,
            ),
        )
        assert res.status == expected_status
        assert res.error is not None and res.error.code == expected_code
        upd = res.context_updates.auth_update
        assert upd is not None
        assert upd.is_authenticated is False
        if upd.otp_challenge is not None:
            current_challenge = upd.otp_challenge


@pytest.mark.asyncio
async def test_auth_agent_already_authenticated_returns_success(db_session_factory) -> None:
    agent = AuthAgent(CustomerRepository(db_session_factory))
    now = datetime.now(timezone.utc)
    res = await agent.execute(
        AgentInput(
            session_id="sess-already",
            turn_id=2,
            user_transcript="Verify me again",
            intent="auth",
            sub_action="request_otp",
            auth_context=AuthContext(
                is_authenticated=True,
                auth_stage="verified",
                auth_method="otp_verified",
                customer_id=1,
                customer_name="Aarav Sharma",
                authenticated_at=now,
                auth_expires_at=now + timedelta(minutes=15),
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
    otp_delivery = MockOTPDeliveryService()
    secret = f"test-resume-secret-{uuid4().hex}-pad"
    classifier = _StubClassifier(
        [
            IntentClassification(intent="order", sub_action="list", confidence=0.94),
            IntentClassification(
                intent="auth",
                sub_action="request_otp",
                confidence=0.97,
                entities=ExtractedEntities(mobile_number="9876543210"),
            ),
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_store,
        classifier=classifier,
        settings=Settings(otp_secret_key=secret),
        agents={
            "auth": AuthAgent(
                CustomerRepository(db_session_factory),
                otp_delivery=otp_delivery,
                otp_secret_key=secret,
            ),
            "order": OrderAgent(OrderRepository(db_session_factory)),
        },
        otp_delivery=otp_delivery,
    )

    try:
        t1 = await graph.run_turn(sid, "List my orders")
        assert t1.status == "requires_auth"

        t2 = await graph.run_turn(sid, "My mobile number is 9876543210")
        assert t2.status == "otp_required"
        assert t2.response_text == ANTI_ENUMERATION_OTP_PROMPT
        code = otp_delivery.get_dev_otp(sid)
        assert code is not None

        t3 = await graph.verify_otp_for_session(sid, code)
        assert t3.status == "success"
        assert t3.intent == "order"
        assert t3.agent_name == "order_agent"
        assert "verified" in t3.response_text.lower()
        assert "ORD-1001" in t3.response_text

        saved = await redis_store.get_session(sid)
        assert saved is not None
        assert saved.auth.is_valid_otp_session() is True
        assert saved.auth.auth_method == "otp_verified"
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
    otp_delivery = MockOTPDeliveryService()
    secret = f"test-lock-secret-{uuid4().hex}-pad"
    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="auth",
                sub_action="request_otp",
                confidence=0.95,
                entities=ExtractedEntities(mobile_number="9876543210"),
            ),
            IntentClassification(intent="order", sub_action="list", confidence=0.95),
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_store,
        classifier=classifier,
        settings=Settings(otp_secret_key=secret, otp_max_verify_attempts=3),
        agents={
            "auth": AuthAgent(
                CustomerRepository(db_session_factory),
                otp_delivery=otp_delivery,
                otp_secret_key=secret,
                max_failed_attempts=3,
            ),
            "order": OrderAgent(OrderRepository(db_session_factory)),
        },
        otp_delivery=otp_delivery,
    )

    try:
        t1 = await graph.run_turn(sid, "9876543210")
        assert t1.status == "otp_required"
        real_code = otp_delivery.get_dev_otp(sid)
        wrong_code = "000000" if real_code != "000000" else "999999"

        v1 = await graph.verify_otp_for_session(sid, wrong_code)
        assert v1.status == "otp_required"
        v2 = await graph.verify_otp_for_session(sid, wrong_code)
        assert v2.status == "otp_required"
        v3 = await graph.verify_otp_for_session(sid, wrong_code)
        assert v3.status == "business_rule_violation"
        assert v3.error is not None and v3.error.code == "auth_locked"

        t_after = await graph.run_turn(sid, "List my orders")
        assert t_after.status == "business_rule_violation"
        assert t_after.error is not None and t_after.error.code == "auth_locked"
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
