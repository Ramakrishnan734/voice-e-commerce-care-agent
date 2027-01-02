"""Voice turn REST endpoint (`POST /api/v1/sessions/{session_id}/voice`)."""

import base64
import logging
import time
from typing import Optional

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status

from app.contracts.agent_contracts import AgentError
from app.contracts.stt_contracts import (
    DEFAULT_STT_RETRY_PROMPT,
    AudioValidationError,
    STTProviderError,
)
from app.contracts.voice_contracts import VoiceTurnResponse
from app.core.logging import sanitize_log_text, set_session_id
from app.core.security import is_valid_session_id
from app.orchestrator import OrchestratorGraph
from app.services.session_store import (
    RedisSessionStore,
    SessionLockTimeoutError,
    SessionNotFoundError,
    SessionStoreError,
    SessionVersionConflictError,
)
from app.services.stt import STTService
from app.services.tts import TTSService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/sessions", tags=["voice"])

_STT_ERROR_RETRY_PROMPT = (
    "I'm having trouble processing audio right now. Please try speaking again in a moment."
)


async def _build_voice_response(
    *,
    session_id: str,
    tts_service: TTSService,
    transcript: str,
    response_text: str,
    intent: Optional[str],
    agent: str,
    turn_status: str,
    session_ended: bool,
    structured_data: dict,
    latencies: dict[str, float],
    started_at: float,
    error: Optional[AgentError] = None,
) -> VoiceTurnResponse:
    tts_result = await tts_service.synthesize(response_text)
    latencies["tts_ms"] = tts_result.latency_ms
    latencies["total_ms"] = round((time.perf_counter() - started_at) * 1000.0, 2)

    audio_b64 = (
        base64.b64encode(tts_result.audio_bytes).decode("ascii")
        if tts_result.audio_bytes and not tts_result.tts_fallback
        else None
    )

    logger.info(
        "Voice turn completed",
        extra={
            "event": "voice_turn.completed",
            "data": {
                "intent": intent,
                "agent": agent,
                "status": turn_status,
                "tts_fallback": tts_result.tts_fallback,
                "session_ended": session_ended,
                "latency_ms": latencies,
            },
        },
    )

    return VoiceTurnResponse(
        session_id=session_id,
        audio_base64=audio_b64,
        audio_mime_type=tts_result.audio_mime_type,
        tts_fallback=tts_result.tts_fallback,
        transcript=transcript,
        response_text=response_text,
        intent=intent,
        agent=agent,
        status=turn_status,
        session_ended=session_ended,
        structured_data=structured_data,
        latency_ms=latencies,
        error=error,
    )


@router.post("/{session_id}/voice", response_model=VoiceTurnResponse)
async def process_voice_turn(
    session_id: str,
    request: Request,
    audio: UploadFile = File(...),
) -> VoiceTurnResponse:
    """Process one full REST voice turn: STT -> LangGraph Orchestrator -> TTS."""
    if not is_valid_session_id(session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session_id format.",
        )
    set_session_id(session_id)
    started_at = time.perf_counter()
    latencies: dict[str, float] = {}

    session_store: RedisSessionStore = request.app.state.session_store
    stt_service: STTService = request.app.state.stt_service
    orchestrator: OrchestratorGraph = request.app.state.orchestrator
    tts_service: TTSService = request.app.state.tts_service

    try:
        session_state = await session_store.get_session(session_id)
    except SessionStoreError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session store unavailable.",
        ) from exc

    if session_state is None or session_state.status != "active":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        )

    upload_started = time.perf_counter()
    max_audio_bytes = request.app.state.settings.stt_max_audio_bytes
    audio_bytes = await audio.read(max_audio_bytes + 1)
    latencies["upload_ms"] = round((time.perf_counter() - upload_started) * 1000.0, 2)

    try:
        stt_result = await stt_service.transcribe(
            audio_bytes=audio_bytes,
            filename=audio.filename or "recording.webm",
            content_type=audio.content_type,
        )
    except AudioValidationError as exc:
        if exc.code in ("unsupported_mime_type", "audio_too_large"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            ) from exc
        return await _build_voice_response(
            session_id=session_id,
            tts_service=tts_service,
            transcript="",
            response_text=exc.retry_prompt,
            intent=None,
            agent="stt_service",
            turn_status="unclear_audio",
            session_ended=False,
            structured_data={},
            latencies=latencies,
            started_at=started_at,
            error=AgentError(code=exc.code, message=exc.message, retryable=True),
        )
    except STTProviderError as exc:
        return await _build_voice_response(
            session_id=session_id,
            tts_service=tts_service,
            transcript="",
            response_text=_STT_ERROR_RETRY_PROMPT,
            intent=None,
            agent="stt_service",
            turn_status="stt_error",
            session_ended=False,
            structured_data={},
            latencies=latencies,
            started_at=started_at,
            error=AgentError(code=exc.code, message=exc.message, retryable=exc.retryable),
        )

    latencies["stt_ms"] = stt_result.latency_ms

    if not stt_result.is_valid:
        retry_prompt = stt_result.retry_prompt or DEFAULT_STT_RETRY_PROMPT
        return await _build_voice_response(
            session_id=session_id,
            tts_service=tts_service,
            transcript="",
            response_text=retry_prompt,
            intent=None,
            agent="stt_service",
            turn_status="unclear_audio",
            session_ended=False,
            structured_data={},
            latencies=latencies,
            started_at=started_at,
            error=AgentError(
                code=stt_result.failure_reason or "unclear_audio",
                message="Audio could not be transcribed clearly.",
                retryable=True,
            ),
        )

    try:
        orch_result = await orchestrator.run_turn(session_id, stt_result.text)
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

    latencies.update(orch_result.latency_ms)

    if orch_result.error is not None and orch_result.error.code == "spoken_otp_not_allowed":
        safe_transcript = "[Spoken input ignored while verification code is pending]"
    else:
        safe_transcript = sanitize_log_text(stt_result.text)

    return await _build_voice_response(
        session_id=session_id,
        tts_service=tts_service,
        transcript=safe_transcript,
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
