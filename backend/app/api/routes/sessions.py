"""Session lifecycle endpoints (`POST /api/v1/sessions`, `DELETE /api/v1/sessions/{session_id}`)."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from app.core.logging import set_session_id
from app.core.security import is_valid_session_id
from app.services.session_store import RedisSessionStore, SessionStoreError

router = APIRouter(prefix="/sessions", tags=["sessions"])


class SessionCreateResponse(BaseModel):
    """Response payload for `POST /api/v1/sessions`."""

    session_id: str
    status: Literal["active"]
    created_at: datetime
    ttl_seconds: int


class SessionDeleteResponse(BaseModel):
    """Response payload for `DELETE /api/v1/sessions/{session_id}`."""

    session_id: str
    deleted: bool
    message: str


@router.post(
    "",
    response_model=SessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_session(request: Request) -> SessionCreateResponse:
    """Start a new voice support call session in Redis."""
    store: RedisSessionStore = request.app.state.session_store
    try:
        state = await store.create_session()
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session store unavailable.",
        ) from exc

    set_session_id(state.session_id)
    return SessionCreateResponse(
        session_id=state.session_id,
        status="active",
        created_at=state.created_at,
        ttl_seconds=request.app.state.settings.session_ttl_seconds,
    )


@router.delete("/{session_id}", response_model=SessionDeleteResponse)
async def delete_session(session_id: str, request: Request) -> SessionDeleteResponse:
    """End a support call session and immediately delete its Redis state."""
    if not is_valid_session_id(session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session_id format.",
        )
    set_session_id(session_id)
    store: RedisSessionStore = request.app.state.session_store
    try:
        deleted = await store.delete_session(session_id)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session store unavailable.",
        ) from exc

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        )

    otp_delivery = getattr(request.app.state, "otp_delivery_service", None)
    if otp_delivery is not None:
        otp_delivery.clear_dev_otp(session_id)

    registry = getattr(request.app.state, "active_stream_registry", None)
    if registry is not None:
        await registry.close_session(session_id, reason="session_deleted")

    return SessionDeleteResponse(
        session_id=session_id,
        deleted=True,
        message="Session ended.",
    )
