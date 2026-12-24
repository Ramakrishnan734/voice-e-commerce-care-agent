"""Integration tests for WS /api/v1/sessions/{session_id}/stream with real Redis & Postgres."""

from datetime import datetime, timedelta, timezone
import struct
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
from app.services.streaming.lifecycle import ActiveStreamRegistry
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_16K,
    FRAME_UPLINK,
    HEADER_FORMAT,
    MAX_BINARY_PAYLOAD_BYTES,
    WS_CLOSE_CONCURRENCY_LIMIT,
    WS_CLOSE_MESSAGE_TOO_BIG,
    WS_CLOSE_NORMAL,
    WS_CLOSE_ORIGIN_FORBIDDEN,
    WS_CLOSE_POLICY_VIOLATION,
    WS_CLOSE_SESSION_NOT_FOUND,
    build_json_envelope,
    pack_binary_frame,
)
from app.services.stt import STTService
from app.services.tts import TTSService


class _StubSTT(STTService):
    provider_name = "stub"

    async def transcribe(self, audio_bytes: bytes, filename: str = "a.webm", content_type=None) -> STTResult:
        return STTResult(text="Where is my order ORD-1002?", is_valid=True, latency_ms=5.0)


class _StubTTS(TTSService):
    provider_name = "stub"

    async def synthesize(self, text: str) -> TTSResult:
        return TTSResult(audio_bytes=b"ID3\x04\x00ws-test", audio_mime_type="audio/mpeg", tts_fallback=False, latency_ms=3.0)


def _make_settings(**overrides) -> Settings:
    return Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"ws-test-secret-{uuid4().hex}-padding-0000",
        cors_origins="http://localhost:5173,http://127.0.0.1:5173",
        **overrides,
    )


def _ctrl(session_id: str, event_type: str, payload: dict, seq: int = 1) -> str:
    return build_json_envelope(
        event_type=event_type,
        session_id=session_id,
        seq=seq,
        ts_ms=100,
        payload=payload,
    )


def _pcm_frame(seq: int, samples: int = 512) -> bytes:
    return pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        generation_id=0,
        seq=seq,
        ts_ms=seq * 32,
        payload=b"\x01\x00" * samples,
    )


def test_ws_full_lifecycle_audio_uplink_ping_pong_cancel_and_cleanup() -> None:
    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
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
                            "response_mode": "llm_stream",
                            "audio": {"sample_rate": 16000, "channels": 1, "encoding": "pcm_s16le", "frame_ms": 32},
                        },
                        seq=1,
                    )
                )
                ready = ws.receive_json()
                assert ready["v"] == 2
                assert ready["type"] == "session.ready"
                assert ready["payload"]["state_version"] == 0
                assert ready["payload"]["stt_streaming"] is False
                assert ready["payload"]["tts_streaming"] is False
                assert ready["payload"]["vad_enabled"] is False

                # Send valid PCM16 uplink frames (with sequence gap + duplicate)
                ws.send_bytes(_pcm_frame(1))
                ws.send_bytes(_pcm_frame(3))  # gap of 1
                ws.send_bytes(_pcm_frame(2))  # late/duplicate

                # Ping/pong keepalive
                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 777}, seq=2))
                pong = ws.receive_json()
                assert pong["type"] == "pong"
                assert pong["payload"]["client_ts_ms"] == 777

                # Explicit cancel bumps active generation fence
                ws.send_text(_ctrl(sid, "response.cancel", {"reason": "user_stop"}, seq=3))
                interrupted = ws.receive_json()
                assert interrupted["type"] == "response.interrupted"
                assert interrupted["payload"]["active_generation_id"] == 1
                assert interrupted["payload"]["reason"] == "user_stop"

                # Graceful end (client exits immediately after session.ended)
                ws.send_text(_ctrl(sid, "session.end", {"reason": "user_hangup"}, seq=4))
                ended = ws.receive_json()
                assert ended["type"] == "session.ended"

            assert app.state.active_stream_registry.active_count == 0

            # Second graceful end: verify server-initiated close frame (1000) and cleanup
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws2:
                ws2.send_text(_ctrl(sid, "session.end", {"reason": "user_hangup"}, seq=1))
                ended2 = ws2.receive_json()
                assert ended2["type"] == "session.ended"
                with pytest.raises(WebSocketDisconnect) as exc_end:
                    ws2.receive_json()
                assert exc_end.value.code == WS_CLOSE_NORMAL

            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_origin_missing_session_and_concurrency_cap_rejection() -> None:
    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
        sid1 = client.post("/api/v1/sessions").json()["session_id"]
        sid2 = client.post("/api/v1/sessions").json()["session_id"]
        try:
            # 1. Invalid Origin -> 4003
            with pytest.raises(WebSocketDisconnect) as exc_origin:
                with client.websocket_connect(
                    f"/api/v1/sessions/{sid1}/stream",
                    headers={"Origin": "https://evil.example"},
                ):
                    pass
            assert exc_origin.value.code == WS_CLOSE_ORIGIN_FORBIDDEN

            # 2. Missing Redis session -> 4004
            with pytest.raises(WebSocketDisconnect) as exc_missing:
                with client.websocket_connect(
                    f"/api/v1/sessions/does-not-exist-{uuid4().hex}/stream",
                    headers={"Origin": "http://localhost:5173"},
                ):
                    pass
            assert exc_missing.value.code == WS_CLOSE_SESSION_NOT_FOUND

            # 3. Duplicate connection on same session -> 4029
            with client.websocket_connect(
                f"/api/v1/sessions/{sid1}/stream",
                headers={"Origin": "http://localhost:5173"},
            ):
                with pytest.raises(WebSocketDisconnect) as exc_dup:
                    with client.websocket_connect(
                        f"/api/v1/sessions/{sid1}/stream",
                        headers={"Origin": "http://localhost:5173"},
                    ):
                        pass
                assert exc_dup.value.code == WS_CLOSE_CONCURRENCY_LIMIT

            assert app.state.active_stream_registry.active_count == 0

            # 4. Global concurrency cap = 1 -> second distinct session rejected with 4029
            app.state.active_stream_registry = ActiveStreamRegistry(max_concurrent_sessions=1)
            app.state.streaming_session_manager._registry = app.state.active_stream_registry
            with client.websocket_connect(
                f"/api/v1/sessions/{sid1}/stream",
                headers={"Origin": "http://localhost:5173"},
            ):
                with pytest.raises(WebSocketDisconnect) as exc_cap:
                    with client.websocket_connect(
                        f"/api/v1/sessions/{sid2}/stream",
                        headers={"Origin": "http://localhost:5173"},
                    ):
                        pass
                assert exc_cap.value.code == WS_CLOSE_CONCURRENCY_LIMIT

            # Reconnect succeeds once slot freed
            with client.websocket_connect(
                f"/api/v1/sessions/{sid2}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws2:
                ws2.send_text(_ctrl(sid2, "ping", {"client_ts_ms": 1}))
                assert ws2.receive_json()["type"] == "pong"
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid1}")
            client.delete(f"/api/v1/sessions/{sid2}")


def test_ws_malformed_unsupported_version_and_oversized_frames() -> None:
    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            # Malformed (odd PCM) stays open with recoverable error
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                odd = struct.pack(HEADER_FORMAT, 0x02, FRAME_UPLINK, CODEC_PCM_S16LE_16K, 0, 0, 1, 0) + b"\x01\x02\x03"
                ws.send_bytes(odd)
                err = ws.receive_json()
                assert err["type"] == "session.error"
                assert err["payload"]["code"] == "misaligned_pcm_payload"
                assert err["payload"]["recoverable"] is True

                # Still alive for ping/pong
                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 9}))
                assert ws.receive_json()["type"] == "pong"

                # Unsupported version closes with 1008
                bad_ver = struct.pack(HEADER_FORMAT, 0x01, FRAME_UPLINK, CODEC_PCM_S16LE_16K, 0, 0, 1, 0) + b"\x00\x00"
                ws.send_bytes(bad_ver)
                err_ver = ws.receive_json()
                assert err_ver["payload"]["code"] == "unsupported_version"
                with pytest.raises(WebSocketDisconnect) as exc_ver:
                    ws.receive_json()
                assert exc_ver.value.code == WS_CLOSE_POLICY_VIOLATION

            # Oversized binary frame (> 64 KiB) closes with 1009
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                oversized = (
                    struct.pack(HEADER_FORMAT, 0x02, FRAME_UPLINK, CODEC_PCM_S16LE_16K, 0, 0, 1, 0)
                    + b"\x00" * (MAX_BINARY_PAYLOAD_BYTES + 2)
                )
                ws.send_bytes(oversized)
                err_big = ws.receive_json()
                assert err_big["payload"]["code"] == "payload_too_large"
                with pytest.raises(WebSocketDisconnect) as exc_big:
                    ws.receive_json()
                assert exc_big.value.code == WS_CLOSE_MESSAGE_TOO_BIG

            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_concurrent_typed_otp_cancels_stream_and_rest_voice_coexists() -> None:
    settings = _make_settings()
    app = create_app(settings=settings)
    with TestClient(app) as client:
        app.state.stt_service = _StubSTT()
        app.state.tts_service = _StubTTS()
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            # Seed an active OTP challenge in Redis on the portal loop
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
                ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}))
                ready = ws.receive_json()
                assert ready["type"] == "session.ready"
                assert ready["payload"]["state_version"] == 1

                # Submit typed OTP while WS is connected -> NO 409, cancels WS generation
                otp_resp = client.post(
                    f"/api/v1/sessions/{sid}/auth/otp/verify",
                    json={"otp": "042918"},
                )
                assert otp_resp.status_code == 200
                assert otp_resp.json()["status"] == "success"

                interrupted = ws.receive_json()
                assert interrupted["type"] == "response.interrupted"
                assert interrupted["payload"]["reason"] == "otp_submitted"
                assert interrupted["payload"]["active_generation_id"] == 1

            # REST /voice endpoint still works identically alongside WS
            voice_resp = client.post(
                f"/api/v1/sessions/{sid}/voice",
                files={"audio": ("clip.webm", b"RIFF" + b"\x00" * 2048, "audio/webm")},
            )
            assert voice_resp.status_code == 200
            assert voice_resp.json()["session_id"] == sid
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_session_delete_closes_active_stream_and_frees_slot() -> None:
    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
        sid = client.post("/api/v1/sessions").json()["session_id"]
        with client.websocket_connect(
            f"/api/v1/sessions/{sid}/stream",
            headers={"Origin": "http://localhost:5173"},
        ) as ws:
            ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}))
            ready = ws.receive_json()
            assert ready["type"] == "session.ready"

            del_resp = client.delete(f"/api/v1/sessions/{sid}")
            assert del_resp.status_code == 200
            assert del_resp.json()["deleted"] is True

            ended = ws.receive_json()
            assert ended["type"] == "session.ended"
            assert ended["payload"]["reason"] == "session_deleted"

            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == WS_CLOSE_NORMAL

        assert app.state.active_stream_registry.active_count == 0
