"""Pydantic contracts for Text-to-Speech synthesis and the REST voice turn envelope."""

from typing import Any, Optional

from pydantic import BaseModel, Field

from app.contracts.agent_contracts import AgentError


class TTSResult(BaseModel):
    """Normalized synthesis result returned by any `TTSService` implementation."""

    audio_bytes: Optional[bytes] = None
    audio_mime_type: str = "audio/mpeg"
    tts_fallback: bool = False
    latency_ms: float = 0.0
    error_code: Optional[str] = None


class TTSProviderError(Exception):
    """Domain exception describing an ElevenLabs / TTS provider failure."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: Optional[int] = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable


class VoiceTurnResponse(BaseModel):
    """Approved JSON REST response envelope for `POST /api/v1/sessions/{session_id}/voice`."""

    session_id: str
    audio_base64: Optional[str] = None
    audio_mime_type: str = "audio/mpeg"
    tts_fallback: bool = False
    transcript: str = ""
    response_text: str
    intent: Optional[str] = None
    agent: str
    status: str
    session_ended: bool = False
    structured_data: dict[str, Any] = Field(default_factory=dict)
    latency_ms: dict[str, float] = Field(default_factory=dict)
    error: Optional[AgentError] = None
