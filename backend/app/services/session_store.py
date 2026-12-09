"""Single-writer Redis session store owned by the LangGraph orchestrator."""

from datetime import datetime, timezone
import logging
from typing import Optional
from uuid import uuid4

from redis.asyncio import Redis

from app.contracts.session_contracts import SessionState

logger = logging.getLogger(__name__)


class SessionNotFoundError(Exception):
    """Raised when a requested session_id does not exist or has expired in Redis."""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"Session not found: {session_id}")
        self.session_id = session_id


class SessionStoreError(Exception):
    """Raised when Redis session persistence fails."""


class RedisSessionStore:
    """Manages ephemeral per-call `SessionState` JSON records in Redis."""

    def __init__(
        self,
        redis_client: Redis,
        ttl_seconds: int = 1800,
        key_prefix: str = "session:",
    ) -> None:
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix

    def key_for(self, session_id: str) -> str:
        """Return the Redis key for a given session_id."""
        return f"{self._key_prefix}{session_id}"

    async def create_session(self, session_id: Optional[str] = None) -> SessionState:
        """Initialize a new active session in Redis with sliding TTL."""
        sid = session_id or str(uuid4())
        state = SessionState(session_id=sid)
        try:
            await self._redis.set(
                self.key_for(sid),
                state.model_dump_json(),
                ex=self._ttl_seconds,
            )
        except Exception as exc:
            raise SessionStoreError(f"Failed to create session {sid}: {exc}") from exc

        logger.info(
            "Session created",
            extra={
                "event": "session.created",
                "data": {"session_id": sid, "ttl_seconds": self._ttl_seconds},
            },
        )
        return state

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        """Fetch and deserialize `SessionState` from Redis, or return None if missing."""
        try:
            raw = await self._redis.get(self.key_for(session_id))
        except Exception as exc:
            raise SessionStoreError(f"Failed to read session {session_id}: {exc}") from exc

        if raw is None:
            return None
        return SessionState.model_validate_json(raw)

    async def save_session(self, state: SessionState) -> SessionState:
        """Persist updated `SessionState` and refresh its sliding TTL."""
        state.updated_at = datetime.now(timezone.utc)
        try:
            await self._redis.set(
                self.key_for(state.session_id),
                state.model_dump_json(),
                ex=self._ttl_seconds,
            )
        except Exception as exc:
            raise SessionStoreError(
                f"Failed to save session {state.session_id}: {exc}"
            ) from exc
        return state

    async def delete_session(self, session_id: str) -> bool:
        """Immediately delete a session from Redis when a call ends."""
        try:
            deleted = await self._redis.delete(self.key_for(session_id))
        except Exception as exc:
            raise SessionStoreError(f"Failed to delete session {session_id}: {exc}") from exc

        if deleted > 0:
            logger.info(
                "Session ended",
                extra={"event": "session.ended", "data": {"session_id": session_id}},
            )
            return True
        return False

    async def exists(self, session_id: str) -> bool:
        """Return True if the session key currently exists in Redis."""
        return bool(await self._redis.exists(self.key_for(session_id)))

    async def get_ttl(self, session_id: str) -> int:
        """Return remaining TTL in seconds (-2 if missing, -1 if no expiry)."""
        return int(await self._redis.ttl(self.key_for(session_id)))
