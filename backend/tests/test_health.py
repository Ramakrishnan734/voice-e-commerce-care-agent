"""Tests for health endpoint, PostgreSQL schema/seed, Redis, config/logging, and contracts."""

import json
import logging
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api.routes import health as health_route
from app.contracts.agent_contracts import (
    AgentInput,
    AgentOutput,
    AuthContext,
    BaseSubAgent,
    ExtractedEntities,
)
from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.core.logging import (
    JsonFormatter,
    clear_request_context,
    mask_mobile_number,
    set_request_id,
    set_session_id,
)
from app.db.seed import seed_database
from app.db.session import create_engine_and_session_factory
from app.services.redis_client import close_redis_client, create_redis_client


@pytest.mark.asyncio
async def test_health_ok(async_client: httpx.AsyncClient) -> None:
    response = await async_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "postgres": "ok", "redis": "ok"}
    assert response.headers.get("X-Request-ID")


@pytest.mark.asyncio
async def test_health_degraded_when_postgres_down(
    async_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _pg_down(_engine) -> bool:
        return False

    monkeypatch.setattr(health_route, "check_postgres_health", _pg_down)
    response = await async_client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "postgres": "error", "redis": "ok"}


@pytest.mark.asyncio
async def test_health_degraded_when_redis_down(
    async_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _redis_down(_client) -> bool:
        return False

    monkeypatch.setattr(health_route, "check_redis_health", _redis_down)
    response = await async_client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "postgres": "ok", "redis": "error"}


@pytest.mark.asyncio
async def test_database_schema_and_idempotent_seed() -> None:
    first = await seed_database()
    second = await seed_database()
    assert first == {"customers": 3, "orders": 6, "complaints": 1, "refunds": 2}
    assert second == first

    settings = Settings()
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    try:
        async with session_factory() as session:
            tables = (
                await session.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public' ORDER BY tablename"
                    )
                )
            ).scalars().all()
            assert {"customers", "orders", "complaints", "refunds"}.issubset(set(tables))

            seq_row = (
                await session.execute(
                    text("SELECT last_value, is_called FROM complaint_ticket_seq")
                )
            ).one()
            assert seq_row.last_value >= 1001
            assert seq_row.is_called is True

            with pytest.raises(IntegrityError):
                await session.execute(
                    text(
                        "INSERT INTO orders "
                        "(order_id, customer_id, item_name, item_category, amount, status, "
                        "payment_status, order_date) "
                        "VALUES ('ORD-BAD', 1, 'Test Item', 'Test', 100.00, 'invalid_status', "
                        "'paid', NOW())"
                    )
                )
                await session.flush()
            await session.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_redis_roundtrip_and_ttl() -> None:
    settings = Settings()
    client = create_redis_client(settings.redis_url)
    key = f"test:health:{uuid4().hex}"
    try:
        await client.set(key, "ok", ex=60)
        assert await client.get(key) == "ok"
        ttl = await client.ttl(key)
        assert 0 < ttl <= 60
        await client.delete(key)
        assert await client.get(key) is None
    finally:
        await close_redis_client(client)


def test_settings_and_logging_pii_masking() -> None:
    settings = Settings()
    assert settings.stt_provider == "groq"
    assert settings.groq_whisper_model == "whisper-large-v3-turbo"
    assert settings.require_auth_for_order_track_by_id is False
    assert settings.session_ttl_seconds == 1800

    assert mask_mobile_number("9876543210") == "******3210"
    assert mask_mobile_number("+91 98765-43210") == "******3210"
    assert mask_mobile_number("12") == "****"

    formatter = JsonFormatter()
    set_request_id("req-123")
    set_session_id("sess-456")
    try:
        record = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Lookup customer mobile 9876543210",
            args=(),
            exc_info=None,
        )
        record.event = "auth.lookup"
        record.data = {"mobile_number": "+91 98765-43210", "api_key": "secret-xyz"}
        parsed = json.loads(formatter.format(record))
        assert parsed["event"] == "auth.lookup"
        assert parsed["request_id"] == "req-123"
        assert parsed["session_id"] == "sess-456"
        assert "9876543210" not in parsed["message"]
        assert "******3210" in parsed["message"]
        assert parsed["data"]["mobile_number"] == "******3210"
        assert parsed["data"]["api_key"] == "[REDACTED]"
    finally:
        clear_request_context()


def test_agent_and_session_contracts() -> None:
    with pytest.raises(TypeError):
        BaseSubAgent()  # type: ignore[abstract]

    agent_input = AgentInput(
        session_id="sess-1",
        turn_id=1,
        user_transcript="Where is my order ORD-1002?",
        intent="order",
        sub_action="track",
        extracted_entities=ExtractedEntities(order_id="ORD-1002"),
        auth_context=AuthContext(is_authenticated=False),
    )
    assert agent_input.intent == "order"

    agent_output = AgentOutput(
        agent_name="order_agent",
        action_performed="track",
        status="success",
        customer_response="Order ORD-1002 is currently shipped.",
        structured_data={"order_id": "ORD-1002", "status": "shipped"},
    )
    assert agent_output.status == "success"

    session_state = SessionState(session_id="sess-1")
    for idx in range(7):
        session_state.append_turn(f"user {idx}", f"assistant {idx}", max_messages=10)

    assert session_state.turn_count == 7
    assert len(session_state.conversation_history) == 10
    assert session_state.conversation_history[0].content == "user 2"

    restored = SessionState.model_validate_json(session_state.model_dump_json())
    assert restored.session_id == "sess-1"
    assert restored.turn_count == 7
    assert restored.to_auth_context().is_authenticated is False
