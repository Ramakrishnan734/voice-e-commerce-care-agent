"""Single-writer Redis session store owned by the LangGraph orchestrator."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import time
from typing import Optional
from uuid import uuid4

from redis.asyncio import Redis

from app.contracts.session_contracts import SessionState

logger = logging.getLogger(__name__)

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class SessionNotFoundError(Exception):
    """Raised when a requested session_id does not exist or has expired in Redis."""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"Session not found: {session_id}")
        self.session_id = session_id


class SessionStoreError(Exception):
    """Raised when Redis session persistence fails."""


class SessionLockTimeoutError(Exception):
    """Raised when a per-session concurrency lock cannot be acquired in time."""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"Session busy (lock timeout): {session_id}")
        self.session_id = session_id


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

    def lock_key_for(self, session_id: str) -> str:
        """Return the Redis mutex key serializing concurrent requests on one session."""
        return f"lock:{self._key_prefix}{session_id}"

    async def acquire_session_lock(
        self,
        session_id: str,
        *,
        ttl_seconds: int = 15,
        wait_timeout: float = 3.0,
        poll_interval: float = 0.05,
    ) -> str:
        """Acquire a per-session Redis mutex (`SET NX EX`) and return its ownership token."""
        token = uuid4().hex
        key = self.lock_key_for(session_id)
        deadline = time.monotonic() + wait_timeout

        while True:
            try:
                acquired = await self._redis.set(key, token, nx=True, ex=ttl_seconds)
            except Exception as exc:
                raise SessionStoreError(f"Failed to acquire lock for {session_id}: {exc}") from exc

            if acquired:
                return token
            if time.monotonic() >= deadline:
                raise SessionLockTimeoutError(session_id)
            await asyncio.sleep(poll_interval)

    async def release_session_lock(self, session_id: str, token: str) -> None:
        """Release a per-session Redis mutex only if `token` still owns it."""
        key = self.lock_key_for(session_id)
        try:
            await self._redis.eval(_RELEASE_LOCK_LUA, 1, key, token)
        except Exception as exc:
            logger.warning(
                "Failed to release session lock cleanly",
                extra={"event": "session.lock_release_error", "data": {"error": str(exc)}},
            )

    @asynccontextmanager
    async def session_lock(
        self,
        session_id: str,
        *,
        ttl_seconds: int = 15,
        wait_timeout: float = 3.0,
    ) -> AsyncIterator[None]:
        """Serialize access to a single session to prevent concurrent OTP/state race conditions."""
        token = await self.acquire_session_lock(
            session_id,
            ttl_seconds=ttl_seconds,
            wait_timeout=wait_timeout,
        )
        try:
            yield
        finally:
            await self.release_session_lock(session_id, token)

    @staticmethod
    def _otp_send_rl_key(mobile_hmac: str) -> str:
        return f"otp:rl:send:{mobile_hmac}"

    @staticmethod
    def _otp_fail_rl_key(mobile_hmac: str) -> str:
        return f"otp:rl:fail:{mobile_hmac}"

    async def check_and_increment_otp_send(
        self,
        mobile_hmac: str,
        *,
        max_sends: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
        """Atomically enforce cross-session OTP send throttling per HMAC-hashed mobile."""
        key = self._otp_send_rl_key(mobile_hmac)
        try:
            count = int(await self._redis.incr(key))
            if count == 1:
                await self._redis.expire(key, window_seconds)
            return count <= max_sends, count
        except Exception as exc:
            raise SessionStoreError(f"Failed OTP send rate-limit check: {exc}") from exc

    async def is_otp_failure_locked(self, mobile_hmac: str, *, max_failures: int) -> bool:
        """Return True if cross-session failed OTP verifications reached `max_failures`."""
        key = self._otp_fail_rl_key(mobile_hmac)
        try:
            raw = await self._redis.get(key)
            return raw is not None and int(raw) >= max_failures
        except Exception as exc:
            raise SessionStoreError(f"Failed OTP lockout check: {exc}") from exc

    async def record_otp_failure(
        self,
        mobile_hmac: str,
        *,
        max_failures: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
        """Increment cross-session failed OTP counter and return `(is_now_locked, count)`."""
        key = self._otp_fail_rl_key(mobile_hmac)
        try:
            count = int(await self._redis.incr(key))
            if count == 1:
                await self._redis.expire(key, window_seconds)
            return count >= max_failures, count
        except Exception as exc:
            raise SessionStoreError(f"Failed to record OTP failure: {exc}") from exc

    async def clear_otp_failures(self, mobile_hmac: str) -> None:
        """Clear cross-session failed OTP counter after a successful OTP verification."""
        key = self._otp_fail_rl_key(mobile_hmac)
        try:
            await self._redis.delete(key)
        except Exception as exc:
            raise SessionStoreError(f"Failed to clear OTP failure counter: {exc}") from exc
