"""Unit tests for StreamingSession and StreamingSessionManager (Phase 4)."""

import asyncio
import json
import struct
from typing import Any, Optional

import pytest

from app.contracts.session_contracts import SessionState
from app.services.streaming.lifecycle import ActiveStreamRegistry, StreamLifecycleState
from app.services.streaming.protocol import (
    CODEC_PCM_S16LE_16K,
    FRAME_UPLINK,
    HEADER_FORMAT,
    MAX_BINARY_PAYLOAD_BYTES,
    WS_CLOSE_MESSAGE_TOO_BIG,
    WS_CLOSE_NORMAL,
    WS_CLOSE_POLICY_VIOLATION,
    build_json_envelope,
    pack_binary_frame,
    unpack_binary_frame,
)
from app.services.streaming.session_manager import StreamingSessionManager


class _FakeSessionStore:
    def __init__(self, state: Optional[SessionState]) -> None:
        self._state = state

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        if self._state and self._state.session_id == session_id:
            return self._state
        return None


class _FakeWebSocket:
    def __init__(self, messages: Optional[list[dict[str, Any]]] = None) -> None:
        self.sent_text: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []
        self.closed_codes: list[int] = []
        self._messages = list(messages or [])

    async def receive(self) -> dict[str, Any]:
        if self._messages:
            return self._messages.pop(0)
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        self.closed_codes.append(code)


def _ctrl(session_id: str, event_type: str, payload: dict[str, Any], seq: int = 1) -> str:
    return build_json_envelope(
        event_type=event_type,
        session_id=session_id,
        seq=seq,
        ts_ms=10,
        payload=payload,
    )


def _pcm_frame(seq: int, samples: int = 16) -> bytes:
    return pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        generation_id=0,
        seq=seq,
        ts_ms=seq * 32,
        payload=b"\x01\x00" * samples,
    )


@pytest.mark.asyncio
async def test_session_start_ready_honest_capabilities_and_binary_ingestion() -> None:
    sid = "sess-mgr-1"
    state = SessionState(session_id=sid, state_version=3)
    store = _FakeSessionStore(state)
    reg = ActiveStreamRegistry(max_concurrent_sessions=5)
    ws = _FakeWebSocket()
    mgr = StreamingSessionManager(session_store=store, registry=reg)  # type: ignore[arg-type]
    stream = mgr.create_session(session_id=sid, websocket=ws, start_uplink_consumer=False)
    await reg.try_register(sid, stream)
    stream.start_background_tasks()

    try:
        assert (
            await stream.handle_text_message(
                _ctrl(
                    sid,
                    "session.start",
                    {
                        "response_mode": "deterministic",
                        "audio": {"sample_rate": 16000, "channels": 1, "encoding": "pcm_s16le"},
                    },
                )
            )
            is None
        )
        await stream.drain_downlink()
        ready = ws.sent_text[-1]
        assert ready["type"] == "session.ready"
        assert ready["payload"]["state_version"] == 3
        assert ready["payload"]["stt_streaming"] is False
        assert ready["payload"]["tts_streaming"] is False
        assert ready["payload"]["vad_enabled"] is False
        assert ready["payload"]["response_mode"] == "deterministic"
        assert stream.state == StreamLifecycleState.LISTENING

        # Valid frame seq=1, gap to seq=4, duplicate seq=2 dropped
        assert await stream.handle_binary_message(_pcm_frame(1)) is None
        assert await stream.handle_binary_message(_pcm_frame(4)) is None
        assert await stream.handle_binary_message(_pcm_frame(2)) is None
        assert stream.uplink_frames_received == 2
        assert stream.uplink_seq.dropped_count == 2
        assert stream.uplink_seq.out_of_order_count == 1
        assert stream.uplink_queue.size == 2
    finally:
        await stream.cleanup(reason="test_done")

    assert stream.live_task_count == 0
    assert reg.active_count == 0


@pytest.mark.asyncio
async def test_validation_errors_fatal_codes_and_cross_session_mismatch() -> None:
    sid = "sess-mgr-2"
    store = _FakeSessionStore(SessionState(session_id=sid))
    reg = ActiveStreamRegistry()
    ws = _FakeWebSocket()
    mgr = StreamingSessionManager(session_store=store, registry=reg)  # type: ignore[arg-type]
    stream = mgr.create_session(session_id=sid, websocket=ws)
    await reg.try_register(sid, stream)
    stream.start_background_tasks()

    try:
        # Recoverable malformed frame (odd PCM length)
        odd = struct.pack(HEADER_FORMAT, 0x02, FRAME_UPLINK, CODEC_PCM_S16LE_16K, 0, 0, 1, 0) + b"\x01\x02\x03"
        assert await stream.handle_binary_message(odd) is None

        # Fatal unsupported version -> 1008
        bad_ver = struct.pack(HEADER_FORMAT, 0x01, FRAME_UPLINK, CODEC_PCM_S16LE_16K, 0, 0, 1, 0) + b"\x00\x00"
        assert await stream.handle_binary_message(bad_ver) == WS_CLOSE_POLICY_VIOLATION

        # Fatal oversized binary frame -> 1009
        oversized = (
            struct.pack(HEADER_FORMAT, 0x02, FRAME_UPLINK, CODEC_PCM_S16LE_16K, 0, 0, 1, 0)
            + b"\x00" * (MAX_BINARY_PAYLOAD_BYTES + 2)
        )
        assert await stream.handle_binary_message(oversized) == WS_CLOSE_MESSAGE_TOO_BIG

        # Cross-session JSON mismatch -> 1008
        mismatch = _ctrl("other-session", "ping", {"client_ts_ms": 1})
        assert await stream.handle_text_message(mismatch) == WS_CLOSE_POLICY_VIOLATION

        await stream.drain_downlink()
        error_codes = [m["payload"]["code"] for m in ws.sent_text if m["type"] == "session.error"]
        assert "misaligned_pcm_payload" in error_codes
        assert "unsupported_version" in error_codes
        assert "payload_too_large" in error_codes
        assert "session_mismatch" in error_codes
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_cancellation_blocks_stale_audio_chunks_and_rate_limits_cancel() -> None:
    sid = "sess-mgr-3"
    store = _FakeSessionStore(SessionState(session_id=sid))
    reg = ActiveStreamRegistry()
    ws = _FakeWebSocket()
    mgr = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        cancel_rate_limit_max=2,
        cancel_rate_limit_window_seconds=5.0,
    )
    stream = mgr.create_session(session_id=sid, websocket=ws)
    await reg.try_register(sid, stream)
    stream.start_background_tasks()

    try:
        token1 = stream.begin_response_generation(turn_id="t1", response_id="r1")
        stream.state = StreamLifecycleState.SPEAKING
        assert stream.send_audio_chunk(codec=CODEC_PCM_S16LE_16K, payload=b"\x01\x00" * 4, generation_id=token1.generation_id) is True

        # Cancel immediately -> bumps fence, purges stale queued gen1 audio, emits response.interrupted
        summary = await stream.cancel_active_response(reason="barge_in")
        assert summary["cancelled_generation_id"] == token1.generation_id
        assert summary["active_generation_id"] == token1.generation_id + 1
        assert token1.is_cancelled is True

        # Late chunk with stale generation MUST be rejected and never sent
        assert stream.send_audio_chunk(codec=CODEC_PCM_S16LE_16K, payload=b"\x02\x00" * 4, generation_id=token1.generation_id) is False
        await stream.drain_downlink()
        for sent in ws.sent_bytes:
            assert unpack_binary_frame(sent).generation_id != token1.generation_id

        assert any(m["type"] == "response.interrupted" for m in ws.sent_text)

        # Cancel rate limit (max=2)
        assert await stream.handle_text_message(_ctrl(sid, "response.cancel", {"reason": "user_stop"}, seq=2)) is None
        assert await stream.handle_text_message(_ctrl(sid, "response.cancel", {"reason": "user_stop"}, seq=3)) is None
        assert await stream.handle_text_message(_ctrl(sid, "response.cancel", {"reason": "user_stop"}, seq=4)) is None
        await stream.drain_downlink()
        assert any(
            m["type"] == "session.error" and m["payload"]["code"] == "cancel_rate_limited"
            for m in ws.sent_text
        )
    finally:
        await stream.cleanup()


@pytest.mark.asyncio
async def test_ping_pong_idle_timeout_and_session_end_cleanup() -> None:
    sid = "sess-mgr-4"
    store = _FakeSessionStore(SessionState(session_id=sid))
    reg = ActiveStreamRegistry()
    ws_end = _FakeWebSocket(messages=[{"text": _ctrl(sid, "session.end", {"reason": "user_hangup"})}])
    mgr = StreamingSessionManager(session_store=store, registry=reg)  # type: ignore[arg-type]
    s_end = mgr.create_session(session_id=sid, websocket=ws_end)
    await reg.try_register(sid, s_end)
    await mgr.run_connection(s_end, ws_end)
    assert any(m["type"] == "session.ended" for m in ws_end.sent_text)
    assert ws_end.closed_codes == [WS_CLOSE_NORMAL]
    assert s_end.live_task_count == 0
    assert reg.active_count == 0

    # Idle timeout closes cleanly
    ws_idle = _FakeWebSocket()
    mgr_idle = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        heartbeat_interval_seconds=0.1,
        idle_timeout_seconds=0.15,
    )
    s_idle = mgr_idle.create_session(session_id=sid, websocket=ws_idle)
    await reg.try_register(sid, s_idle)
    s_idle.start_background_tasks()
    await asyncio.sleep(0.35)
    assert WS_CLOSE_NORMAL in ws_idle.closed_codes
    await s_idle.cleanup(reason="idle_test")
    assert s_idle.live_task_count == 0
    assert reg.active_count == 0


@pytest.mark.asyncio
async def test_cleanup_is_cancellation_safe_under_anyio_cancel_scope() -> None:
    import anyio

    sid = "sess-mgr-cancel-scope"
    store = _FakeSessionStore(SessionState(session_id=sid))
    reg = ActiveStreamRegistry()
    ws = _FakeWebSocket()
    mgr = StreamingSessionManager(session_store=store, registry=reg)  # type: ignore[arg-type]
    stream = mgr.create_session(session_id=sid, websocket=ws)
    await reg.try_register(sid, stream)
    stream.start_background_tasks()

    # cancel_active_response must be a no-op once ENDED
    stream.state = StreamLifecycleState.ENDED
    gen_before = stream.generation_fence.active_generation_id
    cancels_before = stream.cancellations_count
    res_ended = await stream.cancel_active_response(reason="session_deleted")
    assert res_ended["cancelled_at_stage"] == "closed"
    assert res_ended["cancelled_generation_id"] == gen_before
    assert res_ended["active_generation_id"] == gen_before
    assert stream.generation_fence.active_generation_id == gen_before
    assert stream.cancellations_count == cancels_before

    # cleanup() must unregister and finish cleanly even inside a cancelled anyio.CancelScope
    with anyio.CancelScope() as scope:
        try:
            scope.cancel()
            await anyio.sleep(0)
        finally:
            await stream.cleanup(reason="cancelled")

    assert reg.active_count == 0
    assert stream.live_task_count == 0
    assert stream.state == StreamLifecycleState.CLOSED

    # cancel_active_response remains a no-op once CLOSED
    res_closed = await stream.cancel_active_response(reason="session_deleted")
    assert res_closed["cancelled_at_stage"] == "closed"
    assert stream.generation_fence.active_generation_id == gen_before
    assert stream.cancellations_count == cancels_before


@pytest.mark.asyncio
async def test_cancelled_at_stage_mapping_and_stale_target_generation_ignored() -> None:
    sid = "sess-mgr-stage-fence"
    store = _FakeSessionStore(SessionState(session_id=sid))
    reg = ActiveStreamRegistry()
    ws = _FakeWebSocket()
    mgr = StreamingSessionManager(session_store=store, registry=reg)  # type: ignore[arg-type]
    stream = mgr.create_session(session_id=sid, websocket=ws)
    await reg.try_register(sid, stream)
    stream.start_background_tasks()

    try:
        # SPEAKING -> "playback"
        stream.begin_response_generation(turn_id="t1", response_id="r1")
        stream.state = StreamLifecycleState.SPEAKING
        r_speaking = await stream.cancel_active_response(reason="barge_in")
        assert r_speaking["cancelled_at_stage"] == "playback"

        # PROCESSING -> "llm"
        stream.begin_response_generation(turn_id="t2", response_id="r2")
        stream.state = StreamLifecycleState.PROCESSING
        r_processing = await stream.cancel_active_response(reason="user_stop")
        assert r_processing["cancelled_at_stage"] == "llm"

        # LISTENING -> "idle"
        stream.state = StreamLifecycleState.LISTENING
        r_idle = await stream.cancel_active_response(reason="user_stop")
        assert r_idle["cancelled_at_stage"] == "idle"

        # Active generation is now > 1; stale response.cancel targeting gen 1 MUST be ignored
        active_gen = stream.generation_fence.active_generation_id
        assert active_gen > 1
        cancels_before = stream.cancellations_count
        await stream.handle_text_message(
            _ctrl(
                sid,
                "response.cancel",
                {"target_generation_id": 1, "reason": "user_stop"},
                seq=10,
            )
        )
        assert stream.generation_fence.active_generation_id == active_gen
        assert stream.cancellations_count == cancels_before

        # Invalid target_generation_id (bool / negative) returns recoverable session.error
        await stream.handle_text_message(
            _ctrl(sid, "response.cancel", {"target_generation_id": True}, seq=11)
        )
        await stream.handle_text_message(
            _ctrl(sid, "response.cancel", {"target_generation_id": -1}, seq=12)
        )
        await stream.drain_downlink()
        err_codes = [m["payload"]["code"] for m in ws.sent_text if m["type"] == "session.error"]
        assert err_codes.count("invalid_payload") == 2
        assert stream.generation_fence.active_generation_id == active_gen
    finally:
        await stream.cleanup()
