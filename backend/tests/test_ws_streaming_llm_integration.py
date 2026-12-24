"""Gate 2E WebSocket integration tests for M23 grounded LLM token streaming.

Uses real FastAPI + Redis + PostgreSQL with mocked STT, IntentClassifier, and
StreamingLLMProvider (`MockResponseStreamer`). Zero live external provider calls.
"""

import asyncio
import json
import time
from typing import Any, Optional
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from app.contracts.agent_contracts import (
    AgentInput,
    AgentOutput,
    BaseSubAgent,
    ExtractedEntities,
)
from app.contracts.session_contracts import SessionState
from app.contracts.stt_contracts import STTResult
from app.contracts.voice_contracts import TTSResult
from app.core.config import Settings
from app.db.seed import seed_database
from app.main import create_app
from app.orchestrator import IntentClassification, IntentClassifier
from app.services.streaming.llm import MockResponseStreamer, StreamingResponseCoordinator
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
from app.services.tts import TTSService


class _FakeSarvamWS:
    def __init__(self) -> None:
        self.sent_json: list[dict[str, Any]] = []
        self.closed = False
        self._incoming: asyncio.Queue[Any] = asyncio.Queue()

    async def push(self, item: Any) -> None:
        await self._incoming.put(item)

    async def send(self, data: str) -> None:
        self.sent_json.append(json.loads(data))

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
    def __init__(self, results: list[STTResult]) -> None:
        self._api_key = "gsk-mock-valid-key-0001"
        self._results = list(results)
        self.call_count = 0

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "utterance.wav",
        content_type: Optional[str] = "audio/wav",
    ) -> STTResult:
        idx = min(self.call_count, len(self._results) - 1)
        self.call_count += 1
        return self._results[idx]


class _StubTTS(TTSService):
    provider_name = "stub"

    async def synthesize(self, text: str) -> TTSResult:
        return TTSResult(
            audio_bytes=b"ID3\x04\x00m23-ws",
            audio_mime_type="audio/mpeg",
            tts_fallback=False,
            latency_ms=1.0,
        )


class _QueueClassifier(IntentClassifier):
    def __init__(self, items: list[IntentClassification], *, delay_seconds: float = 0.0) -> None:
        self._items = list(items)
        self._delay_seconds = delay_seconds
        self.calls: list[str] = []

    async def classify(self, transcript: str, session_state: SessionState) -> IntentClassification:
        self.calls.append(transcript)
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        idx = min(len(self.calls) - 1, len(self._items) - 1)
        return self._items[idx]


class _DeterministicReadAgent(BaseSubAgent):
    def __init__(
        self,
        agent_name: str,
        action_performed: str,
        response_text: str,
        structured_data: dict[str, Any],
    ) -> None:
        self.agent_name = agent_name
        self._action_performed = action_performed
        self._response_text = response_text
        self._structured_data = structured_data

    async def execute(self, request: AgentInput) -> AgentOutput:
        return AgentOutput(
            agent_name=self.agent_name,
            action_performed=self._action_performed,
            status="success",
            customer_response=self._response_text,
            structured_data=self._structured_data,
        )


def _settings(**overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "_env_file": None,
        "app_env": "test",
        "otp_delivery_provider": "mock",
        "otp_secret_key": f"m23-ws-secret-{uuid4().hex}-padding-0000",
        "cors_origins": "http://localhost:5173,http://127.0.0.1:5173",
        "enable_live_provider_tests": False,
        "stt_provider": "groq",
        "stt_mode": "batch",
        "groq_api_key": "gsk-mock-valid-key-0001",
        "streaming_llm_enabled": True,
    }
    params.update(overrides)
    return Settings(**params)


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
        payload=b"\x02\x00" * samples,
        flags=flags,
    )


def _recv_until(ws: Any, predicate: Any, *, max_frames: int = 30) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for _ in range(max_frames):
        msg = ws.receive_json()
        frames.append(msg)
        if predicate(msg):
            return frames
    raise AssertionError(f"Condition not met after {max_frames} frames: {[f['type'] for f in frames]}")


def _wire_app(
    app: Any,
    settings: Settings,
    *,
    stt_results: Optional[list[STTResult]] = None,
    classifier: Optional[IntentClassifier] = None,
    llm_provider: Optional[MockResponseStreamer] = None,
    sarvam_ws: Optional[_FakeSarvamWS] = None,
) -> tuple[MockResponseStreamer, Any]:
    if sarvam_ws is not None:
        async def _ws_factory(*_args: Any, **_kwargs: Any):
            return sarvam_ws

        router = create_stt_provider_router(
            settings,
            groq_stt_service=_StubBatchGroqService(stt_results or [STTResult(text="hi", is_valid=True, latency_ms=1.0)]),
            sarvam_ws_connect_factory=_ws_factory,
        )
    else:
        router = create_stt_provider_router(
            settings,
            groq_stt_service=_StubBatchGroqService(stt_results or [STTResult(text="hi", is_valid=True, latency_ms=1.0)]),
        )
    app.state.stt_router = router
    app.state.streaming_session_manager._stt_router = router
    app.state.tts_service = _StubTTS()
    if classifier is not None:
        app.state.orchestrator._classifier = classifier
        app.state.orchestrator._nodes._classifier = classifier
    provider = llm_provider or MockResponseStreamer(tokens=["Order ", "ORD-1001 ", "is shipped."])
    coord = StreamingResponseCoordinator(
        orchestrator=app.state.orchestrator,
        llm_provider=provider,
        settings=settings,
    )
    app.state.llm_streamer = provider
    app.state.response_coordinator = coord
    app.state.streaming_session_manager._response_coordinator = coord
    return provider, coord


def test_default_disabled_opt_in_preserves_m20_m22_behavior() -> None:
    cfg = _settings(streaming_llm_enabled=False)
    app = create_app(cfg)
    with TestClient(app) as client:
        assert app.state.llm_streamer is None
        assert app.state.response_coordinator is None
        _wire_router_only = create_stt_provider_router(
            cfg,
            groq_stt_service=_StubBatchGroqService(
                [STTResult(text="Track ORD-1001", is_valid=True, latency_ms=2.0)]
            ),
        )
        app.state.stt_router = _wire_router_only
        app.state.streaming_session_manager._stt_router = _wire_router_only
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(f"/api/v1/sessions/{sid}/stream") as ws:
                ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}, seq=1))
                ready = ws.receive_json()
                assert ready["type"] == "session.ready"
                assert ready["payload"]["llm_streaming"] is False
                assert ready["payload"]["llm_model"] is None

                ws.send_bytes(_pcm_frame(seq=1, samples=512))
                ws.send_bytes(_pcm_frame(seq=2, samples=0, flags=FLAG_EOS))
                final_ev = ws.receive_json()
                assert final_ev["type"] == "transcript.final"

                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 1}, seq=2))
                nxt = ws.receive_json()
                assert nxt["type"] == "pong"  # No turn.agent_result or llm.* emitted!
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_multi_turn_tier2_order_and_tier1_deterministic_flows() -> None:
    cfg = _settings()
    app = create_app(cfg)
    clf = _QueueClassifier(
        [
            IntentClassification(
                intent="order",
                sub_action="track",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            ),
            IntentClassification(
                intent="order",
                sub_action="cancel",
                confidence=0.95,
                entities=ExtractedEntities(order_id="ORD-1001"),
            ),
            IntentClassification(
                intent="goodbye",
                confidence=0.99,
            ),
        ]
    )
    stt_results = [
        STTResult(text="Where is order ORD-1001?", is_valid=True, language="en", latency_ms=5.0),
        STTResult(text="Cancel order ORD-1001", is_valid=True, language="en", latency_ms=5.0),
        STTResult(text="Bye thank you", is_valid=True, language="en", latency_ms=5.0),
    ]
    with TestClient(app) as client:
        provider, _ = _wire_app(app, cfg, stt_results=stt_results, classifier=clf)
        app.state.orchestrator._agents["order"] = _DeterministicReadAgent(
            "order_agent",
            "track",
            "Order ORD-1001 for Headset is shipped.",
            {"order_id": "ORD-1001", "item_name": "Headset", "status": "shipped"},
        )
        sid = client.post("/api/v1/sessions").json()["session_id"]
        with client.websocket_connect(f"/api/v1/sessions/{sid}/stream") as ws:
            ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}, seq=1))
            ready = ws.receive_json()
            assert ready["payload"]["llm_streaming"] is True
            assert ready["payload"]["llm_model"] == "mock-llm"

            # Turn 1 — Tier 2 grounded streaming
            ws.send_bytes(_pcm_frame(seq=1, samples=512))
            ws.send_bytes(_pcm_frame(seq=2, samples=0, flags=FLAG_EOS))
            t1_frames = _recv_until(ws, lambda m: m["type"] == "llm.response_end")
            t1_types = [m["type"] for m in t1_frames]
            assert t1_types == [
                "transcript.final",
                "turn.agent_result",
                "llm.response_start",
                "llm.token",
                "llm.token",
                "llm.token",
                "llm.response_end",
            ]
            assert t1_frames[1]["response_id"] == "resp-001"
            assert t1_frames[1]["payload"]["response_mode_effective"] == "llm_stream"
            tokens = [m for m in t1_frames if m["type"] == "llm.token"]
            assert [m["payload"]["index"] for m in tokens] == [0, 1, 2]
            assert t1_frames[-1]["payload"]["ttft_ms"] is not None
            assert t1_frames[-1]["payload"]["ttft_ms"] >= 0
            assert t1_frames[-1]["payload"]["grounded"] is True
            assert t1_frames[-1]["payload"]["fallback_used"] is False
            assert t1_frames[-1]["payload"]["full_text"] == "Order ORD-1001 is shipped."

            # Turn 2 — Tier 1 deterministic (cancel requires auth -> auth_required)
            # Also proves Turn 2 transcript.final is NOT dropped by Turn 1 gen advance (C-1)!
            ws.send_bytes(_pcm_frame(seq=3, samples=512))
            ws.send_bytes(_pcm_frame(seq=4, samples=0, flags=FLAG_EOS))
            t2_frames = _recv_until(ws, lambda m: m["type"] == "llm.response_end")
            assert [m["type"] for m in t2_frames] == [
                "transcript.final",
                "turn.agent_result",
                "llm.response_start",
                "llm.response_end",
            ]
            assert t2_frames[1]["response_id"] == "resp-002"
            assert t2_frames[1]["payload"]["response_mode_effective"] == "deterministic"
            assert t2_frames[2]["payload"]["mode"] == "deterministic"
            assert t2_frames[3]["payload"]["ttft_ms"] is None
            assert len(provider.calls) == 1  # Tier 1 never invoked LLM

            # Turn 3 — Goodbye delivers all 3 frames BEFORE session.ended + close 1000 (C-2)
            ws.send_bytes(_pcm_frame(seq=5, samples=512))
            ws.send_bytes(_pcm_frame(seq=6, samples=0, flags=FLAG_EOS))
            t3_frames = _recv_until(ws, lambda m: m["type"] == "session.ended")
            assert [m["type"] for m in t3_frames] == [
                "transcript.final",
                "turn.agent_result",
                "llm.response_start",
                "llm.response_end",
                "session.ended",
            ]
            assert t3_frames[1]["response_id"] == "resp-003"
            assert t3_frames[-1]["payload"]["reason"] == "goodbye"
            assert t3_frames[-1]["payload"]["total_turns"] == 3
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == WS_CLOSE_NORMAL


def test_ws_spoken_mobile_otp_uses_raw_text_while_wire_is_sanitized() -> None:
    cfg = _settings()
    asyncio.run(seed_database(cfg.database_url))
    app = create_app(cfg)
    clf = _QueueClassifier(
        [
            IntentClassification(
                intent="auth",
                sub_action="request_otp",
                confidence=0.98,
                entities=ExtractedEntities(mobile_number=None),  # Force AuthAgent to extract from raw_text!
            )
        ]
    )
    stt_results = [
        STTResult(text="My number is 9876543210", is_valid=True, language="en", latency_ms=5.0)
    ]
    with TestClient(app) as client:
        provider, _ = _wire_app(app, cfg, stt_results=stt_results, classifier=clf)
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(f"/api/v1/sessions/{sid}/stream") as ws:
                ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}, seq=1))
                ws.receive_json()

                ws.send_bytes(_pcm_frame(seq=1, samples=512))
                ws.send_bytes(_pcm_frame(seq=2, samples=0, flags=FLAG_EOS))
                frames = _recv_until(ws, lambda m: m["type"] == "llm.response_end")
                assert frames[0]["type"] == "transcript.final"
                # Wire transcript MUST stay sanitized!
                assert "9876543210" not in frames[0]["payload"]["text"]
                assert "******3210" in frames[0]["payload"]["text"]
                # Orchestrator received internal raw_text -> AuthAgent transitioned to otp_pending!
                assert frames[1]["type"] == "turn.agent_result"
                assert frames[1]["payload"]["status"] == "otp_required"
                assert frames[1]["payload"]["response_mode_effective"] == "deterministic"
                assert len(provider.calls) == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_tier2_mid_stream_fallback_and_unclear_audio() -> None:
    cfg = _settings()
    app = create_app(cfg)
    clf = _QueueClassifier(
        [
            IntentClassification(intent="order", sub_action="track", confidence=0.95, entities=ExtractedEntities(order_id="ORD-1001")),
            IntentClassification(intent="order", sub_action="track", confidence=0.95, entities=ExtractedEntities(order_id="ORD-1001")),
        ]
    )
    stt_results = [
        STTResult(text="Where is ORD-1001?", is_valid=True, latency_ms=2.0),
        STTResult(text="Check ORD-1001", is_valid=True, latency_ms=2.0),
        STTResult(text="", is_valid=False, failure_reason="empty_transcript", latency_ms=1.0),
    ]
    with TestClient(app) as client:
        # Provider fails after 1 token
        failing = MockResponseStreamer(tokens=["Partial ", "drop"], fail_after_tokens=1, error_code="llm_rate_limited")
        _wire_app(app, cfg, stt_results=stt_results, classifier=clf, llm_provider=failing)
        app.state.orchestrator._agents["order"] = _DeterministicReadAgent(
            "order_agent",
            "track",
            "Authoritative order ORD-1001 summary.",
            {"order_id": "ORD-1001", "status": "shipped"},
        )
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(f"/api/v1/sessions/{sid}/stream") as ws:
                ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}, seq=1))
                ws.receive_json()

                # 1. Mid-stream provider error fallback
                ws.send_bytes(_pcm_frame(seq=1))
                ws.send_bytes(_pcm_frame(seq=2, samples=0, flags=FLAG_EOS))
                f1 = _recv_until(ws, lambda m: m["type"] == "llm.response_end")
                assert any(m["type"] == "llm.token" for m in f1)
                assert f1[-1]["payload"]["fallback_used"] is True
                assert f1[-1]["payload"]["fallback_reason"] == "llm_rate_limited"
                assert f1[-1]["payload"]["full_text"] == "Authoritative order ORD-1001 summary."

                # 2. Mid-stream sanitizer mutation-claim trip
                trip_provider = MockResponseStreamer(tokens=["I have ", "cancelled your order."])
                app.state.response_coordinator._llm_provider = trip_provider
                ws.send_bytes(_pcm_frame(seq=3))
                ws.send_bytes(_pcm_frame(seq=4, samples=0, flags=FLAG_EOS))
                f2 = _recv_until(ws, lambda m: m["type"] == "llm.response_end")
                assert f2[-1]["payload"]["fallback_used"] is True
                assert f2[-1]["payload"]["fallback_reason"] == "llm_guardrail_violation"
                assert f2[-1]["payload"]["full_text"] == "Authoritative order ORD-1001 summary."

                # 3. Invalid STT -> deterministic unclear_audio without orchestrator call
                calls_before = len(clf.calls)
                ws.send_bytes(_pcm_frame(seq=5))
                ws.send_bytes(_pcm_frame(seq=6, samples=0, flags=FLAG_EOS))
                f3 = _recv_until(ws, lambda m: m["type"] == "llm.response_end")
                assert f3[1]["payload"]["status"] == "unclear_audio"
                assert f3[1]["payload"]["agent"] == "stt_service"
                assert f3[3]["payload"]["ttft_ms"] is None
                assert len(clf.calls) == calls_before
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_cancel_overlapping_new_turn_session_end_and_no_task_leaks() -> None:
    cfg = _settings(stt_provider="sarvam", stt_mode="streaming", sarvam_api_key="sarvam-mock-key-0001")
    app = create_app(cfg)
    fake_ws = _FakeSarvamWS()
    clf = _QueueClassifier(
        [IntentClassification(intent="order", sub_action="track", confidence=0.95, entities=ExtractedEntities(order_id="ORD-1001"))]
    )
    slow_llm = MockResponseStreamer(tokens=["A ", "B ", "C ", "D ", "E "], chunk_delay_seconds=0.15)
    with TestClient(app) as client:
        _wire_app(app, cfg, classifier=clf, llm_provider=slow_llm, sarvam_ws=fake_ws)
        app.state.orchestrator._agents["order"] = _DeterministicReadAgent(
            "order_agent",
            "track",
            "Order ORD-1001 is shipped.",
            {"order_id": "ORD-1001", "status": "shipped"},
        )
        sid = client.post("/api/v1/sessions").json()["session_id"]
        with client.websocket_connect(f"/api/v1/sessions/{sid}/stream") as ws:
            ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}, seq=1))
            ws.receive_json()
            ws.send_bytes(_pcm_frame(seq=1))

            # Wait for stream handle
            stream = app.state.active_stream_registry._streams[sid]
            assert stream is not None

            ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 1}, seq=2))
            ws.receive_json()

            # Directly run handoff cancellation test through session manager handle inside TestClient portal
            assert client.portal is not None

            async def _push_final(text: str, idx: int) -> None:
                await fake_ws.push(
                    {"event": "transcript.final", "text": text, "utterance_idx": idx}
                )

            # 1. Start slow Turn 1 and cancel with response.cancel
            client.portal.call(_push_final, "Where is ORD-1001?", 0)
            frames = _recv_until(ws, lambda m: m["type"] == "llm.token")
            gen1 = frames[-1]["generation_id"]
            ws.send_text(_ctrl(sid, "response.cancel", {"target_generation_id": gen1, "reason": "user_stop"}, seq=3))
            interrupted_frames = _recv_until(ws, lambda m: m["type"] == "response.interrupted")
            assert interrupted_frames[-1]["payload"]["cancelled_generation_id"] == gen1
            assert interrupted_frames[-1]["payload"]["active_generation_id"] > gen1

            # 2. Overlapping new_turn cancels prior response atomically without resetting STT
            handoff1 = STTTranscriptHandoff(
                session_id=sid, turn_id="turn-090", generation_id=gen1 + 1,
                provider="sarvam", mode="streaming", text="Where is ORD-1001?",
                is_valid=True, language="en", duration_seconds=0.5, stt_ms=5.0,
            )
            handoff2 = STTTranscriptHandoff(
                session_id=sid, turn_id="turn-091", generation_id=gen1 + 1,
                provider="sarvam", mode="streaming", text="Where is ORD-1001?",
                is_valid=True, language="en", duration_seconds=0.5, stt_ms=5.0,
            )

            async def _dispatch_overlap() -> None:
                stream._dispatch_response_handoff(handoff1)
                await asyncio.sleep(0.05)
                stream._dispatch_response_handoff(handoff2)

            client.portal.call(_dispatch_overlap)
            ov_frames = _recv_until(
                ws,
                lambda m: m["type"] == "response.interrupted" and m["payload"]["reason"] == "new_turn",
            )
            assert ov_frames[-1]["payload"]["reason"] == "new_turn"

            # 3. session.end cancels active token & purges queued fenced tokens (H-7)
            ws.send_text(_ctrl(sid, "session.end", {"reason": "user_hangup"}, seq=4))
            end_frames = _recv_until(ws, lambda m: m["type"] == "session.ended")
            assert end_frames[-1]["type"] == "session.ended"
            # Verify no llm.token follows session.ended
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()

        # Verify zero leaked tasks after disconnect
        deadline = time.monotonic() + 1.0
        while stream.live_task_count > 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert stream.live_task_count == 0
        assert stream.active_token is None
        client.delete(f"/api/v1/sessions/{sid}")


def test_ws_rest_otp_verify_cancels_active_response_and_delete_closes() -> None:
    cfg = _settings()
    app = create_app(cfg)
    clf = _QueueClassifier(
        [IntentClassification(intent="order", sub_action="track", confidence=0.95, entities=ExtractedEntities(order_id="ORD-1001"))]
    )
    slow_llm = MockResponseStreamer(tokens=["One ", "Two ", "Three ", "Four "], chunk_delay_seconds=0.2)
    with TestClient(app) as client:
        _wire_app(app, cfg, classifier=clf, llm_provider=slow_llm)
        app.state.orchestrator._agents["order"] = _DeterministicReadAgent(
            "order_agent",
            "track",
            "Order ORD-1001 is shipped.",
            {"order_id": "ORD-1001", "status": "shipped"},
        )
        sid = client.post("/api/v1/sessions").json()["session_id"]
        with client.websocket_connect(f"/api/v1/sessions/{sid}/stream") as ws:
            ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}, seq=1))
            ws.receive_json()

            ws.send_bytes(_pcm_frame(seq=1))
            ws.send_bytes(_pcm_frame(seq=2, samples=0, flags=FLAG_EOS))
            _recv_until(ws, lambda m: m["type"] == "llm.token")

            # REST OTP verify cancels active WS response with reason="otp_submitted"
            otp_resp = client.post(f"/api/v1/sessions/{sid}/auth/otp/verify", json={"otp": "123456"})
            assert otp_resp.status_code == 200
            frames = _recv_until(ws, lambda m: m["type"] == "response.interrupted")
            assert frames[-1]["payload"]["reason"] == "otp_submitted"

            # DELETE session closes WS cleanly
            del_resp = client.delete(f"/api/v1/sessions/{sid}")
            assert del_resp.status_code in (200, 204)
            end_frames = _recv_until(ws, lambda m: m["type"] == "session.ended")
            assert end_frames[-1]["type"] == "session.ended"
