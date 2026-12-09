"""Async Redis client factory and health check utilities."""

import asyncio
import logging

from redis.asyncio import Redis, from_url

logger = logging.getLogger(__name__)


def create_redis_client(redis_url: str) -> Redis:
    """Create an async Redis client bound to the active event loop."""
    return from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
    )


async def check_redis_health(client: Redis, timeout_seconds: float = 2.0) -> bool:
    """Ping Redis and return True when responsive."""
    try:
        async with asyncio.timeout(timeout_seconds):
            return bool(await client.ping())
    except Exception as exc:
        logger.warning(
            "Redis health check failed",
            extra={"event": "health.redis_error", "data": {"error": str(exc)}},
        )
        return False


async def close_redis_client(client: Redis) -> None:
    """Close the async Redis client cleanly."""
    await client.aclose()
