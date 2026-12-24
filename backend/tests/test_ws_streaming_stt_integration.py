"""Integration tests for WebSocket audio uplink -> Streaming STT -> JSON control envelopes.

Uses mocked Sarvam WebSocket and Groq batch HTTP transports with real Redis and PostgreSQL.
Never invokes live external providers.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from typing import Any, Optional
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.contracts.session_contracts import OTPChallengeState
from app.contracts.stt_contracts import STTResult
from app.contracts.voice_contracts import TTSResult
from app.core.config import Settings
from app.db.models import Customer
from app.main import create_app
from app.services.otp import generate_salt, hash_mobile_for_rate_limit, hash_otp
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_16K,
    FLAG_EOS,
    FRAME_UPLINK,
    WS_CLOSE_NORMAL,
    build_json_envelope,
    pack_binary_frame,
)
from app.services.streaming.stt.events import STTTranscriptHandoff
from app.services.streaming.stt.router import create_stt_provider_router
from app.services.stt import STTService
from app.services.tts import TTSService


class _FakeSarvamWS:
    """Deterministic async WebSocket matching websockets client interface."""

    def __init__(self, *, on_send: Optional[Any] = None) -> None:
        self.sent_json: list[dict[str, Any]] = []
        self.closed = False
        self._on_send = on_send
        self._incoming: asyncio.Queue[Any] = asyncio.Queue()

    async def push(self, item: Any) -> None:
        await self._incoming.put(item)

    async def send(self, data: str) -> None:
        parsed = json.loads(data)
        self.sent_json.append(parsed)
        if self._on_send is not None:
            res = self._on_send(self, parsed)
            if asyncio.iscoroutine(res):
                await res

    async def close(self) -> None:
        self.closed = True
        await self._incoming.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, str) else json.dumps(item)


class _StubBatchGroqService:
    """Fake GroqWhisperSTTService validating zero live HTTP calls."""

    def __init__(
        self,
        *,
        result: Optional[STTResult] = None,
        delay_seconds: float = 0.0,
        error: Optional[Exception] = None,
    ) -> None:
        self._api_key = "gsk-mock-valid-key-0001"
        self.calls: list[tuple[int, str, Optional[str]]] = []
        self._result = result or STTResult(
            text="Where is my order ORD-1002?",
            is_valid=True,
            language="en",
            duration_seconds=1.2,
            latency_ms=12.5,
        )
        self._delay_seconds = delay_seconds
        self._error = error

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "utterance.wav",
        content_type: Optional[str] = "audio/wav",
    ) -> STTResult:
        self.calls.append((len(audio_bytes), filename, content_type))
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        if self._error is not None:
            raise self._error
        return self._result


class _StubRESTSTT(STTService):
    provider_name = "stub"

    async def transcribe(self, audio_bytes: bytes, filename: str = "a.webm", content_type=None) -> STTResult:
        return STTResult(text="Where is my order ORD-1002?", is_valid=True, latency_ms=4.0)


class _StubTTS(TTSService):
    provider_name = "stub"

    async def synthesize(self, text: str) -> TTSResult:
        return TTSResult(
            audio_bytes=b"ID3\x04\x00stt-ws",
            audio_mime_type="audio/mpeg",
            tts_fallback=False,
            latency_ms=3.0,
        )


def _make_settings(**overrides: Any) -> Settings:
    return Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"ws-stt-secret-{uuid4().hex}-padding-0000",
        cors_origins="http://localhost:5173,http://127.0.0.1:5173",
        enable_live_provider_tests=False,
        **overrides,
    )


def _ctrl(session_id: str, event_type: str, payload: dict[str, Any], seq: int = 1) -> str:
    return build_json_envelope(
        event_type=event_type,
        session_id=session_id,
        seq=seq,
        ts_ms=seq * 10,
        payload=payload,
    )


def _pcm_frame(seq: int, samples: int = 512, *, flags: int = 0) -> bytes:
    return pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        generation_id=0,
        seq=seq,
        ts_ms=seq * 32,
        payload=b"\x01\x00" * samples,
        flags=flags,
    )


def _wire_router(app: Any, settings: Settings, *, groq_svc: Any, ws_factory: Any = None) -> Any:
    router = create_stt_provider_router(
        settings,
        groq_stt_service=groq_svc,
        sarvam_ws_connect_factory=ws_factory,
    )
    app.state.stt_router = router
    app.state.streaming_session_manager._stt_router = router
    return router


def test_ws_sarvam_streaming_emits_partials_final_and_handoff() -> None:
    created_sockets: list[_FakeSarvamWS] = []
    handoffs: list[STTTranscriptHandoff] = []

    async def fake_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
        assert additional_headers["Api-Subscription-Key"] == "srv-mock-secret-key"
        assert "srv-mock-secret-key" not in url

        async def _on_send(ws: _FakeSarvamWS, msg: dict[str, Any]) -> None:
            if msg["event"] == "audio_input":
                await ws.push(
                    {
                        "event": "transcript.partial",
                        "text": "En order",
                        "language": "ta-IN",
                        "utterance_idx": 0,
                    }
                )
            elif msg["event"] == "speech_end":
                await ws.push(
                    {
                        "event": "transcript.final",
                        "text": "En order ORD-1002 enga irukku?",
                        "language": "ta-IN",
                        "start_s": 0.0,
                        "end_s": 1.1,
                        "utterance_idx": 0,
                    }
                )
                await ws.push({"event": "session.end", "audio_duration_s": 1.1})

        ws = _FakeSarvamWS(on_send=_on_send)
        created_sockets.append(ws)
        return ws

    settings = _make_settings(
        stt_provider="sarvam",
        stt_mode="streaming",
        sarvam_api_key="srv-mock-secret-key",
        sarvam_stt_endpointing="manual",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=fake_connect)

        async def _capture(h: STTTranscriptHandoff) -> None:
            handoffs.append(h)

        app.state.streaming_session_manager._on_final_transcript = _capture
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(
                        sid,
                        "session.start",
                        {
                            "stt_provider": "sarvam",
                            "stt_mode": "streaming",
                            "response_mode": "llm_stream",
                        },
                        seq=1,
                    )
                )
                ready = ws.receive_json()
                assert ready["type"] == "session.ready"
                assert ready["payload"]["stt_provider"] == "sarvam"
                assert ready["payload"]["stt_mode"] == "streaming"
                assert ready["payload"]["stt_streaming"] is True
                assert ready["payload"]["stt_fallback_used"] is False

                ws.send_bytes(_pcm_frame(1))
                partial = ws.receive_json()
                assert partial["v"] == 2
                assert partial["type"] == "transcript.partial"
                assert partial["turn_id"] == "turn-001"
                assert partial["payload"]["text"] == "En order"
                assert partial["payload"]["provider"] == "sarvam"
                assert partial["payload"]["is_sanitized"] is True

                ws.send_text(_ctrl(sid, "audio.input.end", {"reason": "manual_stop"}, seq=2))
                final = ws.receive_json()
                assert final["v"] == 2
                assert final["type"] == "transcript.final"
                assert final["turn_id"] == "turn-001"
                assert final["payload"]["text"] == "En order ORD-1002 enga irukku?"
                assert final["payload"]["is_valid"] is True
                assert final["payload"]["language"] == "ta-IN"
                assert final["payload"]["is_sanitized"] is True

                ws.send_text(_ctrl(sid, "session.end", {"reason": "user_hangup"}, seq=3))
                assert ws.receive_json()["type"] == "session.ended"

            assert len(handoffs) == 1
            assert handoffs[0].provider == "sarvam"
            assert handoffs[0].mode == "streaming"
            assert handoffs[0].turn_id == "turn-001"
            assert handoffs[0].text == "En order ORD-1002 enga irukku?"
            assert created_sockets and created_sockets[0].closed is True
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_groq_batch_emits_no_partials_and_finalizes_on_eos() -> None:
    groq_svc = _StubBatchGroqService()
    handoffs: list[STTTranscriptHandoff] = []
    settings = _make_settings(
        stt_provider="groq",
        stt_mode="batch",
        groq_api_key="gsk-mock-valid-key-0001",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=groq_svc)

        async def _capture(h: STTTranscriptHandoff) -> None:
            handoffs.append(h)

        app.state.streaming_session_manager._on_final_transcript = _capture
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "groq", "stt_mode": "batch"}, seq=1)
                )
                ready = ws.receive_json()
                assert ready["payload"]["stt_provider"] == "groq"
                assert ready["payload"]["stt_mode"] == "batch"
                assert ready["payload"]["stt_streaming"] is False

                ws.send_bytes(_pcm_frame(1))
                ws.send_bytes(_pcm_frame(2))
                # No partial transcript should exist; ping returns immediately.
                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 42}, seq=2))
                msg = ws.receive_json()
                assert msg["type"] == "pong"
                assert len(groq_svc.calls) == 0

                ws.send_text(_ctrl(sid, "audio.input.end", {"reason": "manual_stop"}, seq=3))
                final = ws.receive_json()
                assert final["type"] == "transcript.final"
                assert final["payload"]["text"] == "Where is my order ORD-1002?"
                assert final["payload"]["is_valid"] is True
                assert len(groq_svc.calls) == 1

                ws.send_text(_ctrl(sid, "session.end", {"reason": "user_hangup"}, seq=4))
                assert ws.receive_json()["type"] == "session.ended"

            assert len(handoffs) == 1
            assert handoffs[0].provider == "groq"
            assert handoffs[0].mode == "batch"
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_incompatible_groq_streaming_rejected_without_silent_fallback() -> None:
    settings = _make_settings(
        stt_provider="groq",
        stt_mode="batch",
        stt_allow_batch_fallback=False,
        groq_api_key="gsk-mock-valid-key-0001",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=_StubBatchGroqService())
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(
                        sid,
                        "session.start",
                        {"stt_provider": "groq", "stt_mode": "streaming"},
                        seq=1,
                    )
                )
                err = ws.receive_json()
                assert err["type"] == "session.error"
                assert err["payload"]["code"] == "streaming_unsupported"
                assert err["payload"]["recoverable"] is True
                assert app.state.active_stream_registry.active_count == 1
        finally:
            client.delete(f"/api/v1/sessions/{sid}")
        assert app.state.active_stream_registry.active_count == 0


def test_ws_response_cancel_suppresses_late_stale_transcripts() -> None:
    created_sockets: list[_FakeSarvamWS] = []
    handoffs: list[STTTranscriptHandoff] = []
    audio_sent = asyncio.Event()

    async def fake_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
        async def _on_send(ws: _FakeSarvamWS, msg: dict[str, Any]) -> None:
            if msg["event"] == "audio_input":
                audio_sent.set()

        ws = _FakeSarvamWS(on_send=_on_send)
        created_sockets.append(ws)
        return ws

    settings = _make_settings(
        stt_provider="sarvam",
        stt_mode="streaming",
        sarvam_api_key="srv-mock-secret-key",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=fake_connect)

        async def _capture(h: STTTranscriptHandoff) -> None:
            handoffs.append(h)

        app.state.streaming_session_manager._on_final_transcript = _capture
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
                )
                assert ws.receive_json()["type"] == "session.ready"

                ws.send_bytes(_pcm_frame(1))
                client.portal.call(asyncio.wait_for, audio_sent.wait(), 2.0)

                ws.send_text(_ctrl(sid, "response.cancel", {"reason": "user_stop"}, seq=2))
                interrupted = ws.receive_json()
                assert interrupted["type"] == "response.interrupted"
                assert interrupted["payload"]["active_generation_id"] == 1

                # Push late partial & final onto cancelled provider socket -> MUST be suppressed
                if created_sockets:
                    client.portal.call(
                        created_sockets[0].push,
                        {"event": "transcript.partial", "text": "stale partial", "utterance_idx": 0},
                    )
                    client.portal.call(
                        created_sockets[0].push,
                        {"event": "transcript.final", "text": "stale final", "utterance_idx": 0},
                    )

                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 99}, seq=3))
                assert ws.receive_json()["type"] == "pong"
                assert len(handoffs) == 0
                assert created_sockets[0].closed is True

                ws.send_text(_ctrl(sid, "session.end", {"reason": "user_hangup"}, seq=4))
                assert ws.receive_json()["type"] == "session.ended"
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_concurrent_typed_otp_cancels_active_stt_and_rest_voice_coexists() -> None:
    created_sockets: list[_FakeSarvamWS] = []
    audio_sent = asyncio.Event()

    async def fake_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
        async def _on_send(ws: _FakeSarvamWS, msg: dict[str, Any]) -> None:
            if msg["event"] == "audio_input":
                audio_sent.set()

        ws = _FakeSarvamWS(on_send=_on_send)
        created_sockets.append(ws)
        return ws

    settings = _make_settings(
        stt_provider="sarvam",
        stt_mode="streaming",
        sarvam_api_key="srv-mock-secret-key",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=fake_connect)
        app.state.stt_service = _StubRESTSTT()
        app.state.tts_service = _StubTTS()
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            async def _seed_otp() -> None:
                async with app.state.db_session_factory() as db_sess:
                    cust = (
                        await db_sess.execute(select(Customer).where(Customer.customer_code == "CUST-101"))
                    ).scalar_one()
                state = await app.state.session_store.get_session(sid)
                assert state is not None
                salt = generate_salt()
                secret = settings.effective_otp_secret_key()
                now = datetime.now(timezone.utc)
                state.auth.auth_stage = "otp_pending"
                state.auth.mobile_number_masked = "******3210"
                state.auth.otp_challenge = OTPChallengeState(
                    pending_customer_id=cust.id,
                    pending_customer_name=cust.full_name,
                    pending_mobile_masked="******3210",
                    mobile_hmac=hash_mobile_for_rate_limit(cust.mobile_number, secret),
                    otp_hash=hash_otp(
                        "042918",
                        secret_key=secret,
                        session_id=sid,
                        customer_id=cust.id,
                        salt=salt,
                    ),
                    otp_salt=salt,
                    is_decoy=False,
                    expires_at=now + timedelta(minutes=3),
                    sent_at=now,
                )
                await app.state.session_store.save_session(state)

            client.portal.call(_seed_otp)

            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
                )
                assert ws.receive_json()["type"] == "session.ready"
                ws.send_bytes(_pcm_frame(1))
                client.portal.call(asyncio.wait_for, audio_sent.wait(), 2.0)

                otp_resp = client.post(
                    f"/api/v1/sessions/{sid}/auth/otp/verify",
                    json={"otp": "042918"},
                )
                assert otp_resp.status_code == 200
                assert otp_resp.json()["status"] == "success"

                interrupted = ws.receive_json()
                assert interrupted["type"] == "response.interrupted"
                assert interrupted["payload"]["reason"] == "otp_submitted"
                assert created_sockets[0].closed is True

            voice_resp = client.post(
                f"/api/v1/sessions/{sid}/voice",
                files={"audio": ("clip.webm", b"RIFF" + b"\x00" * 2048, "audio/webm")},
            )
            assert voice_resp.status_code == 200
            assert voice_resp.json()["session_id"] == sid
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_session_delete_closes_active_stt_cleanly() -> None:
    created_sockets: list[_FakeSarvamWS] = []
    audio_sent = asyncio.Event()

    async def fake_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
        async def _on_send(ws: _FakeSarvamWS, msg: dict[str, Any]) -> None:
            if msg["event"] == "audio_input":
                audio_sent.set()

        ws = _FakeSarvamWS(on_send=_on_send)
        created_sockets.append(ws)
        return ws

    settings = _make_settings(
        stt_provider="sarvam",
        stt_mode="streaming",
        sarvam_api_key="srv-mock-secret-key",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=fake_connect)
        sid = client.post("/api/v1/sessions").json()["session_id"]
        with client.websocket_connect(
            f"/api/v1/sessions/{sid}/stream",
            headers={"Origin": "http://localhost:5173"},
        ) as ws:
            ws.send_text(
                _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
            )
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_bytes(_pcm_frame(1))
            client.portal.call(asyncio.wait_for, audio_sent.wait(), 2.0)

            del_resp = client.delete(f"/api/v1/sessions/{sid}")
            assert del_resp.status_code == 200
            ended = ws.receive_json()
            assert ended["type"] == "session.ended"
            assert ended["payload"]["reason"] == "session_deleted"

            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == WS_CLOSE_NORMAL

        assert created_sockets[0].closed is True
        assert app.state.active_stream_registry.active_count == 0


def test_ws_disconnect_during_connect_and_streaming_cleans_up() -> None:
    connect_started = asyncio.Event()
    created_sockets: list[_FakeSarvamWS] = []

    async def blocking_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
        connect_started.set()
        await asyncio.Event().wait()  # Never resolves unless cancelled

    settings = _make_settings(
        stt_provider="sarvam",
        stt_mode="streaming",
        sarvam_api_key="srv-mock-secret-key",
        sarvam_stt_connect_timeout_seconds=10.0,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=blocking_connect)
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            # 1. Disconnect while provider WebSocket connect is blocked
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
                )
                assert ws.receive_json()["type"] == "session.ready"
                ws.send_bytes(_pcm_frame(1))
                client.portal.call(asyncio.wait_for, connect_started.wait(), 2.0)

            assert app.state.active_stream_registry.active_count == 0

            # 2. Disconnect mid-streaming closes provider socket deterministically
            audio_sent = asyncio.Event()

            async def live_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
                async def _on_send(ws: _FakeSarvamWS, msg: dict[str, Any]) -> None:
                    if msg["event"] == "audio_input":
                        audio_sent.set()

                ws_obj = _FakeSarvamWS(on_send=_on_send)
                created_sockets.append(ws_obj)
                return ws_obj

            _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=live_connect)
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws2:
                ws2.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
                )
                assert ws2.receive_json()["type"] == "session.ready"
                ws2.send_bytes(_pcm_frame(1))
                client.portal.call(asyncio.wait_for, audio_sent.wait(), 2.0)

            assert created_sockets and created_sockets[0].closed is True
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_provider_timeout_network_error_malformed_and_duplicate_final() -> None:
    handoffs: list[STTTranscriptHandoff] = []
    settings = _make_settings(
        stt_provider="sarvam",
        stt_mode="streaming",
        sarvam_api_key="srv-mock-secret-key",
        sarvam_stt_connect_timeout_seconds=0.1,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        async def _capture(h: STTTranscriptHandoff) -> None:
            handoffs.append(h)

        app.state.streaming_session_manager._on_final_transcript = _capture
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            # 1. Connect timeout emits recoverable session.error
            async def timeout_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
                await asyncio.sleep(1.0)

            _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=timeout_connect)
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
                )
                assert ws.receive_json()["type"] == "session.ready"
                ws.send_bytes(_pcm_frame(1))
                err = ws.receive_json()
                assert err["type"] == "session.error"
                assert err["payload"]["code"] == "stt_connect_timeout"

            # 2. Network failure emits recoverable session.error
            async def broken_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
                raise ConnectionError("boom")

            _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=broken_connect)
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
                )
                assert ws.receive_json()["type"] == "session.ready"
                ws.send_bytes(_pcm_frame(1))
                err = ws.receive_json()
                assert err["type"] == "session.error"
                assert err["payload"]["code"] == "stt_network_error"

            # 3. Malformed JSON + duplicate final transcript -> error emitted, only 1 final & 1 handoff
            async def flaky_connect(url: str, *, additional_headers: dict[str, str], open_timeout: float):
                async def _on_send(ws: _FakeSarvamWS, msg: dict[str, Any]) -> None:
                    if msg["event"] == "speech_end":
                        await ws.push("{not-valid-json")
                        await ws.push(
                            {"event": "transcript.final", "text": "Refund status", "utterance_idx": 0}
                        )
                        await ws.push(
                            {"event": "transcript.final", "text": "Refund status DUP", "utterance_idx": 1}
                        )
                        await ws.push({"event": "session.end", "audio_duration_s": 0.5})

                return _FakeSarvamWS(on_send=_on_send)

            _wire_router(app, settings, groq_svc=_StubBatchGroqService(), ws_factory=flaky_connect)
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "sarvam", "stt_mode": "streaming"}, seq=1)
                )
                assert ws.receive_json()["type"] == "session.ready"
                ws.send_bytes(_pcm_frame(1))
                ws.send_text(_ctrl(sid, "audio.input.end", {"reason": "manual_stop"}, seq=2))
                err_bad = ws.receive_json()
                assert err_bad["type"] == "session.error"
                assert err_bad["payload"]["code"] == "stt_invalid_response"
                final = ws.receive_json()
                assert final["type"] == "transcript.final"
                assert final["payload"]["text"] == "Refund status"
                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 5}, seq=3))
                assert ws.receive_json()["type"] == "pong"

            assert len(handoffs) == 1
            assert handoffs[0].text == "Refund status"
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_bounded_uplink_queue_overflow_preserves_eos() -> None:
    groq_svc = _StubBatchGroqService()
    settings = _make_settings(
        stt_provider="groq",
        stt_mode="batch",
        groq_api_key="gsk-mock-valid-key-0001",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        _wire_router(app, settings, groq_svc=groq_svc)
        app.state.streaming_session_manager._uplink_queue_size = 3
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(
                    _ctrl(sid, "session.start", {"stt_provider": "groq", "stt_mode": "batch"}, seq=1)
                )
                assert ws.receive_json()["type"] == "session.ready"

                # Burst 12 frames with EOS on last frame over queue maxsize=3
                for seq in range(1, 12):
                    ws.send_bytes(_pcm_frame(seq, samples=160))
                ws.send_bytes(_pcm_frame(12, samples=160, flags=FLAG_EOS))

                final = ws.receive_json()
                assert final["type"] == "transcript.final"
                assert final["payload"]["text"] == "Where is my order ORD-1002?"
                assert len(groq_svc.calls) == 1

            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")
