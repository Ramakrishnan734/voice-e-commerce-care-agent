"""End-to-end backend vertical slice tests for `POST /api/v1/sessions/{session_id}/voice`."""

import base64
from collections.abc import AsyncIterator
from typing import Optional

import httpx
import pytest
import pytest_asyncio

from app.agents import OrderAgent
from app.contracts.agent_contracts import ExtractedEntities
from app.contracts.session_contracts import SessionState
from app.contracts.stt_contracts import AudioValidationError, STTProviderError, STTResult
from app.contracts.voice_contracts import TTSResult
from app.db.seed import seed_database
from app.main import create_app
from app.orchestrator import IntentClassification, IntentClassifier, OrchestratorGraph
from app.repositories import OrderRepository
from app.services.stt import STTService
from app.services.tts import TTSService

_AUDIO_PAYLOAD = b"RIFF" + (b"\x00" * 2048)
_FAKE_MP3 = b"ID3\x04\x00voice-slice-mp3-audio"


class _StubSTT(STTService):
    provider_name = "stub"

    def __init__(self, outcome: STTResult | Exception) -> None:
        self._outcome = outcome

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "audio.webm",
        content_type: Optional[str] = None,
    ) -> STTResult:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


class _StubClassifier(IntentClassifier):
    def __init__(self, classification: IntentClassification) -> None:
        self._classification = classification

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        return self._classification


class _StubTTS(TTSService):
    provider_name = "stub"

    def __init__(self, *, fallback: bool = False) -> None:
        self._fallback = fallback

    async def synthesize(self, text: str) -> TTSResult:
        if self._fallback:
            return TTSResult(
                audio_bytes=None,
                audio_mime_type="audio/mpeg",
                tts_fallback=True,
                latency_ms=12.5,
                error_code="tts_upstream_error",
            )
        return TTSResult(
            audio_bytes=_FAKE_MP3,
            audio_mime_type="audio/mpeg",
            tts_fallback=False,
            latency_ms=18.2,
        )


@pytest_asyncio.fixture
async def voice_app_and_client() -> AsyncIterator[tuple[object, httpx.AsyncClient]]:
    await seed_database()
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client


@pytest.mark.asyncio
async def test_voice_turn_full_vertical_slice_order_track_with_audio(
    voice_app_and_client,
) -> None:
    app, client = voice_app_and_client
    app.state.stt_service = _StubSTT(
        STTResult(text="Where is my order ORD-1002?", is_valid=True, latency_ms=42.0)
    )
    app.state.tts_service = _StubTTS(fallback=False)
    app.state.orchestrator = OrchestratorGraph(
        session_store=app.state.session_store,
        classifier=_StubClassifier(
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.96,
                entities=ExtractedEntities(order_id="ORD-1002"),
            )
        ),
        settings=app.state.settings,
        agents={"order": OrderAgent(OrderRepository(app.state.db_session_factory))},
    )

    create_resp = await client.post("/api/v1/sessions")
    assert create_resp.status_code == 201
    session_id = create_resp.json()["session_id"]

    try:
        voice_resp = await client.post(
            f"/api/v1/sessions/{session_id}/voice",
            files={"audio": ("query.webm", _AUDIO_PAYLOAD, "audio/webm")},
        )
        assert voice_resp.status_code == 200
        body = voice_resp.json()

        assert body["session_id"] == session_id
        assert body["transcript"] == "Where is my order ORD-1002?"
        assert body["intent"] == "order"
        assert body["agent"] == "order_agent"
        assert body["status"] == "success"
        assert body["session_ended"] is False
        assert body["tts_fallback"] is False
        assert body["audio_mime_type"] == "audio/mpeg"
        assert base64.b64decode(body["audio_base64"]) == _FAKE_MP3
        assert "Apple Watch Series 10" in body["response_text"]
        assert "shipped" in body["response_text"].lower()
        assert {"upload_ms", "stt_ms", "tts_ms", "total_ms"}.issubset(
            set(body["latency_ms"].keys())
        )

        saved = await app.state.session_store.get_session(session_id)
        assert saved is not None
        assert saved.context.last_order_id == "ORD-1002"
        assert saved.turn_count == 1
    finally:
        await client.delete(f"/api/v1/sessions/{session_id}")


@pytest.mark.asyncio
async def test_voice_turn_tts_fallback_returns_200_with_text(voice_app_and_client) -> None:
    app, client = voice_app_and_client
    app.state.stt_service = _StubSTT(
        STTResult(text="Track ORD-1002", is_valid=True, latency_ms=25.0)
    )
    app.state.tts_service = _StubTTS(fallback=True)
    app.state.orchestrator = OrchestratorGraph(
        session_store=app.state.session_store,
        classifier=_StubClassifier(
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1002"),
            )
        ),
        settings=app.state.settings,
        agents={"order": OrderAgent(OrderRepository(app.state.db_session_factory))},
    )

    session_id = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        resp = await client.post(
            f"/api/v1/sessions/{session_id}/voice",
            files={"audio": ("query.webm", _AUDIO_PAYLOAD, "audio/webm")},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["tts_fallback"] is True
        assert body["audio_base64"] is None
        assert "Apple Watch Series 10" in body["response_text"]
    finally:
        await client.delete(f"/api/v1/sessions/{session_id}")


@pytest.mark.asyncio
async def test_voice_turn_unclear_audio_and_stt_error_do_not_pollute_session_history(
    voice_app_and_client,
) -> None:
    app, client = voice_app_and_client
    app.state.tts_service = _StubTTS(fallback=False)
    session_id = (await client.post("/api/v1/sessions")).json()["session_id"]

    try:
        app.state.stt_service = _StubSTT(
            STTResult(
                text="",
                is_valid=False,
                failure_reason="silence_detected",
                retry_prompt="I didn't catch that clearly. Could you please speak again?",
                latency_ms=30.0,
            )
        )
        resp_silence = await client.post(
            f"/api/v1/sessions/{session_id}/voice",
            files={"audio": ("silence.webm", _AUDIO_PAYLOAD, "audio/webm")},
        )
        assert resp_silence.status_code == 200
        assert resp_silence.json()["status"] == "unclear_audio"

        app.state.stt_service = _StubSTT(
            STTProviderError(code="stt_timeout", message="Timed out", retryable=True)
        )
        resp_err = await client.post(
            f"/api/v1/sessions/{session_id}/voice",
            files={"audio": ("clip.webm", _AUDIO_PAYLOAD, "audio/webm")},
        )
        assert resp_err.status_code == 200
        assert resp_err.json()["status"] == "stt_error"
        assert resp_err.json()["error"]["code"] == "stt_timeout"

        saved = await app.state.session_store.get_session(session_id)
        assert saved is not None
        assert saved.turn_count == 0
        assert saved.conversation_history == []
    finally:
        await client.delete(f"/api/v1/sessions/{session_id}")


@pytest.mark.asyncio
async def test_voice_turn_rejects_unsupported_mime_and_unknown_session(
    voice_app_and_client,
) -> None:
    app, client = voice_app_and_client
    app.state.tts_service = _StubTTS(fallback=False)
    app.state.stt_service = _StubSTT(
        AudioValidationError(code="unsupported_mime_type", message="Unsupported MIME text/plain")
    )

    missing_resp = await client.post(
        "/api/v1/sessions/does-not-exist/voice",
        files={"audio": ("clip.webm", _AUDIO_PAYLOAD, "audio/webm")},
    )
    assert missing_resp.status_code == 404

    session_id = (await client.post("/api/v1/sessions")).json()["session_id"]
    try:
        bad_mime = await client.post(
            f"/api/v1/sessions/{session_id}/voice",
            files={"audio": ("notes.txt", _AUDIO_PAYLOAD, "text/plain")},
        )
        assert bad_mime.status_code == 400
    finally:
        await client.delete(f"/api/v1/sessions/{session_id}")


@pytest.mark.asyncio
async def test_cors_allows_frontend_origin_for_voice_and_sessions(voice_app_and_client) -> None:
    _, client = voice_app_and_client
    for path in ("/api/v1/sessions", "/api/v1/sessions/abc/voice"):
        resp = await client.options(
            path,
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["access-control-allow-origin"] == "http://localhost:5173"

    blocked = await client.options(
        "/api/v1/sessions",
        headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in blocked.headers


@pytest.mark.asyncio
async def test_voice_turn_goodbye_deletes_session(voice_app_and_client) -> None:
    app, client = voice_app_and_client
    app.state.stt_service = _StubSTT(
        STTResult(text="Thanks, goodbye!", is_valid=True, latency_ms=20.0)
    )
    app.state.tts_service = _StubTTS(fallback=False)
    app.state.orchestrator = OrchestratorGraph(
        session_store=app.state.session_store,
        classifier=_StubClassifier(IntentClassification(intent="goodbye", confidence=0.98)),
        settings=app.state.settings,
    )

    session_id = (await client.post("/api/v1/sessions")).json()["session_id"]
    resp = await client.post(
        f"/api/v1/sessions/{session_id}/voice",
        files={"audio": ("bye.webm", _AUDIO_PAYLOAD, "audio/webm")},
    )
    assert resp.status_code == 200
    assert resp.json()["session_ended"] is True

    after_bye = await client.post(
        f"/api/v1/sessions/{session_id}/voice",
        files={"audio": ("hello.webm", _AUDIO_PAYLOAD, "audio/webm")},
    )
    assert after_bye.status_code == 404
