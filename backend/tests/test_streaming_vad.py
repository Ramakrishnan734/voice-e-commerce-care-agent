"""Unit and local-only ONNX tests for M22 Silero VAD framing, engine, and endpointing.

Never invokes external network endpoints or paid provider APIs.
"""

import asyncio
import math
from pathlib import Path
import struct

import numpy as np
import pytest

from app.core.config import Settings
from app.services.streaming.vad import (
    EndpointingConfig,
    EndpointingStateMachine,
    MockVADEngine,
    PCM16WindowFramer,
    SILERO_VAD_V6_3_SHA256,
    SileroONNXVADEngine,
    SileroVADSessionState,
    VADAudioError,
    VADAudioRejectedEvent,
    VADErrorEvent,
    VADInferenceError,
    VADInitializationError,
    VADResetEvent,
    VADSpeechContinueEvent,
    VADSpeechEndEvent,
    VADSpeechStartEvent,
    VADState,
    resolve_vad_model_path,
)

_MODEL_PATH = resolve_vad_model_path("backend/models/silero_vad.onnx")


def _pcm_frame(sample_val: int, num_samples: int = 512) -> bytes:
    return struct.pack(f"<{num_samples}h", *([sample_val] * num_samples))


def _pcm_seq(start_val: int, num_samples: int = 512) -> bytes:
    vals = [(start_val + i) % 30000 for i in range(num_samples)]
    return struct.pack(f"<{num_samples}h", *vals)


def _sine_pcm(freq_hz: float, duration_s: float, sample_rate: int = 16000, amp: float = 0.6) -> bytes:
    n = int(duration_s * sample_rate)
    samples = [int(amp * 32767.0 * math.sin(2.0 * math.pi * freq_hz * i / sample_rate)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def test_framer_arbitrary_fragments_multi_window_preroll_and_validation() -> None:
    framer = PCM16WindowFramer(sample_rate=16000, preroll_ms=128, max_chunk_bytes=8192)
    assert framer.window_samples == 512
    assert framer.window_bytes == 1024

    # Empty audio produces zero windows
    wins_empty, rate_changed = framer.feed(b"", sample_rate=16000, frame_seq=1)
    assert wins_empty == []
    assert rate_changed is False

    # Odd-byte payload rejected strictly
    with pytest.raises(VADAudioError) as exc_odd:
        framer.feed(b"\x01\x02\x03", sample_rate=16000, frame_seq=2)
    assert exc_odd.value.code == "misaligned_pcm_payload"

    # Invalid sample rate rejected strictly
    with pytest.raises(VADAudioError) as exc_sr:
        framer.feed(b"\x00\x00" * 512, sample_rate=44100, frame_seq=3)
    assert exc_sr.value.code == "unsupported_sample_rate"

    # Oversized chunk rejected strictly
    with pytest.raises(VADAudioError) as exc_big:
        framer.feed(b"\x00\x00" * 5000, sample_rate=16000, frame_seq=4)
    assert exc_big.value.code == "oversized_audio_chunk"

    # Fragmented input across arbitrary sizes preserves exact byte order
    full_audio = _pcm_seq(0, 512 * 4)  # 4096 bytes = 4 windows
    chunks = [full_audio[:300], full_audio[300:1100], full_audio[1100:3200], full_audio[3200:]]
    collected: list[bytes] = []
    for idx, chunk in enumerate(chunks, start=1):
        ws, rc = framer.feed(chunk, sample_rate=16000, frame_seq=idx)
        assert rc is False
        assert framer.carry_size_bytes < framer.window_bytes
        collected.extend(w.pcm_bytes for w in ws)
    assert len(collected) == 4
    assert b"".join(collected) == full_audio
    assert framer.carry_size_bytes == 0

    # Multi-window single frame & bounded pre-roll ring (128 ms = 4 windows max)
    big = b"".join(_pcm_frame(i, 512) for i in range(1, 7))  # 6 windows
    wins, _ = framer.feed(big, sample_rate=16000, frame_seq=10)
    assert len(wins) == 6
    for w in wins:
        framer.push_preroll(w)
    assert framer.preroll_window_count == 4
    drained = framer.drain_preroll()
    assert [struct.unpack_from("<h", w.pcm_bytes, 0)[0] for w in drained] == [3, 4, 5, 6]

    # Sample-rate switch clears carry and returns rate_changed=True
    framer.feed(b"\x01\x00" * 100, sample_rate=16000, frame_seq=11)
    assert framer.carry_size_bytes == 200
    wins_8k, changed = framer.feed(_pcm_frame(7, 256), sample_rate=8000, frame_seq=12)
    assert changed is True
    assert len(wins_8k) == 1
    assert wins_8k[0].sample_rate == 8000
    assert wins_8k[0].num_samples == 256


def test_vad_settings_and_endpointing_config_validation() -> None:
    defaults = Settings(app_env="test")
    assert defaults.vad_enabled is False
    defaults.validate_security_config()
    cfg = EndpointingConfig.from_settings(defaults)
    assert cfg.speech_threshold == 0.50
    assert cfg.neg_threshold == 0.35
    assert cfg.min_speech_ms == 96
    assert cfg.min_silence_ms == 544
    assert cfg.min_utterance_ms == 160
    assert cfg.max_utterance_ms == 30000
    assert cfg.preroll_ms == 256

    with pytest.raises(RuntimeError, match="VAD_NEG_THRESHOLD"):
        Settings(app_env="test", vad_speech_threshold=0.5, vad_neg_threshold=0.5).validate_security_config()
    with pytest.raises(RuntimeError, match="VAD_MIN_UTTERANCE_MS"):
        Settings(app_env="test", vad_min_speech_ms=128, vad_min_utterance_ms=64).validate_security_config()
    with pytest.raises(ValueError, match="Unsupported VAD config"):
        cfg.with_overrides({"bogus_key": 1})
    with pytest.raises(ValueError, match="must be a number"):
        cfg.with_overrides({"speech_threshold": True})


@pytest.mark.asyncio
async def test_endpointing_silence_onset_pause_false_start_short_max_and_idle_reset() -> None:
    # 1. Silence-only never triggers speech start or end
    sm_sil = EndpointingStateMachine(engine=MockVADEngine(default_probability=0.05))
    events_sil = []
    for seq in range(1, 12):
        events_sil.extend(await sm_sil.process_pcm(_pcm_frame(0), sample_rate=16000, frame_seq=seq))
    assert not any(isinstance(e, (VADSpeechStartEvent, VADSpeechEndEvent)) for e in events_sil)
    assert sm_sil.state == VADState.IDLE
    assert sm_sil.flush_manual_eos() == []

    # 2. Pre-roll + onset confirmation + hysteresis + brief pause resume + silence endpoint
    cfg = EndpointingConfig(
        speech_threshold=0.5,
        neg_threshold=0.35,
        min_speech_ms=96,     # 3 frames
        min_silence_ms=160,   # 5 frames
        min_utterance_ms=160, # 5 frames
        preroll_ms=64,        # 2 frames
        idle_state_reset_seconds=10.0,
    )
    script = [
        0.05, 0.05, 0.05,           # frames 1..3: silence (pre-roll keeps 2 & 3)
        0.70, 0.40, 0.80,           # frames 4..6: onset confirmed (0.40 stays via hysteresis >= 0.35)
        0.85, 0.80,                 # frames 7..8: sustained speech
        0.10, 0.10, 0.10,           # frames 9..11: brief pause (< 160 ms)
        0.75, 0.70,                 # frames 12..13: resumed speech
        0.10, 0.10, 0.10, 0.10, 0.10,  # frames 14..18: trailing silence (160 ms -> endpoint)
    ]
    sm = EndpointingStateMachine(engine=MockVADEngine(probabilities=script), config=cfg)
    all_events = []
    for seq in range(1, len(script) + 1):
        all_events.extend(await sm.process_pcm(_pcm_frame(seq), sample_rate=16000, frame_seq=seq))

    starts = [e for e in all_events if isinstance(e, VADSpeechStartEvent)]
    ends = [e for e in all_events if isinstance(e, VADSpeechEndEvent)]
    assert len(starts) == 1
    assert len(ends) == 1
    # Pre-roll (frames 2,3) + pending onset (frames 4,5,6) in strict chronological order
    assert [struct.unpack_from("<h", c, 0)[0] for c in starts[0].preroll_pcm] == [2, 3, 4, 5, 6]
    assert ends[0].reason == "silence"
    assert ends[0].is_valid_utterance is True
    assert sm.state == VADState.IDLE
    assert sm.vad_session_state.reset_count >= 1

    # 3. False start (< min_speech_ms) returns to IDLE cleanly
    sm_false = EndpointingStateMachine(
        engine=MockVADEngine(probabilities=[0.80, 0.80, 0.10]),
        config=cfg,
    )
    ev_false = []
    for seq in range(1, 4):
        ev_false.extend(await sm_false.process_pcm(_pcm_frame(seq), sample_rate=16000, frame_seq=seq))
    assert not any(isinstance(e, (VADSpeechStartEvent, VADSpeechEndEvent)) for e in ev_false)
    assert sm_false.state == VADState.IDLE

    # 4. Short utterance (confirmed onset >= 96 ms, total speech < min_utterance_ms=160 ms) rejected
    sm_short = EndpointingStateMachine(
        engine=MockVADEngine(probabilities=[0.8, 0.8, 0.8, 0.1, 0.1, 0.1, 0.1, 0.1]),
        config=cfg,
    )
    ev_short = []
    for seq in range(1, 9):
        ev_short.extend(await sm_short.process_pcm(_pcm_frame(seq), sample_rate=16000, frame_seq=seq))
    end_short = [e for e in ev_short if isinstance(e, VADSpeechEndEvent)]
    assert len(end_short) == 1
    assert end_short[0].is_valid_utterance is False
    assert end_short[0].reason == "short_utterance_rejected"

    # 5. Max utterance duration cap forces endpoint
    cfg_max = EndpointingConfig(
        min_speech_ms=64,
        min_silence_ms=160,
        min_utterance_ms=64,
        max_utterance_ms=160,  # 5 frames
        preroll_ms=0,
    )
    sm_max = EndpointingStateMachine(engine=MockVADEngine(default_probability=0.9), config=cfg_max)
    ev_max = []
    for seq in range(1, 7):
        ev_max.extend(await sm_max.process_pcm(_pcm_frame(seq), sample_rate=16000, frame_seq=seq))
    ends_max = [e for e in ev_max if isinstance(e, VADSpeechEndEvent)]
    assert len(ends_max) == 1
    assert ends_max[0].reason == "max_utterance"
    assert ends_max[0].is_valid_utterance is True

    # 6. Idle silence state reset prevents LSTM drift
    cfg_idle = EndpointingConfig(idle_state_reset_seconds=0.096)  # 3 frames
    sm_idle = EndpointingStateMachine(engine=MockVADEngine(default_probability=0.0), config=cfg_idle)
    ev_idle = []
    for seq in range(1, 5):
        ev_idle.extend(await sm_idle.process_pcm(_pcm_frame(0), sample_rate=16000, frame_seq=seq))
    assert any(isinstance(e, VADResetEvent) and e.reason == "idle_silence_reset" for e in ev_idle)

    # 7. Invalid PCM & inference errors emit structured events without crashing state machine
    sm_err = EndpointingStateMachine(
        engine=MockVADEngine(probabilities=[VADInferenceError("boom", "synthetic failure"), 0.0]),
        config=cfg,
    )
    bad_ev = await sm_err.process_pcm(b"\x01\x02\x03", sample_rate=16000, frame_seq=1)
    assert isinstance(bad_ev[0], VADAudioRejectedEvent)
    err_ev = await sm_err.process_pcm(_pcm_frame(1), sample_rate=16000, frame_seq=2)
    assert isinstance(err_ev[0], VADErrorEvent)
    assert sm_err.state == VADState.IDLE

    # 8. Manual EOS while speaking flushes trailing sub-window carry once
    sm_eos = EndpointingStateMachine(engine=MockVADEngine(default_probability=0.9), config=cfg)
    for seq in range(1, 5):
        await sm_eos.process_pcm(_pcm_frame(seq), sample_rate=16000, frame_seq=seq)
    await sm_eos.process_pcm(_pcm_frame(99, 128), sample_rate=16000, frame_seq=5)  # 256 B carry
    eos_evs = sm_eos.flush_manual_eos()
    assert len(eos_evs) == 1
    assert isinstance(eos_evs[0], VADSpeechEndEvent)
    assert eos_evs[0].reason == "manual_eos"
    assert len(eos_evs[0].trailing_pcm) == 256
    assert sm_eos.flush_manual_eos() == []


def test_silero_onnx_missing_and_checksum_mismatch_fail_explicitly(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.onnx"
    with pytest.raises(VADInitializationError) as exc_missing:
        SileroONNXVADEngine(model_path=missing)
    assert exc_missing.value.code == "vad_model_not_found"

    corrupt = tmp_path / "corrupt.onnx"
    corrupt.write_bytes(b"not-a-valid-onnx-model")
    with pytest.raises(VADInitializationError) as exc_bad:
        SileroONNXVADEngine(model_path=corrupt, expected_sha256=SILERO_VAD_V6_3_SHA256)
    assert exc_bad.value.code == "vad_model_checksum_mismatch"


@pytest.mark.asyncio
async def test_silero_onnx_real_inference_isolation_and_event_loop_responsiveness() -> None:
    if not _MODEL_PATH.is_file():
        pytest.skip("Local Silero VAD v6.3 ONNX model not downloaded.")

    engine = SileroONNXVADEngine(model_path=_MODEL_PATH, expected_sha256=SILERO_VAD_V6_3_SHA256)
    try:
        st_a = engine.create_session_state()
        st_b = engine.create_session_state()
        st_noise = engine.create_session_state()
        assert isinstance(st_a, SileroVADSessionState)

        silence_16k = _pcm_frame(0, 512)
        silence_8k = _pcm_frame(0, 256)
        tone_16k = _sine_pcm(440.0, 0.032, 16000, amp=0.5)

        # Real 16 kHz silence inference stays low probability and updates LSTM state shape (2, 1, 128)
        res_a = await engine.infer(silence_16k, sample_rate=16000, session_state=st_a)
        assert 0.0 <= res_a.probability < 0.5
        assert res_a.inference_ms >= 0.0
        assert st_a.snapshot_state().shape == (2, 1, 128)

        # 8 kHz inference works cleanly on same shared immutable engine
        res_8k = await engine.infer(silence_8k, sample_rate=8000, session_state=st_noise)
        assert 0.0 <= res_8k.probability <= 1.0

        # Cross-session state isolation: mutate st_noise heavily, verify fresh st_a == st_b
        st_a.reset("isolation_check")
        for _ in range(10):
            await engine.infer(tone_16k, sample_rate=16000, session_state=st_noise)
        r_a = await engine.infer(tone_16k, sample_rate=16000, session_state=st_a)
        r_b = await engine.infer(tone_16k, sample_rate=16000, session_state=st_b)
        assert math.isclose(r_a.probability, r_b.probability, abs_tol=1e-6)
        assert not np.array_equal(st_a.snapshot_state(), st_noise.snapshot_state())

        # Event-loop responsiveness check while scoring 100 windows off-loop
        ticks = 0
        stop_ticks = asyncio.Event()

        async def _ticker() -> None:
            nonlocal ticks
            while not stop_ticks.is_set():
                ticks += 1
                await asyncio.sleep(0)

        ticker_task = asyncio.create_task(_ticker())
        latencies: list[float] = []
        for _ in range(100):
            r = await engine.infer(silence_16k, sample_rate=16000, session_state=st_a)
            latencies.append(r.inference_ms)
        stop_ticks.set()
        await ticker_task
        assert ticks >= 100
        assert all(ms >= 0.0 for ms in latencies)
    finally:
        engine.close()


def test_download_script_verify_bytes_and_cli_verify_only(tmp_path: Path) -> None:
    import importlib.util

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "download_silero_vad.py"
    spec = importlib.util.spec_from_file_location("download_silero_vad", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with pytest.raises(ValueError, match="Unexpected model size"):
        mod.verify_bytes(b"short")

    fake_size = b"x" * mod.SILERO_VAD_EXPECTED_SIZE
    with pytest.raises(ValueError, match="SHA-1 mismatch"):
        mod.verify_bytes(fake_size)

    missing = tmp_path / "missing.onnx"
    assert mod.main(["--verify-only", "--output", str(missing)]) == 1

    corrupt = tmp_path / "corrupt.onnx"
    corrupt.write_bytes(b"corrupt")
    assert mod.main(["--verify-only", "--output", str(corrupt)]) == 1

    if _MODEL_PATH.is_file():
        assert mod.main(["--verify-only", "--output", str(_MODEL_PATH)]) == 0


def test_vad_config_rejects_non_finite_and_missing_sha256_when_enabled() -> None:
    with pytest.raises(RuntimeError, match="VAD_MODEL_SHA256"):
        Settings(app_env="test", vad_enabled=True, vad_model_sha256="").validate_security_config()
    with pytest.raises(RuntimeError, match="VAD_MODEL_SHA256"):
        Settings(app_env="test", vad_enabled=True, vad_model_sha256="not-hex").validate_security_config()
    with pytest.raises(RuntimeError, match="VAD_SPEECH_THRESHOLD"):
        Settings(app_env="test", vad_speech_threshold=float("nan")).validate_security_config()
    with pytest.raises(RuntimeError, match="VAD_IDLE_STATE_RESET_SECONDS"):
        Settings(app_env="test", vad_idle_state_reset_seconds=float("inf")).validate_security_config()
    with pytest.raises(ValueError, match="vad_idle_state_reset_seconds"):
        EndpointingConfig(idle_state_reset_seconds=float("inf")).validate()
    with pytest.raises(ValueError, match="vad_idle_state_reset_seconds"):
        EndpointingConfig(idle_state_reset_seconds=3601.0).validate()
    with pytest.raises(ValueError, match="vad_speech_threshold"):
        EndpointingConfig(speech_threshold=float("nan")).validate()


@pytest.mark.asyncio
async def test_endpointing_preserves_carry_across_utterance_end_and_reports_accurate_speech_ms() -> None:
    cfg = EndpointingConfig(
        speech_threshold=0.5,
        neg_threshold=0.35,
        min_speech_ms=64,    # 2 windows
        min_silence_ms=64,   # 2 windows
        min_utterance_ms=64, # 2 windows
        preroll_ms=0,
    )
    # 7 windows (7168 B) + 320 samples (640 B, 20 ms trailing carry) = 7808 B fed in 640 B chunks
    # probs: 3 speech (96 ms) + 2 silence (endpoint at window 5) + 2 speech (next turn)
    script = [0.9, 0.9, 0.9, 0.1, 0.1, 0.9, 0.9]
    sm = EndpointingStateMachine(engine=MockVADEngine(probabilities=script), config=cfg)

    stream_bytes = b"".join(_pcm_frame(i, 512) for i in range(1, 8)) + _pcm_frame(99, 320)
    assert len(stream_bytes) == 7 * 1024 + 640

    all_events = []
    seq = 0
    # Feed 20 ms (640 B) unaligned chunks across the entire stream
    for off in range(0, len(stream_bytes), 640):
        seq += 1
        all_events.extend(
            await sm.process_pcm(stream_bytes[off : off + 640], sample_rate=16000, frame_seq=seq)
        )

    starts = [e for e in all_events if isinstance(e, VADSpeechStartEvent)]
    continues = [e for e in all_events if isinstance(e, VADSpeechContinueEvent)]
    ends = [e for e in all_events if isinstance(e, VADSpeechEndEvent)]

    assert len(ends) == 1
    assert ends[0].reason == "silence"
    assert ends[0].speech_duration_ms == 96.0
    # First continue event (window 3, prob=0.9) must already include its 32 ms window (64 -> 96 ms)
    assert continues[0].speech_duration_ms == 96.0
    # Second utterance started from preserved unaligned carry bytes (windows 6 & 7)
    assert len(starts) == 2
    assert sm.state == VADState.SPEAKING
    assert sm.framer.carry_size_bytes == 640


@pytest.mark.asyncio
async def test_concurrent_reset_during_off_loop_inference_prevents_stale_state_and_events() -> None:
    import threading
    from app.services.streaming.vad.base import MockVADSessionState, VADEngine, VADInferenceResult, VADSessionState

    # 1. EndpointingStateMachine epoch guard with deterministic barrier
    entered = asyncio.Event()
    release = asyncio.Event()

    class _BarrierVADEngine(VADEngine):
        engine_name = "barrier_mock"

        def create_session_state(self) -> VADSessionState:
            return MockVADSessionState()

        async def infer(
            self,
            pcm_window: bytes,
            *,
            sample_rate: int,
            session_state: VADSessionState,
        ) -> VADInferenceResult:
            entered.set()
            await release.wait()
            return VADInferenceResult(probability=0.99, inference_ms=0.1, sample_rate=sample_rate, num_samples=512)

    sm = EndpointingStateMachine(
        engine=_BarrierVADEngine(),
        config=EndpointingConfig(min_speech_ms=32, min_utterance_ms=32, preroll_ms=0),
    )
    proc_task = asyncio.create_task(sm.process_pcm(_pcm_frame(1, 512), sample_rate=16000, frame_seq=1))
    await entered.wait()
    sm.reset("user_stop")
    release.set()
    events = await proc_task
    assert events == []
    assert sm.state == VADState.IDLE
    assert sm.windows_processed == 0

    # 2. Real SileroONNXVADEngine epoch fence ensures concurrent reset() wins over in-flight _run_sync
    if _MODEL_PATH.is_file():
        engine = SileroONNXVADEngine(model_path=_MODEL_PATH, expected_sha256=SILERO_VAD_V6_3_SHA256)
        try:
            st = engine.create_session_state()
            tone = _sine_pcm(440.0, 0.032, 16000, amp=0.5)
            # Warm state so it is non-zero
            await engine.infer(tone, sample_rate=16000, session_state=st)
            assert np.any(st.snapshot_state() != 0.0)

            orig_session = engine._session
            run_entered = threading.Event()
            run_release = threading.Event()

            class _WrappedSession:
                def run(self, output_names, ort_inputs):
                    run_entered.set()
                    run_release.wait(timeout=2.0)
                    return orig_session.run(output_names, ort_inputs)

            engine._session = _WrappedSession()  # type: ignore[assignment]
            infer_task = asyncio.create_task(engine.infer(tone, sample_rate=16000, session_state=st))
            assert await asyncio.to_thread(run_entered.wait, 2.0)
            st.reset("concurrent_cancel")
            run_release.set()
            await infer_task
            # Post-reset state MUST remain all zeros (stale pre-reset next_state discarded)
            assert np.all(st.snapshot_state() == 0.0)
        finally:
            engine._session = orig_session
            engine.close()


def test_app_lifespan_fails_fast_with_vad_initialization_error_when_model_missing_or_corrupt(
    tmp_path: Path,
) -> None:
    from fastapi.testclient import TestClient
    from app.main import create_app

    missing = tmp_path / "missing.onnx"
    app_missing = create_app(
        settings=Settings(
            app_env="test",
            otp_delivery_provider="mock",
            otp_secret_key="test-vad-lifespan-secret-padding-000000",
            vad_enabled=True,
            vad_model_path=str(missing),
            vad_model_sha256=SILERO_VAD_V6_3_SHA256,
            enable_live_provider_tests=False,
        )
    )
    with pytest.raises(VADInitializationError) as exc_missing:
        with TestClient(app_missing):
            pass
    assert exc_missing.value.code == "vad_model_not_found"

    corrupt = tmp_path / "corrupt.onnx"
    corrupt.write_bytes(b"bad-model-bytes")
    app_corrupt = create_app(
        settings=Settings(
            app_env="test",
            otp_delivery_provider="mock",
            otp_secret_key="test-vad-lifespan-secret-padding-000000",
            vad_enabled=True,
            vad_model_path=str(corrupt),
            vad_model_sha256=SILERO_VAD_V6_3_SHA256,
            enable_live_provider_tests=False,
        )
    )
    with pytest.raises(VADInitializationError) as exc_corrupt:
        with TestClient(app_corrupt):
            pass
    assert exc_corrupt.value.code == "vad_model_checksum_mismatch"
