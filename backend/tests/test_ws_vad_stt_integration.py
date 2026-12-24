"""Integration tests for WebSocket PCM16 -> local VAD/endpointing -> M21 STT router.

Uses deterministic MockVADEngine (plus 1 real local SileroONNXVADEngine smoke test) with
mocked STT transports and real Redis/PostgreSQL. Zero live external provider calls.
"""

import asyncio
import struct
from typing import Any, Optional
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from app.contracts.stt_contracts import STTResult
from app.core.config import Settings
from app.main import create_app
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_16K,
    FLAG_EOS,
    FRAME_UPLINK,
    WS_CLOSE_NORMAL,
    build_json_envelope,
    pack_binary_frame,
)
from app.services.streaming.stt.base import (
    STTSessionConfig,
    StreamingSTTProvider,
    StreamingSTTSession,
)
from app.services.streaming.stt.events import (
    AudioFormatSpec,
    STTCapabilities,
    STTFinalTranscriptEvent,
    STTSessionEndedEvent,
    STTSessionStartedEvent,
    STTStreamEvent,
    STTTranscriptHandoff,
)
from app.services.streaming.stt.router import STTProviderRouter
from app.services.streaming.vad import (
    EndpointingConfig,
    MockVADEngine,
    SILERO_VAD_V6_3_SHA256,
    SileroONNXVADEngine,
    resolve_vad_model_path,
)

_MODEL_PATH = resolve_vad_model_path("backend/models/silero_vad.onnx")


class _RecordingSTTSession(StreamingSTTSession):
    def __init__(
        self,
        config: STTSessionConfig,
        capabilities: STTCapabilities,
        *,
        cancel_token: Any = None,
        fail_on_send: bool = False,
        fail_on_start: bool = False,
        final_delay_s: float = 0.0,
    ) -> None:
        self.config = config
        self._capabilities = capabilities
        self._cancel_token = cancel_token
        self._fail_on_send = fail_on_send
        self._fail_on_start = fail_on_start
        self._final_delay_s = final_delay_s
        self.started = False
        self.closed = False
        self.cancelled = False
        self.audio_chunks: list[bytes] = []
        self.eos_count = 0
        self._events: asyncio.Queue[object] = asyncio.Queue()
        self._final_task: Optional[asyncio.Task[None]] = None
        self._sentinel = object()
        if cancel_token is not None:
            cancel_token.register_cleanup(self.cancel)

    @property
    def capabilities(self) -> STTCapabilities:
        return self._capabilities

    @property
    def is_closed(self) -> bool:
        return self.closed or self.cancelled

    async def start(self) -> None:
        if self._fail_on_start:
            raise RuntimeError("synthetic stt start error")
        self.started = True
        self._events.put_nowait(
            STTSessionStartedEvent(provider="rec", model="mock", mode="streaming")
        )

    async def send_audio(self, pcm_bytes: bytes, *, is_eos: bool = False) -> None:
        if self._fail_on_send:
            raise RuntimeError("synthetic stt send error")
        if pcm_bytes:
            self.audio_chunks.append(pcm_bytes)
        if is_eos:
            self.eos_count += 1
            await self.finish_input()

    async def _emit_final_after_delay(self) -> None:
        try:
            if self._final_delay_s > 0:
                await asyncio.sleep(self._final_delay_s)
            if not self.cancelled:
                self._events.put_nowait(
                    STTFinalTranscriptEvent(
                        text=f"utterance {self.config.turn_id}",
                        provider="rec",
                        is_valid=True,
                        stt_ms=5.0,
                        language="en",
                    )
                )
                self._events.put_nowait(STTSessionEndedEvent(provider="rec", reason="completed"))
                self._events.put_nowait(self._sentinel)
        except asyncio.CancelledError:
            pass

    async def finish_input(self) -> None:
        if not self.cancelled:
            if self._final_delay_s > 0:
                self._final_task = asyncio.create_task(self._emit_final_after_delay())
            else:
                await self._emit_final_after_delay()

    async def events(self):
        while True:
            item = await self._events.get()
            if item is self._sentinel or self.cancelled:
                return
            yield item  # type: ignore[misc]

    async def cancel(self, reason: str = "cancelled") -> None:
        if self.cancelled:
            return
        self.cancelled = True
        if self._final_task is not None and not self._final_task.done():
            self._final_task.cancel()
        self._events.put_nowait(self._sentinel)
        await self.close()

    async def close(self) -> None:
        self.closed = True
        self._events.put_nowait(self._sentinel)


class _RecordingSTTProvider(StreamingSTTProvider):
    provider_name = "rec"

    def __init__(
        self,
        *,
        fail_first_send: bool = False,
        fail_first_start: bool = False,
        first_final_delay_s: float = 0.0,
    ) -> None:
        self.sessions: list[_RecordingSTTSession] = []
        self._fail_first_send = fail_first_send
        self._fail_first_start = fail_first_start
        self._first_final_delay_s = first_final_delay_s
        self._caps = STTCapabilities(
            provider_name="rec",
            model_name="mock",
            tier="streaming",
            supports_streaming_input=True,
            supports_partial_transcripts=True,
            supports_final_transcript=True,
            supports_cancellation=True,
            supports_language_detection=True,
            supported_audio_formats=(AudioFormatSpec(encoding="pcm_s16le", sample_rate=16000),),
            supported_languages=("en",),
            requires_endpoint_signal=True,
        )

    @property
    def capabilities(self) -> STTCapabilities:
        return self._caps

    def is_configured(self) -> bool:
        return True

    def create_session(self, config: STTSessionConfig, *, cancel_token: Any = None) -> StreamingSTTSession:
        idx = len(self.sessions)
        sess = _RecordingSTTSession(
            config,
            self._caps,
            cancel_token=cancel_token,
            fail_on_send=self._fail_first_send and idx == 0,
            fail_on_start=self._fail_first_start and idx == 0,
            final_delay_s=self._first_final_delay_s if idx == 0 else 0.0,
        )
        self.sessions.append(sess)
        return sess


def _make_settings(**overrides: Any) -> Settings:
    return Settings(
        app_env="test",
        otp_delivery_provider="mock",
        otp_secret_key=f"ws-vad-secret-{uuid4().hex}-padding-0000",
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


def _pcm_frame(seq: int, val: int, samples: int = 512, *, flags: int = 0) -> bytes:
    return pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        generation_id=0,
        seq=seq,
        ts_ms=seq * 32,
        payload=struct.pack(f"<{samples}h", *([val] * samples)),
        flags=flags,
    )


def _attach_test_stack(
    app: Any,
    provider: StreamingSTTProvider,
    vad_engine: Any,
    vad_config: EndpointingConfig,
    handoffs: Optional[list[STTTranscriptHandoff]] = None,
) -> None:
    router = STTProviderRouter(
        providers={"rec": provider},
        default_provider="rec",
        default_mode="streaming",
    )
    mgr = app.state.streaming_session_manager
    mgr._stt_router = router
    mgr._vad_engine = vad_engine
    mgr._vad_config = vad_config
    if handoffs is not None:
        async def _capture(h: STTTranscriptHandoff) -> None:
            handoffs.append(h)
        mgr._on_final_transcript = _capture


def test_ws_vad_silence_never_starts_stt_and_speech_flushes_preroll_multi_turn() -> None:
    # Two utterances back-to-back in one WS session:
    # Turn 1: 3 silence (preroll keeps last 2) + 4 speech + 4 silence (endpoint)
    # Turn 2: 2 silence + 4 speech + 4 silence (endpoint)
    vad_cfg = EndpointingConfig(
        speech_threshold=0.5,
        neg_threshold=0.35,
        min_speech_ms=64,     # 2 frames
        min_silence_ms=128,   # 4 frames
        min_utterance_ms=96,  # 3 frames
        preroll_ms=64,        # 2 frames
    )
    probs = (
        [0.05, 0.05, 0.05]       # seq 1..3 silence
        + [0.85, 0.85, 0.85, 0.85]  # seq 4..7 speech
        + [0.05, 0.05, 0.05, 0.05]  # seq 8..11 silence -> endpoint turn-001
        + [0.05, 0.05]           # seq 12..13 silence
        + [0.90, 0.90, 0.90, 0.90]  # seq 14..17 speech
        + [0.05, 0.05, 0.05, 0.05]  # seq 18..21 silence -> endpoint turn-002
    )
    provider = _RecordingSTTProvider()
    handoffs: list[STTTranscriptHandoff] = []
    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
        _attach_test_stack(app, provider, MockVADEngine(probabilities=probs), vad_cfg, handoffs)
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(_ctrl(sid, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                ready = ws.receive_json()
                assert ready["type"] == "session.ready"
                assert ready["payload"]["vad_enabled"] is True

                # Silence only + manual EOS -> zero STT sessions created
                for seq in range(1, 4):
                    ws.send_bytes(_pcm_frame(seq, seq))
                ws.send_text(_ctrl(sid, "audio.input.end", {"reason": "manual_stop"}, seq=2))
                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 1}, seq=3))
                assert ws.receive_json()["type"] == "pong"
                assert len(provider.sessions) == 0

                # Turn 1 speech + silence endpoint
                for seq in range(4, 12):
                    ws.send_bytes(_pcm_frame(seq, seq))
                ev1 = ws.receive_json()
                ev2 = ws.receive_json()
                ev3 = ws.receive_json()
                assert [ev1["type"], ev2["type"], ev3["type"]] == [
                    "vad.speech_start",
                    "vad.speech_end",
                    "transcript.final",
                ]
                assert ev1["turn_id"] == "turn-001"
                assert ev2["turn_id"] == "turn-001"
                assert ev3["turn_id"] == "turn-001"
                # Redundant manual EOS after VAD endpoint does NOT produce duplicate EOS/transcript
                ws.send_text(_ctrl(sid, "audio.input.end", {"reason": "eos"}, seq=4))

                # Turn 2 speech + silence endpoint
                for seq in range(12, 22):
                    ws.send_bytes(_pcm_frame(seq, seq))
                t2_evs = [ws.receive_json(), ws.receive_json(), ws.receive_json()]
                assert [e["type"] for e in t2_evs] == [
                    "vad.speech_start",
                    "vad.speech_end",
                    "transcript.final",
                ]
                assert [e["turn_id"] for e in t2_evs] == ["turn-002", "turn-002", "turn-002"]

                ws.send_text(_ctrl(sid, "session.end", {"reason": "user_hangup"}, seq=5))
                assert ws.receive_json()["type"] == "session.ended"

            assert len(provider.sessions) == 2
            # Verify chronological pre-roll order on turn 1 (starts at frame 2,3 then 4,5,6,7...)
            t1_first_vals = [struct.unpack_from("<h", c, 0)[0] for c in provider.sessions[0].audio_chunks]
            assert t1_first_vals[:4] == [2, 3, 4, 5]
            assert provider.sessions[0].eos_count == 1
            assert provider.sessions[1].eos_count == 1
            assert [h.turn_id for h in handoffs] == ["turn-001", "turn-002"]
            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_vad_short_utterance_manual_eos_cancel_config_and_delete() -> None:
    vad_cfg = EndpointingConfig(
        min_speech_ms=64,
        min_silence_ms=128,
        min_utterance_ms=128,  # 4 frames required
        preroll_ms=0,
    )
    provider = _RecordingSTTProvider()
    handoffs: list[STTTranscriptHandoff] = []
    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
        # Short utterance: 2 speech frames (<128ms) + 4 silence frames -> cancelled, no final
        probs = [0.9, 0.9, 0.1, 0.1, 0.1, 0.1] + [0.9, 0.9, 0.9, 0.9]
        _attach_test_stack(app, provider, MockVADEngine(probabilities=probs), vad_cfg, handoffs)
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(_ctrl(sid, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                assert ws.receive_json()["type"] == "session.ready"

                for seq in range(1, 7):
                    ws.send_bytes(_pcm_frame(seq, seq))
                assert ws.receive_json()["type"] == "vad.speech_start"
                # No vad.speech_end or transcript.final; next ping arrives cleanly
                ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 7}, seq=2))
                assert ws.receive_json()["type"] == "pong"
                assert provider.sessions[0].cancelled is True
                assert len(handoffs) == 0

                # Manual EOS mid-speech flushes cleanly once
                for seq in range(7, 11):
                    ws.send_bytes(_pcm_frame(seq, seq))
                assert ws.receive_json()["type"] == "vad.speech_start"
                ws.send_text(_ctrl(sid, "audio.input.end", {"reason": "manual_stop"}, seq=3))
                assert ws.receive_json()["type"] == "vad.speech_end"
                assert ws.receive_json()["type"] == "transcript.final"
                assert provider.sessions[1].eos_count == 1

                # Bad session.config.vad emits recoverable error
                ws.send_text(_ctrl(sid, "session.config", {"vad": {"speech_threshold": 2.0}}, seq=4))
                err = ws.receive_json()
                assert err["type"] == "session.error"
                assert err["payload"]["code"] == "invalid_vad_config"

                # Valid session.config.vad updates config cleanly
                ws.send_text(_ctrl(sid, "session.config", {"vad": {"min_silence_ms": 256}}, seq=5))
                # Cancel clears active state cleanly
                ws.send_text(_ctrl(sid, "response.cancel", {"reason": "user_stop"}, seq=6))
                assert ws.receive_json()["type"] == "response.interrupted"

                # DELETE /sessions/{id} closes stream cleanly
                del_resp = client.delete(f"/api/v1/sessions/{sid}")
                assert del_resp.status_code == 200
                ended = ws.receive_json()
                assert ended["type"] == "session.ended"
                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws.receive_json()
                assert exc_info.value.code == WS_CLOSE_NORMAL

            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid}")


def test_ws_vad_and_stt_error_recovery_and_multi_session_isolation() -> None:
    vad_cfg = EndpointingConfig(
        min_speech_ms=64,
        min_silence_ms=128,
        min_utterance_ms=64,
        preroll_ms=0,
    )
    provider = _RecordingSTTProvider(fail_first_send=True)
    app = create_app(settings=_make_settings())
    with TestClient(app) as client:
        # Frame value 1 -> VAD error; values 2..3 -> speech (triggers fail_first_send on ws1);
        # ws2 sends values 101..102 (speech) then 0 (silence x4) to endpoint independently.
        def _scorer(pcm: bytes, _sr: int, _state: Any) -> float | Exception:
            val = struct.unpack_from("<h", pcm, 0)[0]
            if val == 1:
                return RuntimeError("vad glitch")
            if val in (2, 3, 101, 102):
                return 0.9
            return 0.1

        vad_engine = MockVADEngine(scorer=_scorer)
        _attach_test_stack(app, provider, vad_engine, vad_cfg)
        sid1 = client.post("/api/v1/sessions").json()["session_id"]
        sid2 = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid1}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws1:
                ws1.send_text(_ctrl(sid1, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                assert ws1.receive_json()["type"] == "session.ready"

                # 1. VAD inference error -> recoverable session.error
                ws1.send_bytes(_pcm_frame(1, 1))
                err_vad = ws1.receive_json()
                assert err_vad["type"] == "session.error"
                assert err_vad["payload"]["code"] == "vad_inference_error"

                # 2. STT send failure resets VAD cleanly without corrupting session
                ws1.send_bytes(_pcm_frame(2, 2))
                ws1.send_bytes(_pcm_frame(3, 3))
                assert ws1.receive_json()["type"] == "vad.speech_start"
                err_stt = ws1.receive_json()
                assert err_stt["type"] == "session.error"
                assert err_stt["payload"]["code"] == "stt_send_failed"

                # 3. Concurrent second session stays completely isolated from sid1
                with client.websocket_connect(
                    f"/api/v1/sessions/{sid2}/stream",
                    headers={"Origin": "http://localhost:5173"},
                ) as ws2:
                    ws2.send_text(_ctrl(sid2, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                    assert ws2.receive_json()["type"] == "session.ready"
                    for seq, val in enumerate((101, 102, 0, 0, 0, 0), start=1):
                        ws2.send_bytes(_pcm_frame(seq, val))
                    assert ws2.receive_json()["type"] == "vad.speech_start"
                    assert ws2.receive_json()["type"] == "vad.speech_end"
                    fin = ws2.receive_json()
                    assert fin["type"] == "transcript.final"

            assert app.state.active_stream_registry.active_count == 0
        finally:
            client.delete(f"/api/v1/sessions/{sid1}")
            client.delete(f"/api/v1/sessions/{sid2}")


def test_ws_vad_disabled_preserves_m20_m21_and_real_onnx_smoke() -> None:
    # 1. Default disabled VAD reports vad_enabled=False and rejects session.config.vad
    app_off = create_app(settings=_make_settings(vad_enabled=False))
    with TestClient(app_off) as client:
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(_ctrl(sid, "session.start", {"response_mode": "llm_stream"}))
                ready = ws.receive_json()
                assert ready["payload"]["vad_enabled"] is False
                ws.send_text(_ctrl(sid, "session.config", {"vad": {"min_silence_ms": 400}}, seq=2))
                err = ws.receive_json()
                assert err["type"] == "session.error"
                assert err["payload"]["code"] == "vad_disabled"
        finally:
            client.delete(f"/api/v1/sessions/{sid}")

    # 2. Real local Silero ONNX over WS processes silence without triggering STT
    if not _MODEL_PATH.is_file():
        pytest.skip("Local Silero VAD v6.3 ONNX model not downloaded.")
    provider = _RecordingSTTProvider()
    onnx_engine = SileroONNXVADEngine(model_path=_MODEL_PATH, expected_sha256=SILERO_VAD_V6_3_SHA256)
    app_on = create_app(settings=_make_settings(vad_enabled=False))
    try:
        with TestClient(app_on) as client:
            _attach_test_stack(app_on, provider, onnx_engine, EndpointingConfig())
            sid = client.post("/api/v1/sessions").json()["session_id"]
            try:
                with client.websocket_connect(
                    f"/api/v1/sessions/{sid}/stream",
                    headers={"Origin": "http://localhost:5173"},
                ) as ws:
                    ws.send_text(_ctrl(sid, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                    ready = ws.receive_json()
                    assert ready["payload"]["vad_enabled"] is True
                    sid2 = client.post("/api/v1/sessions").json()["session_id"]
                    try:
                        with client.websocket_connect(
                            f"/api/v1/sessions/{sid2}/stream",
                            headers={"Origin": "http://localhost:5173"},
                        ) as ws2:
                            ws2.send_text(_ctrl(sid2, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                            assert ws2.receive_json()["payload"]["vad_enabled"] is True
                            for seq in range(1, 6):
                                ws.send_bytes(_pcm_frame(seq, 0))
                                ws2.send_bytes(_pcm_frame(seq, 0))
                            ws.send_text(_ctrl(sid, "audio.input.end", {"reason": "manual_stop"}, seq=2))
                            ws2.send_text(_ctrl(sid2, "audio.input.end", {"reason": "manual_stop"}, seq=2))
                            ws.send_text(_ctrl(sid, "ping", {"client_ts_ms": 3}, seq=3))
                            ws2.send_text(_ctrl(sid2, "ping", {"client_ts_ms": 4}, seq=3))
                            assert ws.receive_json()["type"] == "pong"
                            assert ws2.receive_json()["type"] == "pong"
                            assert len(provider.sessions) == 0
                    finally:
                        client.delete(f"/api/v1/sessions/{sid2}")
                assert app_on.state.active_stream_registry.active_count == 0
            finally:
                client.delete(f"/api/v1/sessions/{sid}")
    finally:
        onnx_engine.close()


def test_ws_vad_short_blip_does_not_cancel_prior_finalizing_turn_and_stt_start_failure_resets_vad() -> None:
    vad_cfg = EndpointingConfig(
        speech_threshold=0.5,
        neg_threshold=0.35,
        min_speech_ms=64,     # 2 frames
        min_silence_ms=128,   # 4 frames
        min_utterance_ms=128, # 4 frames required
        preroll_ms=0,
    )

    # Part A: Turn 1 finalizing slowly survives Turn 2 short-utterance rejection
    def _scorer_a(pcm: bytes, _sr: int, _state: Any) -> float:
        val = struct.unpack_from("<h", pcm, 0)[0]
        return 0.9 if val >= 100 else 0.1

    provider_a = _RecordingSTTProvider(first_final_delay_s=0.12)
    handoffs_a: list[STTTranscriptHandoff] = []
    app_a = create_app(settings=_make_settings())
    with TestClient(app_a) as client:
        _attach_test_stack(app_a, provider_a, MockVADEngine(scorer=_scorer_a), vad_cfg, handoffs_a)
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(_ctrl(sid, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                assert ws.receive_json()["type"] == "session.ready"

                # Turn 1: 4 speech frames (128 ms valid) + 4 silence frames -> endpoint (starts 0.12s final)
                for seq in range(1, 5):
                    ws.send_bytes(_pcm_frame(seq, 100))
                for seq in range(5, 9):
                    ws.send_bytes(_pcm_frame(seq, 0))
                assert ws.receive_json()["type"] == "vad.speech_start"
                assert ws.receive_json()["type"] == "vad.speech_end"

                # Turn 2: immediate short blip (2 speech frames < 128 ms + 4 silence frames)
                for seq in range(9, 11):
                    ws.send_bytes(_pcm_frame(seq, 100))
                for seq in range(11, 15):
                    ws.send_bytes(_pcm_frame(seq, 0))

                # Must see turn-002 speech_start AND turn-001 transcript.final (in arrival order)
                ev_after = [ws.receive_json(), ws.receive_json()]
                types = [e["type"] for e in ev_after]
                assert "vad.speech_start" in types
                assert "transcript.final" in types
                final_ev = next(e for e in ev_after if e["type"] == "transcript.final")
                assert final_ev["turn_id"] == "turn-001"
                assert provider_a.sessions[0].cancelled is False
                assert provider_a.sessions[1].cancelled is True
                assert [h.turn_id for h in handoffs_a] == ["turn-001"]

                # Part C: Atomic session.config rollback on invalid stt_provider
                stream_handle = app_a.state.active_stream_registry._streams[sid]
                orig_min_silence = stream_handle._vad_pipeline.config.min_silence_ms
                ws.send_text(
                    _ctrl(
                        sid,
                        "session.config",
                        {"vad": {"min_silence_ms": 256}, "stt_provider": "does_not_exist"},
                        seq=2,
                    )
                )
                cfg_err = ws.receive_json()
                assert cfg_err["type"] == "session.error"
                assert stream_handle._vad_pipeline.config.min_silence_ms == orig_min_silence
        finally:
            client.delete(f"/api/v1/sessions/{sid}")

    # Part B: stt_start_failed resets VAD cleanly to IDLE so next utterance succeeds
    provider_b = _RecordingSTTProvider(fail_first_start=True)
    app_b = create_app(settings=_make_settings())
    with TestClient(app_b) as client:
        _attach_test_stack(app_b, provider_b, MockVADEngine(scorer=_scorer_a), vad_cfg)
        sid = client.post("/api/v1/sessions").json()["session_id"]
        try:
            with client.websocket_connect(
                f"/api/v1/sessions/{sid}/stream",
                headers={"Origin": "http://localhost:5173"},
            ) as ws:
                ws.send_text(_ctrl(sid, "session.start", {"stt_provider": "rec", "stt_mode": "streaming"}))
                assert ws.receive_json()["type"] == "session.ready"

                # Utterance 1 fails during STT start -> VAD must reset to IDLE
                ws.send_bytes(_pcm_frame(1, 100))
                ws.send_bytes(_pcm_frame(2, 100))
                assert ws.receive_json()["type"] == "vad.speech_start"
                start_err = ws.receive_json()
                assert start_err["type"] == "session.error"
                assert start_err["payload"]["code"] == "stt_start_failed"

                # Utterance 2 immediately triggers fresh vad.speech_start -> vad.speech_end -> transcript.final
                for seq in range(3, 7):
                    ws.send_bytes(_pcm_frame(seq, 100))
                for seq in range(7, 11):
                    ws.send_bytes(_pcm_frame(seq, 0))
                evs = [ws.receive_json(), ws.receive_json(), ws.receive_json()]
                assert [e["type"] for e in evs] == [
                    "vad.speech_start",
                    "vad.speech_end",
                    "transcript.final",
                ]
                assert evs[2]["turn_id"] == "turn-002"
        finally:
            client.delete(f"/api/v1/sessions/{sid}")
