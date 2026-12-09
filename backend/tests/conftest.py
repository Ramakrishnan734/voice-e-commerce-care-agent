"""Pytest fixtures for FastAPI integration tests."""

from collections.abc import AsyncIterator

import httpx
import pytest_asyncio

from app.main import create_app


@pytest_asyncio.fixture
async def async_client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an AsyncClient with FastAPI lifespan initialized on the active loop."""
    test_app = create_app()
    async with test_app.router.lifespan_context(test_app):
        transport = httpx.ASGITransport(app=test_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
