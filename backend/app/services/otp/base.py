"""Abstract interface and domain error for OTP SMS/mock delivery providers."""

from abc import ABC, abstractmethod
from typing import Optional


class OTPDeliveryError(Exception):
    """Raised when an OTP delivery provider fails to dispatch a verification code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class OTPDeliveryService(ABC):
    """Swappable OTP delivery contract (mock in dev/test, SMS provider in production)."""

    provider_name: str = "base"

    @abstractmethod
    async def send_otp(
        self,
        *,
        session_id: str,
        mobile_number: str,
        otp_code: str,
        ttl_seconds: int,
    ) -> None:
        """Dispatch `otp_code` to the customer's verified `mobile_number`."""

    def get_dev_otp(self, session_id: str) -> Optional[str]:
        """Return latest dev-only mock OTP for `session_id` (always None in prod providers)."""
        return None

    def clear_dev_otp(self, session_id: str) -> None:
        """Remove any dev-only cached OTP for `session_id` (no-op in prod providers)."""
        return None
