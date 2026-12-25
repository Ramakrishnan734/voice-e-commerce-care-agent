"""Deterministic unit tests for M25 BARGE_IN_* config, pending_probabilities, BargeInGate, and WS config."""

import json
import math
from typing import Any, Optional

from pydantic import ValidationError
import pytest

from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.services.streaming.lifecycle import ActiveStreamRegistry, StreamLifecycleState
from app.services.streaming.protocol import build_json_envelope
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.vad import (
    BargeInConfig,
    BargeInGate,
    EndpointingConfig,
    EndpointingStateMachine,
    MockVADEngine,
    VADErrorEvent,
    VADResetEvent,
    VADSpeechContinueEvent,
    VADSpeechEndEvent,
    VADSpeechStartEvent,
)


class _FakeClock:
    def __init__(self, initial: float = 10.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance_ms(self, ms: float) -> None:
        self.now += ms / 1000.0


class _FakeSessionStore:
    def __init__(self, session: SessionState) -> None:
        self._session = session

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        return self._session if session_id == self._session.session_id else None


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent_text: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []
        self.closed_codes: list[int] = []

    async def receive(self) -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        _ = reason
        self.closed_codes.append(code)


def _ctrl(session_id: str, event_type: str, payload: dict[str, Any], seq: int = 1) -> str:
    return build_json_envelope(
        event_type=event_type,
        session_id=session_id,
        turn_id=None,
        response_id=None,
        generation_id=0,
        seq=seq,
        ts_ms=100,
        payload=payload,
    )


def _pcm_window(samples: int = 512) -> bytes:
    return b"\x01\x00" * samples


def _start_ev(
    prob: float = 0.8,
    pending: tuple[float, ...] = (),
    frame_seq: int = 1,
) -> VADSpeechStartEvent:
    return VADSpeechStartEvent(
        probability=prob,
        frame_seq=frame_seq,
        vad_onset_ms=96.0,
        preroll_pcm=(_pcm_window(),),
        inference_ms=0.5,
        pending_probabilities=pending,
    )


def _cont_ev(prob: float, frame_seq: int = 2) -> VADSpeechContinueEvent:
    return VADSpeechContinueEvent(
        pcm_bytes=_pcm_window(),
        probability=prob,
        frame_seq=frame_seq,
        speech_duration_ms=128.0,
        inference_ms=0.5,
    )


def test_barge_in_settings_defaults_and_strict_validation() -> None:
    cfg = Settings(app_env="test")
    assert cfg.barge_in_enabled is False
    assert cfg.barge_in_allow_during_processing is True
    assert cfg.barge_in_speech_threshold == 0.65
    assert cfg.barge_in_min_speech_ms == 160
    assert cfg.barge_in_cooldown_ms == 250
    assert cfg.barge_in_history_patch_enabled is True
    cfg.validate_security_config()

    for bad_bool in ("yes", "no", "1", "0", "on", 1, 0):
        with pytest.raises(ValidationError):
            Settings(app_env="test", barge_in_enabled=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            Settings(app_env="test", barge_in_allow_during_processing=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            Settings(app_env="test", barge_in_history_patch_enabled=bad_bool)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        Settings(app_env="test", barge_in_min_speech_ms=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(app_env="test", barge_in_cooldown_ms=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(app_env="test", barge_in_speech_threshold=True)  # type: ignore[arg-type]

    for bad_thr in (0.0, -0.1, 1.01, math.nan, math.inf, 0.20):
        with pytest.raises(RuntimeError, match="BARGE_IN_SPEECH_THRESHOLD"):
            Settings(app_env="test", barge_in_speech_threshold=bad_thr).validate_security_config()
    for bad_ms in (16, 2001):
        with pytest.raises(RuntimeError, match="BARGE_IN_MIN_SPEECH_MS"):
            Settings(app_env="test", barge_in_min_speech_ms=bad_ms).validate_security_config()
    for bad_cd in (-1, 5001):
        with pytest.raises(RuntimeError, match="BARGE_IN_COOLDOWN_MS"):
            Settings(app_env="test", barge_in_cooldown_ms=bad_cd).validate_security_config()

    # M25-G2-L2: BargeInConfig rejects non-int floats and inverted thresholds explicitly.
    with pytest.raises(ValueError, match="integer"):
        BargeInConfig(min_speech_ms=160.5).validate()  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="integer"):
        BargeInConfig(cooldown_ms=250.5).validate()  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="vad_neg_threshold"):
        BargeInConfig.from_settings(
            Settings(app_env="test", vad_neg_threshold=0.45, barge_in_speech_threshold=0.40)
        )

    # M25-G3-L3: Direct BargeInConfig rejects bool/wrong-type float and flag fields.
    for bad_bool in (1, 0, "true", None):
        with pytest.raises(ValueError, match="barge_in_enabled"):
            BargeInConfig(enabled=bad_bool).validate()  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="barge_in_allow_during_processing"):
            BargeInConfig(allow_during_processing=bad_bool).validate()  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="barge_in_history_patch_enabled"):
            BargeInConfig(history_patch_enabled=bad_bool).validate()  # type: ignore[arg-type]
    for bad_num in (True, False, "0.65", None):
        with pytest.raises(ValueError, match="barge_in_speech_threshold"):
            BargeInConfig(speech_threshold=bad_num).validate()  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="neg_threshold"):
            BargeInConfig(neg_threshold=bad_num).validate()  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="window_duration_ms"):
            BargeInConfig(window_duration_ms=bad_num).validate()  # type: ignore[arg-type]
    # Valid int/float combinations and Settings parity pass.
    valid_direct = BargeInConfig(
        speech_threshold=1,
        neg_threshold=0,
        window_duration_ms=32,
    )
    valid_direct.validate()
    from_cfg = BargeInConfig.from_settings(
        Settings(
            app_env="test",
            barge_in_enabled=True,
            barge_in_speech_threshold=0.7,
            vad_neg_threshold=0.35,
            barge_in_min_speech_ms=192,
            barge_in_cooldown_ms=300,
        )
    )
    assert from_cfg.enabled is True
    assert from_cfg.speech_threshold == 0.7
    assert from_cfg.neg_threshold == 0.35
    assert from_cfg.min_speech_ms == 192
    assert from_cfg.cooldown_ms == 300


@pytest.mark.asyncio
async def test_endpointing_populates_and_clears_pending_probabilities() -> None:
    engine = MockVADEngine(probabilities=[0.70, 0.50, 0.80, 0.90, 0.10, 0.60, 0.10])
    sm = EndpointingStateMachine(
        engine=engine,
        config=EndpointingConfig(speech_threshold=0.50, neg_threshold=0.35, min_speech_ms=96),
    )

    ev1 = await sm.process_pcm(_pcm_window(), sample_rate=16000, frame_seq=1)
    ev2 = await sm.process_pcm(_pcm_window(), sample_rate=16000, frame_seq=2)
    ev3 = await sm.process_pcm(_pcm_window(), sample_rate=16000, frame_seq=3)
    assert ev1 == [] and ev2 == []
    assert len(ev3) == 1 and isinstance(ev3[0], VADSpeechStartEvent)
    assert ev3[0].pending_probabilities == (0.70, 0.50, 0.80)

    # Confirm cleared after onset confirmation; false start clears as well.
    assert sm._pending_probabilities == []
    sm.reset("test")
    assert sm._pending_probabilities == []
    await sm.process_pcm(_pcm_window(), sample_rate=16000, frame_seq=4)  # 0.90 -> PENDING
    await sm.process_pcm(_pcm_window(), sample_rate=16000, frame_seq=5)  # 0.10 -> false start
    assert sm._pending_probabilities == []


def test_barge_in_gate_hysteresis_duration_fallback_cooldown_and_dedup() -> None:
    clock = _FakeClock(100.0)
    gate = BargeInGate(
        BargeInConfig(
            enabled=True,
            allow_during_processing=True,
            speech_threshold=0.65,
            neg_threshold=0.35,
            min_speech_ms=160,
            cooldown_ms=250,
        ),
        clock=clock,
    )

    # Disabled gate never triggers.
    d_dis = gate.evaluate(
        _start_ev(0.9, (0.9, 0.9, 0.9)),
        effective_enabled=False,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert d_dis.should_trigger is False and d_dis.reason == "disabled"

    # Legacy empty pending_probabilities falls back to scalar probability (credits 32ms only).
    d_legacy = gate.evaluate(
        _start_ev(0.85, ()),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert d_legacy.should_trigger is False and d_legacy.sustained_ms == 32.0

    # 3-band hysteresis: 0.64 does NOT credit; 0.35..0.64 holds; < 0.35 resets.
    d_hold = gate.evaluate(
        _cont_ev(0.64),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert d_hold.should_trigger is False and d_hold.sustained_ms == 32.0
    d_reset = gate.evaluate(
        _cont_ev(0.34),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert d_reset.should_trigger is False and d_reset.sustained_ms == 0.0

    # Threshold 0.65 accumulates cleanly across start (3 windows = 96ms) + hold + 2 windows (160ms).
    gate.evaluate(
        _start_ev(0.65, (0.65, 0.70, 0.65)),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert gate.sustained_ms == 96.0
    gate.evaluate(
        _cont_ev(0.50),  # hold band
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert gate.sustained_ms == 96.0
    d_128 = gate.evaluate(
        _cont_ev(0.75),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert d_128.should_trigger is False and d_128.sustained_ms == 128.0
    d_160 = gate.evaluate(
        _cont_ev(0.80),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert d_160.should_trigger is True and d_160.reason == "qualified"
    assert d_160.sustained_ms == 160.0 and d_160.generation_id == 1

    # Deduplication blocks repeated events for generation 1 even after speech_end/reset.
    for reset_ev in (
        VADSpeechEndEvent(160.0, 544.0, 800.0, "silence"),
        VADResetEvent("manual"),
        VADErrorEvent("e", "err"),
    ):
        gate.evaluate(
            reset_ev,
            effective_enabled=True,
            has_active_response=True,
            is_draining_or_terminal=False,
            stage_allowed=True,
            active_generation_id=1,
        )
    d_dup = gate.evaluate(
        _start_ev(0.95, (0.95, 0.95, 0.95, 0.95, 0.95)),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=1,
    )
    assert d_dup.should_trigger is False and d_dup.reason == "already_cancelled"

    # Generation 3 within cooldown (100ms elapsed < 250ms) returns cooldown and keeps sustained_ms.
    clock.advance_ms(100.0)
    d_cd = gate.evaluate(
        _start_ev(0.95, (0.95, 0.95, 0.95, 0.95, 0.95)),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=3,
    )
    assert d_cd.should_trigger is False and d_cd.reason == "cooldown"
    assert gate.sustained_ms == 160.0

    # After cooldown expires (>= 250ms total), next continue event triggers immediately.
    clock.advance_ms(160.0)
    d_after_cd = gate.evaluate(
        _cont_ev(0.70),
        effective_enabled=True,
        has_active_response=True,
        is_draining_or_terminal=False,
        stage_allowed=True,
        active_generation_id=3,
    )
    assert d_after_cd.should_trigger is True and d_after_cd.generation_id == 3


def test_barge_in_gate_stage_and_draining_guards() -> None:
    gate = BargeInGate(BargeInConfig(enabled=True, allow_during_processing=False))
    assert (
        gate.evaluate(
            _start_ev(0.95, (0.95,) * 5),
            effective_enabled=True,
            has_active_response=True,
            is_draining_or_terminal=False,
            stage_allowed=False,
            active_generation_id=1,
        ).reason
        == "stage_not_allowed"
    )
    assert (
        gate.evaluate(
            _start_ev(0.95, (0.95,) * 5),
            effective_enabled=True,
            has_active_response=True,
            is_draining_or_terminal=True,
            stage_allowed=True,
            active_generation_id=1,
        ).reason
        == "draining_or_terminal"
    )
    assert (
        gate.evaluate(
            _start_ev(0.95, (0.95,) * 5),
            effective_enabled=True,
            has_active_response=False,
            is_draining_or_terminal=False,
            stage_allowed=True,
            active_generation_id=1,
        ).reason
        == "inactive_response"
    )


@pytest.mark.asyncio
async def test_session_config_barge_in_enabled_atomic_and_no_lstm_reset() -> None:
    sid = "sess-barge-cfg"
    store = _FakeSessionStore(SessionState(session_id=sid))
    reg = ActiveStreamRegistry()

    # 1. Server VAD disabled -> session.ready.barge_in_enabled=False and vad_disabled error.
    ws_novad = _FakeWebSocket()
    mgr_novad = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        barge_in_config=BargeInConfig(enabled=True),
    )
    s_novad = mgr_novad.create_session(session_id=sid, websocket=ws_novad)
    s_novad.start_background_tasks()
    try:
        await s_novad.handle_text_message(_ctrl(sid, "session.start", {}, seq=1))
        await s_novad.drain_downlink()
        ready = next(m for m in ws_novad.sent_text if m["type"] == "session.ready")
        assert ready["payload"]["vad_enabled"] is False
        assert ready["payload"]["barge_in_enabled"] is False

        await s_novad.handle_text_message(
            _ctrl(sid, "session.config", {"vad": {"barge_in_enabled": True}}, seq=2)
        )
        await s_novad.drain_downlink()
        errs = [m["payload"]["code"] for m in ws_novad.sent_text if m["type"] == "session.error"]
        assert errs == ["vad_disabled"]
    finally:
        await s_novad.cleanup()

    # 2. Server VAD enabled, BARGE_IN_ENABLED=false -> barge_in_disabled error.
    ws_dis = _FakeWebSocket()
    mgr_dis = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        vad_engine=MockVADEngine(probabilities=[0.8]),
        barge_in_config=BargeInConfig(enabled=False),
    )
    s_dis = mgr_dis.create_session(session_id=sid, websocket=ws_dis)
    s_dis.start_background_tasks()
    try:
        await s_dis.handle_text_message(_ctrl(sid, "session.start", {}, seq=1))
        await s_dis.handle_text_message(
            _ctrl(sid, "session.config", {"vad": {"barge_in_enabled": True}}, seq=2)
        )
        await s_dis.handle_text_message(
            _ctrl(sid, "session.config", {"vad": {"barge_in_enabled": False}}, seq=3)
        )
        await s_dis.drain_downlink()
        ready = next(m for m in ws_dis.sent_text if m["type"] == "session.ready")
        assert ready["payload"]["vad_enabled"] is True
        assert ready["payload"]["barge_in_enabled"] is False
        errs = [m["payload"]["code"] for m in ws_dis.sent_text if m["type"] == "session.error"]
        assert errs == ["barge_in_disabled"]
    finally:
        await s_dis.cleanup()

    # 3. Server BARGE_IN_ENABLED=true: non-bool rejected, atomic sibling rejection, flag-only no LSTM reset.
    ws_en = _FakeWebSocket()
    engine = MockVADEngine(probabilities=[0.8])
    mgr_en = StreamingSessionManager(
        session_store=store,  # type: ignore[arg-type]
        registry=reg,
        vad_engine=engine,
        barge_in_config=BargeInConfig(enabled=True),
    )
    s_en = mgr_en.create_session(session_id=sid, websocket=ws_en)
    s_en.start_background_tasks()
    try:
        await s_en.handle_text_message(_ctrl(sid, "session.start", {}, seq=1))
        await s_en.drain_downlink()
        ready = next(m for m in ws_en.sent_text if m["type"] == "session.ready")
        assert ready["payload"]["barge_in_enabled"] is True
        assert s_en._vad_pipeline is not None

        # Non-bool values rejected with invalid_vad_config
        for bad in (1, "true", None):
            await s_en.handle_text_message(
                _ctrl(sid, "session.config", {"vad": {"barge_in_enabled": bad}}, seq=2)
            )
        # Atomic sibling rejection: bad min_silence_ms must NOT toggle barge_in_enabled or response_mode.
        await s_en.handle_text_message(
            _ctrl(
                sid,
                "session.config",
                {
                    "response_mode": "deterministic",
                    "vad": {"barge_in_enabled": False, "min_silence_ms": 1},
                },
                seq=3,
            )
        )
        await s_en.drain_downlink()
        assert s_en.effective_barge_in_enabled is True
        assert s_en.response_mode == "llm_stream"
        errs = [m["payload"]["code"] for m in ws_en.sent_text if m["type"] == "session.error"]
        assert errs == ["invalid_vad_config"] * 4

        # Flag-only update must NOT reset Silero LSTM state or cancel active STT.
        reset_before = s_en._vad_pipeline.vad_session_state.reset_count  # type: ignore[attr-defined]
        epoch_before = s_en._vad_pipeline._epoch
        from app.services.streaming.lifecycle import TurnCancellationToken

        stt_tok = TurnCancellationToken(generation_id=1)
        s_en._inflight_stt_tokens.add(stt_tok)
        await s_en.handle_text_message(
            _ctrl(sid, "session.config", {"vad": {"barge_in_enabled": False}}, seq=4)
        )
        assert s_en.effective_barge_in_enabled is False
        assert s_en._vad_pipeline.vad_session_state.reset_count == reset_before  # type: ignore[attr-defined]
        assert s_en._vad_pipeline._epoch == epoch_before
        assert stt_tok.is_cancelled is False

        # Re-enable + neg_threshold update syncs BargeInGate.
        await s_en.handle_text_message(
            _ctrl(
                sid,
                "session.config",
                {"vad": {"barge_in_enabled": True, "neg_threshold": 0.42}},
                seq=5,
            )
        )
        assert s_en.effective_barge_in_enabled is True
        assert s_en._barge_in_gate.neg_threshold == pytest.approx(0.42)
        assert s_en.state in (StreamLifecycleState.LISTENING, StreamLifecycleState.READY)
    finally:
        await s_en.cleanup()
