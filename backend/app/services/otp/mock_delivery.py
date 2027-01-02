"""Development/test-only in-memory mock OTP delivery provider (blocked in production)."""

import logging
import time
from typing import Optional

from app.core.logging import mask_mobile_number
from app.services.otp.base import OTPDeliveryService

logger = logging.getLogger(__name__)


class MockOTPDeliveryService(OTPDeliveryService):
    """Captures OTPs strictly in-memory for local development & tests without logging secrets."""

    provider_name: str = "mock"

    def __init__(self, *, max_entries: int = 1024) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError("max_entries must be an integer >= 1.")
        self._max_entries = max_entries
        self._store: dict[str, tuple[str, float]] = {}

    async def send_otp(
        self,
        *,
        session_id: str,
        mobile_number: str,
        otp_code: str,
        ttl_seconds: int,
    ) -> None:
        """Store OTP in memory until `ttl_seconds` elapses; never log plaintext OTP or phone."""
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds < 1:
            raise ValueError("ttl_seconds must be an integer >= 1.")
        now = time.monotonic()
        expired = [sid for sid, (_code, exp) in self._store.items() if now >= exp]
        for sid in expired:
            self._store.pop(sid, None)
        if session_id in self._store:
            self._store.pop(session_id, None)
        elif len(self._store) >= self._max_entries:
            oldest_sid = next(iter(self._store))
            self._store.pop(oldest_sid, None)
        expires_at = now + max(1, ttl_seconds)
        self._store[session_id] = (otp_code, expires_at)
        logger.info(
            "Mock OTP dispatched for local development",
            extra={
                "event": "otp.sent",
                "data": {
                    "provider": self.provider_name,
                    "mobile_masked": mask_mobile_number(mobile_number),
                    "ttl_seconds": ttl_seconds,
                },
            },
        )

    def get_dev_otp(self, session_id: str) -> Optional[str]:
        """Return active mock OTP for `session_id`, pruning it if expired."""
        entry = self._store.get(session_id)
        if entry is None:
            return None
        code, expires_at = entry
        if time.monotonic() >= expires_at:
            self._store.pop(session_id, None)
            return None
        return code

    def clear_dev_otp(self, session_id: str) -> None:
        """Delete cached mock OTP immediately upon verification or session end."""
        self._store.pop(session_id, None)
