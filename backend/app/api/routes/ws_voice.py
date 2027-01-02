"""Full-duplex WebSocket voice endpoint (`WS /api/v1/sessions/{session_id}/stream`)."""

import logging
from typing import Optional

from fastapi import APIRouter, WebSocket

from app.core.logging import clear_request_context, set_session_id
from app.core.security import is_valid_session_id
from app.services.session_store import RedisSessionStore, SessionStoreError
from app.services.streaming.lifecycle import ActiveStreamRegistry
from app.services.streaming.protocol import (
    WS_CLOSE_CONCURRENCY_LIMIT,
    WS_CLOSE_INTERNAL_ERROR,
    WS_CLOSE_ORIGIN_FORBIDDEN,
    WS_CLOSE_POLICY_VIOLATION,
    WS_CLOSE_SESSION_NOT_FOUND,
)
from app.services.streaming.session_manager import StreamingSessionManager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/sessions", tags=["streaming"])


def is_ws_origin_allowed(
    origin: Optional[str],
    allowed_origins: list[str],
    *,
    allow_missing_origin: bool,
) -> bool:
    """Validate WebSocket Origin header against configured CORS allowlist."""
    if not origin:
        return allow_missing_origin
    normalized = origin.strip().rstrip("/").lower()
    allowed_normalized = {item.strip().rstrip("/").lower() for item in allowed_origins if item.strip()}
    return normalized in allowed_normalized


@router.websocket("/{session_id}/stream")
async def voice_stream_websocket(websocket: WebSocket, session_id: str) -> None:
    """Full-duplex v2.0 WebSocket audio ingestion and control endpoint."""
    try:
        if not is_valid_session_id(session_id):
            logger.warning(
                "Rejected WebSocket connection due to invalid session_id format",
                extra={"event": "ws.invalid_session_id"},
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Invalid Session ID")
            return

        set_session_id(session_id)
        app_state = websocket.app.state
        settings = app_state.settings
        session_store: RedisSessionStore = app_state.session_store
        registry: ActiveStreamRegistry = app_state.active_stream_registry
        manager: StreamingSessionManager = app_state.streaming_session_manager

        # 1. Pre-accept Origin allowlist check (CSWSH protection)
        origin = websocket.headers.get("origin")
        allow_missing = getattr(
            settings, "effective_ws_allow_missing_origin", not settings.is_production
        )
        if not is_ws_origin_allowed(
            origin, settings.cors_origins_list, allow_missing_origin=allow_missing
        ):
            logger.warning(
                "Rejected WebSocket connection due to disallowed Origin",
                extra={
                    "event": "ws.origin_rejected",
                    "data": {"origin": origin[:256] if origin else None},
                },
            )
            await websocket.close(code=WS_CLOSE_ORIGIN_FORBIDDEN, reason="Origin Forbidden")
            return

        # 2. Pre-accept active Redis session validation
        try:
            session_state = await session_store.get_session(session_id)
        except SessionStoreError:
            logger.warning(
                "Redis unavailable during WebSocket handshake",
                extra={"event": "ws.session_store_error"},
            )
            await websocket.close(code=WS_CLOSE_INTERNAL_ERROR, reason="Session Store Unavailable")
            return

        if session_state is None or session_state.status != "active":
            logger.info(
                "Rejected WebSocket connection for missing or inactive session",
                extra={"event": "ws.session_not_found"},
            )
            await websocket.close(code=WS_CLOSE_SESSION_NOT_FOUND, reason="Session Not Found")
            return

        # 3. Pre-accept per-session exclusivity & global concurrency cap
        stream = manager.create_session(session_id=session_id, websocket=websocket)
        registered, reject_reason = await registry.try_register(session_id, stream)
        if not registered:
            logger.warning(
                "Rejected WebSocket connection due to concurrency limit",
                extra={"event": "ws.concurrency_rejected", "data": {"reason": reject_reason}},
            )
            await websocket.close(
                code=WS_CLOSE_CONCURRENCY_LIMIT, reason="Concurrency Limit Exceeded"
            )
            return

        try:
            await websocket.accept()
            logger.info(
                "WebSocket stream accepted",
                extra={
                    "event": "ws.accepted",
                    "data": {"active_streams": registry.active_count},
                },
            )
            await manager.run_connection(stream, websocket)
        finally:
            await stream.cleanup(reason="endpoint_exit")
    finally:
        clear_request_context()
