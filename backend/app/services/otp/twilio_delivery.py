"""Production SMS OTP delivery via Twilio REST API using `httpx` (zero extra deps)."""

import logging
from typing import Optional

import httpx

from app.core.logging import mask_mobile_number
from app.services.otp.base import OTPDeliveryError, OTPDeliveryService

logger = logging.getLogger(__name__)


def _format_e164_india(mobile_number: str) -> str:
    """Format a 10-digit normalized mobile number into E.164 (`+91...`)."""
    cleaned = mobile_number.strip()
    if cleaned.startswith("+"):
        return cleaned
    return f"+91{cleaned}"


class TwilioSMSOTPDeliveryService(OTPDeliveryService):
    """Dispatches OTP SMS messages through Twilio's Messages REST endpoint."""

    provider_name: str = "twilio"

    def __init__(
        self,
        *,
        account_sid: Optional[str],
        auth_token: Optional[str],
        from_number: Optional[str],
        timeout_seconds: float = 5.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._account_sid = account_sid
        self._auth_token = auth_token
        self._from_number = from_number
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    async def send_otp(
        self,
        *,
        session_id: str,
        mobile_number: str,
        otp_code: str,
        ttl_seconds: int,
    ) -> None:
        """Send an SMS OTP via Twilio without logging the OTP code or raw phone number."""
        if not self._account_sid or not self._auth_token or not self._from_number:
            raise OTPDeliveryError(
                code="otp_provider_not_configured",
                message="SMS OTP delivery provider credentials are not configured.",
                retryable=False,
            )

        url = f"https://api.twilio.com/2010-04-01/Accounts/{self._account_sid}/Messages.json"
        ttl_minutes = max(1, ttl_seconds // 60)
        body = (
            f"Your VoiceCare verification code is {otp_code}. "
            f"It expires in {ttl_minutes} minutes. Do not share this code with anyone."
        )
        form_data = {
            "To": _format_e164_india(mobile_number),
            "From": self._from_number,
            "Body": body,
        }

        try:
            if self._http_client is not None:
                response = await self._http_client.post(
                    url,
                    data=form_data,
                    auth=(self._account_sid, self._auth_token),
                    timeout=self._timeout_seconds,
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                    response = await client.post(
                        url,
                        data=form_data,
                        auth=(self._account_sid, self._auth_token),
                    )
        except httpx.TimeoutException as exc:
            logger.warning(
                "SMS OTP delivery timed out",
                extra={"event": "otp.delivery_failed", "data": {"provider": self.provider_name, "code": "timeout"}},
            )
            raise OTPDeliveryError(
                code="otp_delivery_timeout",
                message="SMS verification service timed out.",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "SMS OTP delivery network error",
                extra={"event": "otp.delivery_failed", "data": {"provider": self.provider_name, "code": "network_error"}},
            )
            raise OTPDeliveryError(
                code="otp_delivery_network_error",
                message="Unable to reach SMS verification service.",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            retryable = response.status_code == 429 or response.status_code >= 500
            logger.warning(
                "SMS OTP provider returned error status",
                extra={
                    "event": "otp.delivery_failed",
                    "data": {
                        "provider": self.provider_name,
                        "status_code": response.status_code,
                        "retryable": retryable,
                    },
                },
            )
            raise OTPDeliveryError(
                code="otp_provider_rejected",
                message="SMS verification service could not deliver the code.",
                retryable=retryable,
            )

        logger.info(
            "SMS OTP dispatched",
            extra={
                "event": "otp.sent",
                "data": {
                    "provider": self.provider_name,
                    "mobile_masked": mask_mobile_number(mobile_number),
                    "ttl_seconds": ttl_seconds,
                },
            },
        )
