"""Factory enforcing strict environment separation for OTP delivery providers."""

from app.core.config import Settings
from app.services.otp.base import OTPDeliveryService
from app.services.otp.mock_delivery import MockOTPDeliveryService
from app.services.otp.twilio_delivery import TwilioSMSOTPDeliveryService


def create_otp_delivery_service(settings: Settings) -> OTPDeliveryService:
    """Create the configured `OTPDeliveryService`, failing fast if mock is requested in prod."""
    settings.validate_security_config()
    provider = settings.otp_delivery_provider.strip().lower()

    if provider == "mock":
        if not settings.is_dev_mock_otp_allowed:
            raise RuntimeError("Mock OTP delivery is permitted only in development or test mode.")
        return MockOTPDeliveryService()

    if provider == "twilio":
        return TwilioSMSOTPDeliveryService(
            account_sid=settings.twilio_account_sid,
            auth_token=settings.twilio_auth_token,
            from_number=settings.twilio_from_number,
        )

    raise ValueError(f"Unsupported OTP_DELIVERY_PROVIDER: '{settings.otp_delivery_provider}'")
