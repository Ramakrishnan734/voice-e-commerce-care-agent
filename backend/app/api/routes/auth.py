"""Typed-only OTP verification and resend REST endpoints."""

import time

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.api.routes.voice import _build_voice_response
from app.contracts.voice_contracts import VoiceTurnResponse
from app.core.logging import set_session_id
from app.core.security import is_valid_session_id
from app.orchestrator import OrchestratorGraph
from app.services.session_store import (
    SessionLockTimeoutError,
    SessionNotFoundError,
    SessionStoreError,
    SessionVersionConflictError,
)
from app.services.tts import TTSService

router = APIRouter(prefix="/sessions", tags=["auth"])


class VerifyOTPRequest(BaseModel):
    """Typed 6-digit OTP payload (string preserves leading zeros)."""

    otp: str = Field(
        ...,
        min_length=6,
        max_length=6,
        pattern=r"^[0-9]{6}$",
        description="Six-digit verification code entered via the UI keypad.",
    )


@router.post("/{session_id}/auth/otp/verify", response_model=VoiceTurnResponse)
async def verify_session_otp(
    session_id: str,
    body: VerifyOTPRequest,
    request: Request,
) -> VoiceTurnResponse:
    """Verify a typed 6-digit OTP for an active session and auto-resume any paused intent."""
    if not is_valid_session_id(session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session_id format.",
        )
    set_session_id(session_id)
    started_at = time.perf_counter()
    latencies: dict[str, float] = {}

    orchestrator: OrchestratorGraph = request.app.state.orchestrator
    tts_service: TTSService = request.app.state.tts_service

    try:
        orch_result = await orchestrator.verify_otp_for_session(session_id, body.otp)
    except SessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        ) from exc
    except SessionVersionConflictError as exc:
        if exc.reason == "session_ended":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Session not found",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another request for this call is currently in progress. Please try again.",
        ) from exc
    except SessionLockTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another request for this call is currently in progress. Please try again.",
        ) from exc
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session store unavailable.",
        ) from exc

    registry = getattr(request.app.state, "active_stream_registry", None)
    if registry is not None:
        await registry.cancel_session(session_id, reason="otp_submitted", wait_cleanup=False)

    latencies.update(orch_result.latency_ms)

    return await _build_voice_response(
        session_id=session_id,
        tts_service=tts_service,
        transcript="",
        response_text=orch_result.response_text,
        intent=orch_result.intent,
        agent=orch_result.agent_name,
        turn_status=orch_result.status,
        session_ended=orch_result.session_ended,
        structured_data=orch_result.structured_data,
        latencies=latencies,
        started_at=started_at,
        error=orch_result.error,
    )


@router.post("/{session_id}/auth/otp/resend", response_model=VoiceTurnResponse)
async def resend_session_otp(
    session_id: str,
    request: Request,
) -> VoiceTurnResponse:
    """Rotate and resend a 6-digit OTP for an active session subject to cooldown & limits."""
    if not is_valid_session_id(session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session_id format.",
        )
    set_session_id(session_id)
    started_at = time.perf_counter()
    latencies: dict[str, float] = {}

    orchestrator: OrchestratorGraph = request.app.state.orchestrator
    tts_service: TTSService = request.app.state.tts_service

    try:
        orch_result = await orchestrator.resend_otp_for_session(session_id)
    except SessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        ) from exc
    except SessionVersionConflictError as exc:
        if exc.reason == "session_ended":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Session not found",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another request for this call is currently in progress. Please try again.",
        ) from exc
    except SessionLockTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another request for this call is currently in progress. Please try again.",
        ) from exc
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session store unavailable.",
        ) from exc

    registry = getattr(request.app.state, "active_stream_registry", None)
    if registry is not None:
        await registry.cancel_session(session_id, reason="otp_submitted", wait_cleanup=False)

    latencies.update(orch_result.latency_ms)

    return await _build_voice_response(
        session_id=session_id,
        tts_service=tts_service,
        transcript="",
        response_text=orch_result.response_text,
        intent=orch_result.intent,
        agent=orch_result.agent_name,
        turn_status=orch_result.status,
        session_ended=orch_result.session_ended,
        structured_data=orch_result.structured_data,
        latencies=latencies,
        started_at=started_at,
        error=orch_result.error,
    )
