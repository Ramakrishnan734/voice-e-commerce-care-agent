# Milestone 22 — Silero VAD (ONNX) & Endpointing

**Status:** Completed (Uncommitted on `main` @ `798d5b32ef44bb19def84719b49f0cd75f900d84`)
**Date:** `2026-12-24`
**VoiceCare v2 Progress:** `5 / 18` (`27.78%`)

---

## 1. Objective

Replace absent local speech endpointing with a CPU-only **Silero VAD v6.3 ONNX Runtime** pipeline integrated into VoiceCare v2's existing M20 WebSocket ingestion and M21 streaming STT router.

Key goals achieved:
- Local speech onset, continuation, and silence-endpoint detection without PyTorch or `torchaudio`.
- Silence-only audio never opens or invokes an STT provider session.
- Confirmed speech onset allocates a correlated `turn_id`, emits `vad.speech_start`, starts a single STT turn, and flushes chronological pre-roll PCM16 windows.
- Valid silence/max-utterance/manual-EOS endpoints finalize the STT turn with **exactly one EOS** and emit `vad.speech_end`.
- Fail-safe default `VAD_ENABLED=false` preserves exact M20/M21 behavior when disabled.
- Zero live external provider calls; `ENABLE_LIVE_PROVIDER_TESTS=false` master kill-switch preserved intact.

### Explicit Scope Boundaries (Deferred)
Not implemented in Milestone 22:
- Grounded LLM token streaming (`GroqResponseStreamer`) — **M23**
- Sentence/clause buffer & streaming TTS — **M24**
- Full-duplex barge-in playback interruption (including `session.config.vad.barge_in_enabled`) — **M25**
- Browser AudioWorklet & Web Audio queue management — **M26**
- Live latency waterfall UI — **M27**
- Indic/Tanglish evaluation dataset, 50-call benchmark runner, AWS EC2 HTTPS/WSS deployment — **M28–M35**

---

## 2. Architecture & Audio/Event Flow

```mermaid
flowchart TD
    WS["WebSocket Binary PCM16 Uplink\n(/api/v1/sessions/{id}/stream)"] --> Proto["M20 Protocol Validation\n& SequenceTracker"]
    Proto --> Q["BoundedAudioQueue\n(drop-oldest, preserves EOS)"]
    Q --> Loop["StreamingSession._uplink_audio_consumer_loop()"]
    Loop -->|"VAD_ENABLED=false"| Pass["M21 Direct STT Passthrough"]
    Loop -->|"VAD_ENABLED=true"| Framer["PCM16WindowFramer\n(32 ms windows, bounded carry & pre-roll)"]
    Framer --> Engine["Shared Immutable SileroONNXVADEngine\n(CPUExecutionProvider, 1/1 threads, asyncio.to_thread)"]
    State["Per-Session SileroVADSessionState\n(threading.Lock + _epoch fence, LSTM state & left context)"] <--> Engine
    Engine --> SM["EndpointingStateMachine\nIDLE -> PENDING_SPEECH -> SPEAKING -> TRAILING_SILENCE -> IDLE"]
    SM -->|"No speech / Idle silence"| Ignore["Pre-roll ring / Idle LSTM reset"]
    SM -->|"Confirmed onset (min_speech_ms)"| Start["vad.speech_start (turn_id)\n-> Start 1 STT session + flush chronological pre-roll"]
    SM -->|"Speech continue"| Cont["Ordered PCM16 windows\n-> active STT session"]
    SM -->|"Short utterance (< min_utterance_ms)"| Short["Cancel ONLY active STT turn\n(prior finalizing turn untouched)"]
    SM -->|"Valid endpoint / max_utterance / manual_eos"| End["vad.speech_end (turn_id)\n-> Forward single EOS to STT"]
    Start --> Router["M21 STTProviderRouter\n(Sarvam Tier A / Groq Tier B)"]
    Cont --> Router
    End --> Router
    Router --> Final["transcript.partial / transcript.final\n-> STTTranscriptHandoff (for M23)"]
```

---

## 3. Verified Silero VAD v6.3 ONNX Tensor Contract

Verified directly against `snakers4/silero-vad@v6.3` (`src/silero_vad/data/silero_vad.onnx`, MIT License):

| Input / Output | Shape & Dtype | Description |
|---|---|---|
| `input` (`16000 Hz`) | `float32[1, 576]` | `64`-sample left context + `512`-sample (`32 ms`, `1024 B` Int16 LE) frame normalized by `/ 32768.0`, clipped to `[-1.0, 1.0]` |
| `input` (`8000 Hz`) | `float32[1, 288]` | `32`-sample left context + `256`-sample (`32 ms`, `512 B` Int16 LE) frame |
| `state` | `float32[2, 1, 128]` | Per-session recurrent LSTM state (zero-initialized and isolated per WebSocket connection) |
| `sr` | `int64` scalar | `16000` or `8000` |
| `output` (out 0) | `float32[1, 1]` | Speech probability (validated finite and clamped to `[0.0, 1.0]`) |
| `stateN` (out 1) | `float32[2, 1, 128]` | Updated recurrent LSTM state committed only if session is open and `_epoch` matches |

### Thread & State Isolation Design
- One shared, immutable `onnxruntime.InferenceSession` (`providers=["CPUExecutionProvider"]`, `intra_op_num_threads=1`, `inter_op_num_threads=1`) is created at FastAPI startup **before** DB/Redis pool initialization when `VAD_ENABLED=true`.
- Each WebSocket session allocates its own `SileroVADSessionState` guarded by a `threading.Lock` and monotonic `_epoch`.
- `_run_sync()` snapshots `_state` and `_context` under lock, runs `session.run(...)` **outside** the lock via `asyncio.to_thread()`, and commits `next_state`/`next_context` only if `not is_closed and _epoch == epoch`. Concurrent `reset()`/`close()` from the event loop never blocks on inference and never gets overwritten by stale pre-reset state.

---

## 4. Dependencies & Reproducible Model Acquisition

### Installed Runtime Dependencies (`backend/requirements.txt`)
- `onnxruntime>=1.20.0,<2.0.0` (verified installed: `1.32.0`, available providers: `['AzureExecutionProvider', 'CPUExecutionProvider']`)
- `numpy>=1.26.0,<3.0.0` (verified installed: `2.5.5`)
- **Zero PyTorch / torchaudio:** verified `torch_installed: False`, `torchaudio_installed: False`.

### Offline Model Downloader (`backend/scripts/download_silero_vad.py`)
- Source: `https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad.onnx` (`snakers4/silero-vad@v6.3`, **MIT License**)
- Exact size: `2,204,103` bytes (`2.2 MiB`)
- Git blob SHA-1: `f3aa68d990e039c19832edc9c04f79e473bf71b3`
- Pinned SHA-256: `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`
- Downloads into a temporary file, validates exact size + Git blob SHA-1 + SHA-256, `fsync()`s, and atomically replaces the destination via `os.replace()`. Cleans up the temp file on any error.
- `.gitignore` excludes `*.onnx` and `backend/models/` (verified via `git check-ignore -v backend/models/silero_vad.onnx`).
- **Never downloads at application startup.** If `VAD_ENABLED=true` and the model is missing, corrupt, or fails SHA-256 verification, FastAPI lifespan startup fails fast with `VADInitializationError` (`vad_model_not_found` / `vad_model_checksum_mismatch` / `vad_model_unreadable` / `vad_model_incompatible`) before allocating PostgreSQL or Redis pools.

```bash
# Download and verify offline (before enabling VAD_ENABLED=true)
python backend/scripts/download_silero_vad.py

# Verify an existing local artifact without network access
python backend/scripts/download_silero_vad.py --verify-only
```

---

## 5. Configuration Options & Conservative Initial Defaults

Added to `backend/app/core/config.py` and `.env.example`.

> **Important:** These Gate 1 defaults are **conservative initial configurable defaults**, not empirically tuned production thresholds. Tuning requires real noisy/clean Indian-language conversational recordings (deferred to M29–M31).

| Env Variable | Default | Validation Constraint | Rationale |
|---|---|---|---|
| `VAD_ENABLED` | `false` | Boolean | Fail-safe opt-in default preserving M20/M21 behavior |
| `VAD_MODEL_PATH` | `backend/models/silero_vad.onnx` | Local file path | Offline ONNX artifact path |
| `VAD_MODEL_SHA256` | `f6f4407b...e09b31` | Required 64-char hex when `VAD_ENABLED=true` | Prevents silent empty-hash integrity bypass |
| `VAD_SPEECH_THRESHOLD` | `0.50` | Finite in `(0.0, 1.0]` | Onset probability threshold |
| `VAD_NEG_THRESHOLD` | `0.35` | Finite, `0.0 <= neg < speech` | Hysteresis exit threshold to avoid rapid speech/silence flapping |
| `VAD_MIN_SPEECH_MS` | `96` | `>= 32` (`3` windows @ `32 ms`) | Fast onset confirmation to minimize streaming STT startup delay |
| `VAD_MIN_SILENCE_MS` | `544` | `>= 32` (`17` windows @ `32 ms`) | Avoids cutting off speakers during brief mid-phrase pauses |
| `VAD_MIN_UTTERANCE_MS` | `160` | `>= VAD_MIN_SPEECH_MS` | Rejects short noise bursts / coughs on endpoint without uploading to STT |
| `VAD_MAX_UTTERANCE_MS` | `30000` | `[min_utterance_ms, 120000]` | Bounds maximum utterance length |
| `VAD_PREROLL_MS` | `256` | `[0, 2000]` (`8` windows = `8 KiB` @ 16 kHz) | Preserves initial phonemes prior to onset confirmation |
| `VAD_IDLE_STATE_RESET_SECONDS` | `10.0` | Finite in `(0, 3600]` | Resets LSTM state after prolonged silence to mitigate recurrent drift |

---

## 6. Files Created & Modified

### Created
- `backend/scripts/download_silero_vad.py` — reproducible offline downloader & integrity verifier (`compute_hashes`, `verify_bytes`, `download_and_verify`, `main`).
- `backend/app/services/streaming/vad/__init__.py` — package exports.
- `backend/app/services/streaming/vad/events.py` — `VADState`, `VADInferenceResult`, `VADSpeechStartEvent`, `VADSpeechContinueEvent`, `VADSpeechEndEvent`, `VADAudioRejectedEvent`, `VADErrorEvent`, `VADResetEvent`, `VADInitializationError`, `VADAudioError`, `VADInferenceError`.
- `backend/app/services/streaming/vad/framing.py` — `PCM16Window`, `PCM16WindowFramer` (`feed`, `push_preroll`, `drain_preroll`, `drain_carry`, `clear_preroll`, `reconfigure`, `reset`).
- `backend/app/services/streaming/vad/base.py` — `VADSessionState`, `VADEngine`, `MockVADSessionState`, `MockVADEngine`.
- `backend/app/services/streaming/vad/silero_onnx.py` — `resolve_vad_model_path`, `verify_model_file`, `SileroVADSessionState` (locked + epoch-fenced), `SileroONNXVADEngine` (off-loop CPU inference).
- `backend/app/services/streaming/vad/endpointing.py` — `EndpointingConfig` (`validate`, `from_settings`, `with_overrides`), `EndpointingStateMachine` (`process_pcm`, `_step_window`, `flush_manual_eos`, `update_config`, `reset`, `close`).
- `backend/tests/test_streaming_vad.py` — `10` unit, framing, state-machine, real local ONNX, download script, concurrency, and lifespan fail-fast tests.
- `backend/tests/test_ws_vad_stt_integration.py` — `5` WebSocket + Redis/Postgres + VAD + M21 STT integration tests (including 2-session concurrent real ONNX smoke test).
- `docs/milestones/22-silero-vad-onnx-endpointing.md` — this report.

### Modified
- `backend/requirements.txt` — added `onnxruntime>=1.20.0,<2.0.0` and `numpy>=1.26.0,<3.0.0`.
- `.gitignore` — added `*.onnx` and `backend/models/`.
- `.env.example` — added `VAD_*` settings with `VAD_ENABLED=false`.
- `backend/app/core/config.py` — added `vad_*` fields, `math` finiteness checks, `<= 3600.0` idle reset bound, and mandatory 64-hex `VAD_MODEL_SHA256` when `VAD_ENABLED=true`.
- `backend/app/main.py` — initializes `SileroONNXVADEngine` + `EndpointingConfig` before Postgres/Redis pool allocation when `vad_enabled=True`; closes engine on shutdown.
- `backend/app/services/streaming/session_manager.py` — integrates `EndpointingStateMachine` in `_uplink_audio_consumer_loop()`, tracks `_active_stt_token` and `_active_vad_turn_id`, correlates `vad.speech_start`/`vad.speech_end` with `turn_id`, makes `_handle_session_config()` atomic, resets VAD on `stt_start_failed`/`stt_send_failed`, and fixes the `run_connection()` AnyIO cancellation attribution race.
- `docs/PROJECT_STATUS.md` — updated v2 progress to `5 / 18` (`27.78%`), preserving v1 (`17 / 17`) and M18–M21 intact.

---

## 7. Lifecycle & Cleanup Matrix

| Trigger | VAD State & Buffers | Active STT Turn | Prior Finalizing STT Turn | Notes |
|---|---|---|---|---|
| `response.cancel` | `reset(reason)` clears counters, carry, pre-roll, LSTM state | Cancelled | Cancelled | Generation fence bumped; stale downlink purged |
| `session.config` (valid VAD/route change) | `update_config()` / `reset("config_changed")` | Cancelled | Cancelled | All fields validated before any mutation (atomic) |
| `session.config` (invalid field) | Unchanged | Unchanged | Unchanged | Emits `session.error` (`invalid_vad_config` / `vad_disabled` / route error) |
| `session.end` | `reset(end_reason)` | Cancelled | Cancelled | Emits `session.ended` and closes `1000` |
| `DELETE /sessions/{id}` | `reset(reason)` + `close()` | Cancelled | Cancelled | Emits `session.ended` and closes `1000` |
| WS disconnect / shutdown | `close()` (idempotent) | Cancelled | Cancelled | Tasks cancelled, queues cleared, registry slot freed |
| Short utterance (`< min_utterance_ms`) | `clear_preroll()`, counters cleared, LSTM reset | **Cancelled only** | **Untouched** | Avoids aborting Turn N-1's finalizing transcript |
| `vad_inference_error` | `reset("vad_inference_error")` | **Cancelled only** | **Untouched** | Emits recoverable `session.error` |
| `stt_start_failed` | `reset("stt_start_failed")` | Cleared | Untouched | Prevents VAD staying stuck in `SPEAKING` |
| `stt_send_failed` | `reset("stt_send_error")` | Closed & cleared | Untouched | Emits recoverable `session.error` |
| Idle silence (`>= idle_state_reset_seconds`) | LSTM state reset (`idle_silence_reset`) | None | Untouched | Mitigates Silero LSTM drift |

---

## 8. Phase 9b Independent Review Findings & Remediations

| Severity | Finding | Remediation | Verified By |
|---|---|---|---|
| **High** | Intermittent `concurrent.futures.CancelledError` during concurrent WS teardown (`WebSocketTestSession.__exit__`): losing `close_task` cancelled outside `try/finally` allowed Starlette's `CancelScope` cancellation to hit `asyncio.gather()` untagged. | Moved losing-task cancellation and `asyncio.gather(..., return_exceptions=True)` inside `finally:` wrapped in `anyio.move_on_after(0.5, shield=True)` in `session_manager.py:run_connection()`. | `15/15` consecutive runs of `test_ws_vad_stt_integration.py` (`STRESS_15X_OK`, `75/75` passes) |
| **High** | Short noise blip (`short_utterance_rejected`) and `VADErrorEvent` called `_cancel_inflight_stt_tokens()`, which could kill a previously endpointed finalizing turn (`turn-001`). | Added `_active_stt_token` + `_cancel_active_stt_turn()` so short blips and VAD errors cancel only the active utterance. | `test_ws_vad_short_blip_does_not_cancel_prior_finalizing_turn_and_stt_start_failure_resets_vad` |
| **High** | `SileroVADSessionState` and `EndpointingStateMachine` lacked epoch fencing across `asyncio.to_thread()` / `await engine.infer()`, allowing a concurrent `reset()`/`close()` to be overwritten by stale inference output. | Added `threading.Lock` + `_epoch` in `SileroVADSessionState` / `_run_sync()` (locked snapshot/commit only; inference unlocked) and `_epoch` check in `EndpointingStateMachine.process_pcm()`. | `test_concurrent_reset_during_off_loop_inference_prevents_stale_state_and_events` (barrier mock + real ONNX) |
| **Medium** | `stt_start_failed` left `EndpointingStateMachine` stuck in `SPEAKING`, dropping subsequent speech until silence endpoint. | Added `self._vad_pipeline.reset("stt_start_failed")` when `_ensure_stt_session_started()` returns `None`. | `test_ws_vad_short_blip_does_not_cancel_prior_finalizing_turn_and_stt_start_failure_resets_vad` (Part B) |
| **Medium** | `_handle_session_config()` mutated `response_mode` and VAD config before validating `stt_provider`/`stt_mode`, risking partial updates on invalid payloads. | Extracted pure `_validate_stt_route()` helper; `_handle_session_config()` validates all fields before mutating any state. | `test_ws_vad_short_blip_does_not_cancel_prior_finalizing_turn_and_stt_start_failure_resets_vad` (Part C) |
| **Medium** | `_finalize_utterance()` called `self._framer.reset()`, discarding sub-window carry bytes from non-32ms-aligned chunks (e.g., 20 ms / `640 B`). | Added `PCM16WindowFramer.clear_preroll()` and used it on utterance endpoint to preserve carry bytes. | `test_endpointing_preserves_carry_across_utterance_end_and_reports_accurate_speech_ms` |
| **Low** | `vad.speech_start`/`vad.speech_end` lacked correlated `turn_id`; `VADSpeechContinueEvent.speech_duration_ms` lagged by 32 ms. | Allocated `utterance_turn_id` before emitting `vad.speech_start`, attached `turn_id` to both envelopes, and incremented `_speech_duration_ms` before emitting `VADSpeechContinueEvent`. | `test_ws_vad_silence_never_starts_stt_and_speech_flushes_preroll_multi_turn`, `test_endpointing_preserves_carry_across_utterance_end_and_reports_accurate_speech_ms` |
| **Low** | Empty `VAD_MODEL_SHA256` could bypass SHA-256 verification when `VAD_ENABLED=true`, and non-finite floats (`nan`/`inf`) bypassed bounds checks; `main.py` allocated DB/Redis pools before checking the VAD model. | Enforced `math.isfinite`, `idle_state_reset_seconds <= 3600.0`, mandatory 64-hex SHA-256 when `VAD_ENABLED=true`, and moved VAD init ahead of DB/Redis setup in `main.py`. | `test_vad_config_rejects_non_finite_and_missing_sha256_when_enabled`, `test_app_lifespan_fails_fast_with_vad_initialization_error_when_model_missing_or_corrupt` |

---

## 9. Measured Local ONNX CPU Latency & Test Evidence

### Real Local Silero v6.3 ONNX CPU Benchmark (Linux VM, CPU-only, 1/1 ORT threads, 5 warmup, 100 windows @ 16 kHz / 32 ms silence)
- Raw sync `_run_sync`: `p50=0.300 ms`, `p95=0.393 ms`, `mean=0.315 ms`, `max=0.477 ms`
- Off-loop `await engine.infer` (`asyncio.to_thread`): `p50=0.777 ms`, `p95=1.182 ms`, `mean=0.821 ms`, `max=1.921 ms`
- `8 kHz` single-window check: `prob=0.157737`, `inference_ms=0.477 ms`, `samples=256`
- Process RSS (`resource.getrusage`): `before=70.7 MB`, `after_load=86.1 MB`, `peak=87.0 MB` (`~15.4 MB` ONNX session load delta)

> **Accuracy Disclaimer:** Real ONNX tests verify artifact loading, tensor shapes, LSTM state isolation, event-loop responsiveness, and local CPU latency on silence/synthetic sine waves. **Synthetic audio testing does NOT prove real-world speech-recognition accuracy or noisy-environment endpointing accuracy.** Mock-based tests verify state-machine transitions and WebSocket/STT lifecycle orchestration deterministically.

### Actual Commands Executed & Results (`ENABLE_LIVE_PROVIDER_TESTS` unset / `false`)
| Command | Result |
|---|---|
| `backend/.venv/bin/pytest tests/test_streaming_vad.py tests/test_ws_vad_stt_integration.py -v -rs` | **`15 passed in 1.51s`** |
| `for i in $(seq 1 15); do .venv/bin/pytest tests/test_ws_vad_stt_integration.py -q || exit 1; done` | **`STRESS_15X_OK` (`15 × 5 = 75/75` passed)** |
| `backend/.venv/bin/pytest tests/test_live_provider_gate.py tests/test_streaming_stt_providers.py tests/test_streaming_stt_router.py tests/test_ws_streaming_stt_integration.py tests/test_ws_voice_integration.py tests/test_session_manager.py tests/test_streaming_protocol_spec.py tests/test_session_store_cas.py -v -rs` | **`93 passed, 2 skipped in 4.28s`** |
| `backend/.venv/bin/pytest -v -rs` | **`228 passed, 4 skipped in 26.66s`** *(all 4 live tests skipped: `Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS`)* |
| `frontend && npm test` | **`24 passed` (2 test files)** |
| `backend/.venv/bin/python backend/scripts/download_silero_vad.py --verify-only` | **`VERIFIED` (size `2204103`, SHA-256 matched)** |
| Secret scan (`rg` over tracked/untracked excluding `.env`, `.git`, `.venv`, `node_modules`, `backend/models/`) | **`SECRET_AUDIT_CLEAN`** |
| `git check-ignore -v backend/models/silero_vad.onnx` | **`.gitignore:56:backend/models/ backend/models/silero_vad.onnx`** |

---

## 10. Known Limitations & Next Milestone Dependencies

- **Real-world acoustic tuning not performed yet:** Thresholds (`0.50` / `0.35` / `96 ms` / `544 ms`) are initial defaults; evaluating false positives from background noise, speaker echo, and Tanglish code-switching requires recorded datasets (M29–M31).
- **No acoustic echo cancellation (AEC) or barge-in trigger yet:** When TTS audio plays simultaneously, speaker echo could trigger VAD speech onset; M25 (barge-in) and M26 (browser AudioWorklet with `echoCancellation: true`) must handle this explicitly.
- **`session.config.vad.barge_in_enabled` deferred:** Documented in `docs/STREAMING_PROTOCOL.md` for M25; currently rejected as unsupported by `EndpointingConfig.with_overrides()`.
- **Pre-`vad.speech_start` `turn_id` continuity:** If a valid `turn_id` is allocated for `vad.speech_start` and the utterance is rejected as `short_utterance_rejected`, that turn number is consumed (monotonic, never reused).
- **Next Milestone (M23):** Grounded LLM token streaming (`GroqResponseStreamer`) consuming `STTTranscriptHandoff` emitted cleanly from M21/M22 while enforcing Tier 1 deterministic vs Tier 2 grounded streaming policy.
