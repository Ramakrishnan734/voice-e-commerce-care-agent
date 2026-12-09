"""Integration tests for RedisSessionStore and `/api/v1/sessions` endpoints."""

import asyncio
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.services.redis_client import close_redis_client, create_redis_client
from app.services.session_store import RedisSessionStore


@pytest.mark.asyncio
async def test_redis_session_store_crud_and_sliding_ttl() -> None:
    settings = Settings()
    redis_client = create_redis_client(settings.redis_url)
    store = RedisSessionStore(redis_client, ttl_seconds=60)
    session_id = f"test-{uuid4().hex}"

    try:
        created = await store.create_session(session_id=session_id)
        assert created.session_id == session_id
        assert created.status == "active"
        assert await store.exists(session_id) is True

        initial_ttl = await store.get_ttl(session_id)
        assert 0 < initial_ttl <= 60

        loaded = await store.get_session(session_id)
        assert loaded is not None
        assert loaded.session_id == session_id

        await asyncio.sleep(1.1)
        loaded.record_order_id("ORD-1002")
        loaded.append_turn("Where is ORD-1002?", "It is shipped.")
        await store.save_session(loaded)

        refreshed = await store.get_session(session_id)
        assert refreshed is not None
        assert refreshed.context.last_order_id == "ORD-1002"
        assert refreshed.context.mentioned_order_ids == ["ORD-1002"]
        assert refreshed.turn_count == 1
        assert len(refreshed.conversation_history) == 2

        refreshed_ttl = await store.get_ttl(session_id)
        assert refreshed_ttl >= 59

        assert await store.delete_session(session_id) is True
        assert await store.delete_session(session_id) is False
        assert await store.get_session(session_id) is None
    finally:
        await store.delete_session(session_id)
        await close_redis_client(redis_client)


@pytest.mark.asyncio
async def test_session_lifecycle_endpoints(async_client: httpx.AsyncClient) -> None:
    create_resp = await async_client.post("/api/v1/sessions")
    assert create_resp.status_code == 201
    data = create_resp.json()
    session_id = data["session_id"]
    assert data["status"] == "active"
    assert data["ttl_seconds"] == 1800
    assert create_resp.headers.get("X-Request-ID")

    delete_resp = await async_client.delete(f"/api/v1/sessions/{session_id}")
    assert delete_resp.status_code == 200
    assert delete_resp.json() == {
        "session_id": session_id,
        "deleted": True,
        "message": "Session ended.",
    }

    missing_resp = await async_client.delete(f"/api/v1/sessions/{session_id}")
    assert missing_resp.status_code == 404
