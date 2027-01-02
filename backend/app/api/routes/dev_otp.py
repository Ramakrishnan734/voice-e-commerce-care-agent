"""Development/test-only mock OTP retrieval endpoint (`GET /api/v1/dev/otp/{session_id}`).

Mounted ONLY when `APP_ENV in ("development", "test")` AND `OTP_DELIVERY_PROVIDER == "mock"`.
Never registered in production and double-checked inside the handler itself.
"""

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from app.core.logging import set_session_id
from app.core.security import is_valid_session_id

router = APIRouter(prefix="/dev", tags=["dev"])


class DevOTPResponse(BaseModel):
    """Response payload for local development mock OTP inspection."""

    session_id: str
    otp: str
    dev_mode: bool = True


@router.get("/otp/{session_id}", response_model=DevOTPResponse)
async def get_dev_mock_otp(session_id: str, request: Request) -> DevOTPResponse:
    """Return the active in-memory mock OTP for a session in local development/test only."""
    settings = request.app.state.settings
    if not settings.is_dev_mock_otp_allowed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Not found",
        )

    if not is_valid_session_id(session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session_id format.",
        )

    set_session_id(session_id)
    otp_service = request.app.state.otp_delivery_service
    code = otp_service.get_dev_otp(session_id)
    if not code:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active mock OTP for this session.",
        )

    return DevOTPResponse(session_id=session_id, otp=code, dev_mode=True)
