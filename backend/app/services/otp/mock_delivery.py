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

    def __init__(self) -> None:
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
        expires_at = time.monotonic() + max(1, ttl_seconds)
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
