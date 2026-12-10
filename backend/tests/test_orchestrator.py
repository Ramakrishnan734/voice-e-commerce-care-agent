"""Unit and Redis-backed integration tests for the LangGraph orchestrator."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from app.contracts.agent_contracts import (
    AgentInput,
    AgentOutput,
    AuthUpdate,
    BaseSubAgent,
    ContextUpdates,
)
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.orchestrator import (
    GroqIntentClassifier,
    IntentClassification,
    IntentClassifier,
    OrchestratorGraph,
)
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore, SessionNotFoundError


class _StubClassifier(IntentClassifier):
    def __init__(self, responses: list[IntentClassification]) -> None:
        self._responses = list(responses)

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        assert isinstance(session_state, SessionState)
        if not self._responses:
            raise AssertionError(f"Unexpected classify call for transcript: {transcript}")
        return self._responses.pop(0)


class _FakeAuthAgent(BaseSubAgent):
    agent_name = "auth_agent"

    async def execute(self, request: AgentInput) -> AgentOutput:
        now = datetime.now(timezone.utc)
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed="verify_otp",
            status="success",
            customer_response="Thank you, Aarav. Your account is verified.",
            structured_data={"customer_id": 1, "customer_name": "Aarav Sharma"},
            context_updates=ContextUpdates(
                auth_update=AuthUpdate(
                    is_authenticated=True,
                    auth_stage="verified",
                    auth_method="otp_verified",
                    customer_id=1,
                    customer_name="Aarav Sharma",
                    mobile_number_masked="******3210",
                    authenticated_at=now,
                    auth_expires_at=now + timedelta(minutes=15),
                    failed_attempts=0,
                    clear_otp_challenge=True,
                )
            ),
        )


class _FakeDomainAgent(BaseSubAgent):
    def __init__(self, agent_name: str, response_prefix: str = "") -> None:
        self.agent_name = agent_name
        self._response_prefix = response_prefix
        self.calls: list[AgentInput] = []

    async def execute(self, request: AgentInput) -> AgentOutput:
        self.calls.append(request)
        order_id = request.extracted_entities.order_id or request.conversation_context.last_order_id
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed=request.sub_action,
            status="success",
            customer_response=(
                f"{self._response_prefix}{self.agent_name} handled {request.sub_action} "
                f"for {order_id or 'account'}."
            ),
            structured_data={"order_id": order_id, "sub_action": request.sub_action},
            context_updates=ContextUpdates(last_order_id=order_id),
        )


@pytest_asyncio.fixture
async def redis_session_store() -> AsyncIterator[RedisSessionStore]:
    settings = Settings()
    client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(client, ttl_seconds=120, key_prefix="test:session:")
    try:
        yield store
    finally:
        await close_redis_client(client)


@pytest.mark.asyncio
async def test_groq_classifier_success_and_json_repair_retry() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "{not valid json"}}]},
            )
        valid_payload = {
            "intent": "order",
            "sub_action": "track",
            "confidence": 0.94,
            "entities": {"order_id": "ORD-1002"},
            "is_ambiguous": False,
            "candidate_intents": [],
            "clarification_question": None,
            "reasoning": "Customer asked to track ORD-1002.",
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(valid_payload)}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        classifier = GroqIntentClassifier(api_key="test-key", http_client=client)
        result = await classifier.classify(
            "Where is my order ORD-1002?",
            SessionState(session_id="sess-1"),
        )

    assert calls == 2
    assert result.intent == "order"
    assert result.sub_action == "track"
    assert result.confidence == 0.94
    assert result.entities.order_id == "ORD-1002"


@pytest.mark.asyncio
async def test_groq_classifier_double_malformed_falls_back_to_clarify() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "still broken json"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        classifier = GroqIntentClassifier(api_key="test-key", http_client=client)
        result = await classifier.classify("uhhh", SessionState(session_id="sess-1"))

    assert result.intent == "clarify"
    assert result.confidence == 0.0
    assert result.is_ambiguous is True


@pytest.mark.asyncio
async def test_orchestrator_order_track_explicit_id_allowed_without_auth(
    redis_session_store: RedisSessionStore,
) -> None:
    sid = f"ord-track-{uuid4().hex}"
    await redis_session_store.create_session(sid)
    order_agent = _FakeDomainAgent("order_agent")
    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities={"order_id": "ORD-1002"},
            )
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_session_store,
        classifier=classifier,
        settings=Settings(require_auth_for_order_track_by_id=False),
        agents={"order": order_agent},
    )

    try:
        result = await graph.run_turn(sid, "Track my order ORD-1002")
        assert result.status == "success"
        assert result.intent == "order"
        assert result.agent_name == "order_agent"
        assert "ORD-1002" in result.response_text
        assert len(order_agent.calls) == 1

        saved = await redis_session_store.get_session(sid)
        assert saved is not None
        assert saved.context.last_order_id == "ORD-1002"
        assert saved.context.mentioned_order_ids == ["ORD-1002"]
        assert saved.turn_count == 1
        assert len(saved.conversation_history) == 2
    finally:
        await redis_session_store.delete_session(sid)


@pytest.mark.asyncio
async def test_orchestrator_auth_gate_blocks_protected_actions(
    redis_session_store: RedisSessionStore,
) -> None:
    protected_cases = [
        IntentClassification(
            intent="order",
            sub_action="cancel",
            confidence=0.95,
            entities={"order_id": "ORD-1001"},
        ),
        IntentClassification(intent="order", sub_action="list", confidence=0.92),
        IntentClassification(
            intent="complaint",
            sub_action="raise_ticket",
            confidence=0.91,
            entities={"order_id": "ORD-1003", "issue_type": "damaged_item"},
        ),
        IntentClassification(
            intent="refund",
            sub_action="check_status",
            confidence=0.90,
            entities={"refund_id": "REF-5001"},
        ),
    ]

    for idx, cls in enumerate(protected_cases):
        sid = f"auth-gate-{idx}-{uuid4().hex}"
        await redis_session_store.create_session(sid)
        graph = OrchestratorGraph(
            session_store=redis_session_store,
            classifier=_StubClassifier([cls]),
            settings=Settings(),
        )
        try:
            result = await graph.run_turn(sid, "protected request")
            assert result.status == "requires_auth"
            assert result.agent_name == "orchestrator"
            assert "mobile number" in result.response_text.lower()

            saved = await redis_session_store.get_session(sid)
            assert saved is not None
            assert saved.context.pending_intent == cls.intent
            assert saved.context.pending_sub_action == cls.sub_action
        finally:
            await redis_session_store.delete_session(sid)


@pytest.mark.asyncio
async def test_orchestrator_post_auth_automatic_resume(
    redis_session_store: RedisSessionStore,
) -> None:
    sid = f"resume-{uuid4().hex}"
    await redis_session_store.create_session(sid)
    order_agent = _FakeDomainAgent("order_agent")
    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="order",
                sub_action="cancel",
                confidence=0.96,
                entities={"order_id": "ORD-1001"},
            ),
            IntentClassification(
                intent="auth",
                sub_action="verify_mobile",
                confidence=0.98,
                entities={"mobile_number": "9876543210"},
            ),
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_session_store,
        classifier=classifier,
        settings=Settings(),
        agents={"auth": _FakeAuthAgent(), "order": order_agent},
    )

    try:
        turn1 = await graph.run_turn(sid, "Cancel my order ORD-1001")
        assert turn1.status == "requires_auth"
        assert len(order_agent.calls) == 0

        turn2 = await graph.run_turn(sid, "My number is 9876543210")
        assert turn2.status == "success"
        assert turn2.intent == "order"
        assert turn2.agent_name == "order_agent"
        assert "verified" in turn2.response_text.lower()
        assert "ORD-1001" in turn2.response_text
        assert len(order_agent.calls) == 1
        assert order_agent.calls[0].sub_action == "cancel"
        assert order_agent.calls[0].extracted_entities.order_id == "ORD-1001"
        assert order_agent.calls[0].auth_context.is_authenticated is True

        saved = await redis_session_store.get_session(sid)
        assert saved is not None
        assert saved.auth.is_authenticated is True
        assert saved.auth.customer_id == 1
        assert saved.context.pending_intent is None
        assert saved.context.last_order_id == "ORD-1001"
    finally:
        await redis_session_store.delete_session(sid)


@pytest.mark.asyncio
async def test_orchestrator_clarification_cap_and_out_of_scope(
    redis_session_store: RedisSessionStore,
) -> None:
    sid = f"clarify-{uuid4().hex}"
    await redis_session_store.create_session(sid)
    classifier = _StubClassifier(
        [
            IntentClassification(
                intent="clarify",
                confidence=0.45,
                is_ambiguous=True,
                clarification_question="Are you asking about an order, complaint, or refund?",
            ),
            IntentClassification(
                intent="clarify",
                confidence=0.40,
                is_ambiguous=True,
            ),
            IntentClassification(
                intent="out_of_scope",
                confidence=0.93,
            ),
        ]
    )
    graph = OrchestratorGraph(
        session_store=redis_session_store,
        classifier=classifier,
        settings=Settings(),
    )

    try:
        t1 = await graph.run_turn(sid, "I need help")
        assert t1.status == "needs_clarification"
        saved1 = await redis_session_store.get_session(sid)
        assert saved1 is not None and saved1.context.clarification_count == 1

        t2 = await graph.run_turn(sid, "still unclear")
        assert t2.status == "clarification_limit"
        assert "human agent" in t2.response_text.lower()
        saved2 = await redis_session_store.get_session(sid)
        assert saved2 is not None and saved2.context.clarification_count == 0

        t3 = await graph.run_turn(sid, "What is the weather in Chennai?")
        assert t3.status == "out_of_scope"
        assert "orders" in t3.response_text.lower()
    finally:
        await redis_session_store.delete_session(sid)


@pytest.mark.asyncio
async def test_orchestrator_goodbye_deletes_redis_session(
    redis_session_store: RedisSessionStore,
) -> None:
    sid = f"bye-{uuid4().hex}"
    await redis_session_store.create_session(sid)
    graph = OrchestratorGraph(
        session_store=redis_session_store,
        classifier=_StubClassifier([IntentClassification(intent="goodbye", confidence=0.97)]),
        settings=Settings(),
    )

    result = await graph.run_turn(sid, "That's all, thank you, bye!")
    assert result.session_ended is True
    assert result.status == "ended"
    assert await redis_session_store.get_session(sid) is None


@pytest.mark.asyncio
async def test_orchestrator_single_writer_and_rolling_history_cap(
    redis_session_store: RedisSessionStore,
) -> None:
    sid = f"cap-{uuid4().hex}"
    await redis_session_store.create_session(sid)
    responses = [
        IntentClassification(
            intent="order",
            sub_action="track",
            confidence=0.95,
            entities={"order_id": "ORD-1002"},
        )
        for _ in range(7)
    ]
    order_agent = _FakeDomainAgent("order_agent")
    graph = OrchestratorGraph(
        session_store=redis_session_store,
        classifier=_StubClassifier(responses),
        settings=Settings(max_history_messages=10),
        agents={"order": order_agent},
    )

    try:
        for idx in range(7):
            await graph.run_turn(sid, f"Check ORD-1002 turn {idx}")

        saved = await redis_session_store.get_session(sid)
        assert saved is not None
        assert saved.turn_count == 7
        assert len(saved.conversation_history) == 10
        assert saved.conversation_history[0].content == "Check ORD-1002 turn 2"
    finally:
        await redis_session_store.delete_session(sid)


@pytest.mark.asyncio
async def test_orchestrator_missing_session_raises_not_found(
    redis_session_store: RedisSessionStore,
) -> None:
    graph = OrchestratorGraph(
        session_store=redis_session_store,
        classifier=_StubClassifier([]),
        settings=Settings(),
    )
    with pytest.raises(SessionNotFoundError):
        await graph.run_turn("nonexistent-session", "Hello")
