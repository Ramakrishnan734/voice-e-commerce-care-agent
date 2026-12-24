# Milestone 21 — Streaming STT Abstraction, Provider Router & Live Verification Kill-Switch

- **Status:** Completed
- **Date:** `2026-12-23`
- **VoiceCare v2 Progress:** `4 / 18` (`22.22%`) *(VoiceCare v1 remains `17 / 17` = `100.00%` intact at `origin/main` `f3723c9`)*
- **Git State:** Uncommitted (all M18–M21 work preserved locally; no commit or push executed)

---

## 1. Objective, Model Allocation & Scope Boundaries

### Objective
Replace Milestone 20's validated-PCM discard consumer (`_uplink_drain_loop()`) with a real, cancellation-aware **Streaming Speech-to-Text abstraction and capability-aware provider router**, while introducing a fail-safe **master kill-switch (`ENABLE_LIVE_PROVIDER_TESTS=false`)** that makes accidental live external provider API calls impossible during ordinary test execution.

### Gemini-Only Model Allocation
- **Orchestrator & Planning:** `Orchestrator (Neon)` — `Medium`
- **Implementation:** `Gemini Helium` — `Medium`
- **Independent Review (Phase 7):** `Gemini Neon` — `Medium`
- **Claude dependency:** None

### Out of Scope (Deferred to Later Milestones)
The following were intentionally **not** implemented in Milestone 21:
- Silero VAD (ONNX) and voice activity endpointing (M22)
- Grounded streaming LLM response generation / `GroqResponseStreamer` (M23)
- Sentence/clause buffer and streaming TTS (M24)
- Full-duplex playback barge-in (M25)
- Browser `AudioWorklet` and Web Audio playback queue (M26)
- Live latency waterfall UI (M27)
- Tanglish evaluation dataset & 50-call benchmark (M29–M30)
- AWS EC2 HTTPS/WSS deployment (M34)

---

## 2. Architecture & Data Flow

```mermaid
flowchart LR
    C["Browser / WS Client\n(Binary 0x01 PCM16 + JSON v2.0)"]
    WS["WS /api/v1/sessions/{id}/stream\n(ws_voice.py)"]
    SM["StreamingSession\n(session_manager.py)"]
    Q["BoundedAudioQueue\n(maxsize=64, preserves EOS)"]
    R["STTProviderRouter\n(router.py)"]
    SA["Tier A: SarvamSaarasStreamingProvider\n(saaras:v4 WSS, partial + final)"]
    GR["Tier B: GroqWhisperBatchSTTProvider\n(Wraps v1 GroqWhisperSTTService,\nbuffered WAV, final only)"]
    DQ["BoundedDownlinkQueue\n(maxsize=128, fence + cancel_token)"]
    H["STTTranscriptHandoff\n(Hook for M23 LLM Orchestration)"]
    REST["REST POST /api/v1/sessions/{id}/voice\n(v1 GroqWhisperSTTService preserved)"]

    C --> WS --> SM --> Q
    Q --> SM
    SM -- "resolve(provider, mode)" --> R
    R -- "streaming" --> SA
    R -- "batch (explicit or auto fallback only)" --> GR
    SA -- "STTStreamEvent" --> SM
    GR -- "STTStreamEvent" --> SM
    SM -- "transcript.partial / transcript.final\n/ session.error" --> DQ --> WS --> C
    SM -- "on_final_transcript" --> H
    REST -. "coexists independently" .-> GR
```

### Key Architectural Decisions
1. **Honest Tier Separation (No Fake Streaming):** `STTCapabilities` explicitly separates Tier A genuine WebSocket streaming (`SarvamSaarasStreamingProvider`) from Tier B batch REST compatibility (`GroqWhisperBatchSTTProvider`). `GroqWhisperBatchSTTProvider` never emits fabricated `transcript.partial` events.
2. **No Silent Degradation:** `STTProviderRouter.resolve()` raises `STTCapabilityError("streaming_unsupported")` when a caller asks for `streaming` mode against a batch-only provider (`groq`), and raises `STTConfigurationError` when credentials are missing. Falling back from `streaming` to `batch` requires explicit `STT_ALLOW_BATCH_FALLBACK=true` and emits a structured warning (`stt.router.batch_fallback`) plus `fallback_used=True` on `session.ready`.
3. **v1 REST Coexistence:** `backend/app/main.py` keeps the v1 `POST /api/v1/sessions/{id}/voice` endpoint backed by `GroqWhisperSTTService` even when `STT_PROVIDER=sarvam` or `STT_PROVIDER=auto`, without changing `create_stt_service()`'s fail-fast `ValueError` for genuinely unknown providers.
4. **Fail-Safe Live Verification Kill-Switch:** `evaluate_live_provider_gate()` enforces a strict two-level gate (`ENABLE_LIVE_PROVIDER_TESTS=true` **and** a valid non-placeholder API key) before any live test instantiates a provider client or opens a network socket.

---

## 3. STT Provider Capability Matrix

| Provider | Tier | Official Model & Endpoint (Verified Dec 2026) | `supports_streaming_input` | `supports_partial_transcripts` | `supports_final_transcript` | `supports_cancellation` | `supports_language_detection` | `requires_endpoint_signal` | Audio Format & Frame Cap | Languages | Verification Status |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **Sarvam AI Saaras** (`sarvam`) | Tier A (`streaming`) | `saaras:v4` via `wss://api.sarvam.ai/speech-to-text-realtime/ws` (`Api-Subscription-Key` header) | `True` | `True` (`fast` / `balanced`); `False` (`simulated`) | `True` | `True` | `True` | `True` (`manual`); `False` (`vad`) | `pcm_s16le` mono `16000` or `8000` Hz; `SARVAM_MAX_FRAME_BYTES=16_000` B | 24 values (`auto`, `en-IN`, `hi-IN`, `ta-IN`, `or-IN`, `te-IN`, `kn-IN`, `ml-IN`, etc.) | **Mocked tests PASS**; **Live: Blocked** (`SARVAM_API_KEY` not configured & kill-switch `false`) |
| **Groq Whisper** (`groq`) | Tier B (`batch`) | `whisper-large-v3-turbo` via `https://api.groq.com/openai/v1` (wraps v1 `GroqWhisperSTTService`) | `False` | `False` *(never faked)* | `True` | `True` (cancels HTTP task & suppresses late result) | `True` | `True` (buffers until `FLAG_EOS` / `audio.input.end`) | `pcm_s16le` mono `16000` or `8000` Hz wrapped to WAV; bounded at `960_000` B (30 s @ 16 kHz) | `en`, `ta`, `hi`, `auto` | **Mocked tests PASS**; **Live: Skipped** by `ENABLE_LIVE_PROVIDER_TESTS=false` *(even though `$GROQ_API_KEY` is present in VM)* |

*Note: No TTFA, WER, CER, or live streaming latency claims are made in Milestone 21. Live provider measurements are deferred to the benchmark milestones once credentials and datasets are ready.*

---

## 4. Files Created and Modified

### New Files Created
| Filepath | Key Classes / Functions | Responsibility |
|---|---|---|
| `backend/app/core/live_provider_gate.py` | `LiveProviderGateResult`, `parse_strict_bool_switch()`, `is_valid_api_key()`, `evaluate_live_provider_gate()`, `require_live_provider()` | Fail-safe two-level live provider verification gate (strict `'true'`/`'false'` parsing, placeholder key rejection, immediate `pytest.skip` before client creation) |
| `backend/app/services/streaming/stt/events.py` | `AudioFormatSpec`, `STTCapabilities`, `STTSessionStartedEvent`, `STTPartialTranscriptEvent`, `STTFinalTranscriptEvent`, `STTErrorEvent`, `STTSessionEndedEvent`, `STTStreamEvent`, `STTTranscriptHandoff`, `STTConfigurationError`, `STTCapabilityError` | Provider-independent capability metadata, normalized STT events, typed M23 handoff contract, and configuration/capability errors |
| `backend/app/services/streaming/stt/base.py` | `STTSessionConfig`, `StreamingSTTSession` (ABC), `StreamingSTTProvider` (ABC), `pcm16_to_wav_bytes()` | Abstract provider/session lifecycle contracts and strict even-byte Int16 PCM-to-RIFF/WAVE conversion |
| `backend/app/services/streaming/stt/__init__.py` | Re-exports STT interfaces, events, errors, and router symbols | Public package interface (kept free of `session_manager` imports to avoid circular dependencies) |
| `backend/app/services/streaming/stt/providers/__init__.py` | Re-exports `SarvamSaarasStreamingProvider`, `SarvamSaarasStreamingSession`, `GroqWhisperBatchSTTProvider`, `GroqWhisperBatchSTTSession` | Provider adapter package exports |
| `backend/app/services/streaming/stt/providers/sarvam.py` | `SarvamSaarasStreamingProvider`, `SarvamSaarasStreamingSession`, `_chunk_pcm_even()`, `SARVAM_DEFAULT_WS_URL`, `SARVAM_MAX_FRAME_BYTES` | Tier A Sarvam Saaras v4 Realtime WebSocket adapter (`Api-Subscription-Key` header only, even-byte chunking <= `16_000` B, manual `speech_start`/`speech_end` & `vad` `flush`, duplicate final dedup by `utterance_idx`, PII sanitization via `sanitize_log_text()`, connect/final timeouts, watchdog task attached to `cancel_token`, shielded `close()`) |
| `backend/app/services/streaming/stt/providers/groq_whisper.py` | `GroqWhisperBatchSTTProvider`, `GroqWhisperBatchSTTSession` | Tier B adapter wrapping v1 `GroqWhisperSTTService` with bounded `bytearray` cap (`stt_buffer_limit_reached`), zero partial transcripts, task cancellation, and sentinel ordering after final/ended enqueue |
| `backend/app/services/streaming/stt/router.py` | `STTRouteDecision`, `STTProviderRouter`, `create_stt_provider_router()` | Configuration-driven routing, capability enforcement, zero silent streaming->batch fallback, explicit `STT_ALLOW_BATCH_FALLBACK` warning path, secret-free `list_capabilities()` |
| `backend/tests/test_live_provider_gate.py` | 17 test cases (incl. 10 parametrized invalid switch values & 4-test zero-call spy) | Proves all kill-switch invariants, strict config validation, production prohibition, and zero client instantiation / network calls when disabled |
| `backend/tests/test_streaming_stt_providers.py` | 4 mocked tests + 2 kill-switch-gated live smoke tests | Verifies honest capabilities, WAV wrapping, Sarvam header/chunking/sanitization/dedup/errors/timeouts/cancel, and Groq batch buffering/cap/error/cancel |
| `backend/tests/test_streaming_stt_router.py` | 4 router unit tests | Verifies streaming preference, batch-only rejection, missing-key rejection, explicit fallback logging, auto/batch resolution, and secret-free capability listing |
| `backend/tests/test_ws_streaming_stt_integration.py` | 9 WS integration tests (real Redis & Postgres, mocked Sarvam WS / Groq HTTP) | Verifies streaming partial/final/handoff, batch zero-partials + EOS finalization, incompatible mode rejection, `response.cancel` late-event suppression, concurrent typed OTP cancellation + REST `/voice` coexistence, `DELETE /sessions/{id}` cleanup, disconnect during connect/streaming, timeout/network/malformed/duplicate final handling, and bounded uplink queue EOS preservation |

### Modified Files
| Filepath | Key Changes |
|---|---|
| `backend/app/core/config.py` | Added `stt_mode`, `stt_allow_batch_fallback`, `stt_max_utterance_audio_bytes=960_000`, `sarvam_api_key`, `sarvam_stt_*`, and `enable_live_provider_tests=False` with strict `@field_validator`; extended `validate_security_config()` to validate STT settings and forbid `ENABLE_LIVE_PROVIDER_TESTS=true` in production |
| `backend/app/main.py` | Preserves v1 REST `/voice` `GroqWhisperSTTService` when `STT_PROVIDER` is `"sarvam"` or `"auto"` (`model_copy(update={"stt_provider": "groq"})`); creates `stt_router` reusing `stt_service`, attaches `fastapi_app.state.stt_router`, and passes `stt_router` into `StreamingSessionManager` |
| `backend/app/services/streaming/lifecycle.py` | Added `cancel_token: Optional[TurnCancellationToken] = None` to `DownlinkItem`; enforced `cancel_token.is_cancelled` in `BoundedDownlinkQueue.enqueue()` and `purge_stale()` |
| `backend/app/services/streaming/session_manager.py` | Integrated `stt_router` & `on_final_transcript`; replaced `_uplink_drain_loop()` with `_uplink_audio_consumer_loop()` & `_consume_stt_events()`; added `_pending_stt_cleanup_tokens` & `_run_pending_stt_cleanups()`; added `cancel_token` final pre-write check in `_downlink_sender_loop()`; emitted normative `transcript.partial`, deduplicated `transcript.final`, and `session.error`; populated `session.ready` with honest `stt_provider`, `stt_mode`, `stt_streaming`, `stt_fallback_used`; updated `session.end`, `request_close()`, `cancel_active_response()`, `async _handle_session_config()`, and `cleanup()` for deterministic cancellation and shielded close |
| `backend/tests/test_stt.py` | Replaced `@pytest.mark.skipif` on `test_groq_whisper_live_smoke()` with `require_live_provider(provider_name="groq", api_key_env_var="GROQ_API_KEY")` |
| `backend/tests/test_tts.py` | Replaced `@pytest.mark.skipif` on `test_elevenlabs_tts_live_smoke()` with `require_live_provider(provider_name="elevenlabs", api_key_env_var="ELEVENLABS_API_KEY")` |
| `.env.example` | Added M21 STT router & Sarvam settings (placeholder key only) and `ENABLE_LIVE_PROVIDER_TESTS=false` |
| `docs/PROJECT_STATUS.md` | Updated VoiceCare v2 tracker to `4 / 18` (`22.22%`), current position, test counts, and kill-switch documentation while preserving v1 `17 / 17` and M18–M20 intact |

---

## 5. Audio Lifecycle, Protocol Conformance, Cancellation & Bounded Memory

### Normative JSON Control Envelopes (`docs/STREAMING_PROTOCOL.md` v2.0)
- **`session.ready`** (honest negotiated capabilities): includes `stt_provider`, `stt_mode`, `stt_streaming` (`True` only when a Tier A streaming provider is active), and `stt_fallback_used`.
- **`transcript.partial`**: `{text, provider, latency_ms, is_sanitized: true}` — emitted only by Tier A streaming providers (`Sarvam`).
- **`transcript.final`**: `{text, language, duration_seconds, is_valid, failure_reason?, stt_ms, is_sanitized: true}` — deduplicated per `turn_id`.
- **`STTTranscriptHandoff`**: immutable dataclass saved to `StreamingSession.last_transcript_handoff` and passed to optional `on_final_transcript` callback (explicit hook for Milestone 23 LLM orchestration).

### Bounded Memory Limits
- Uplink WebSocket audio queue: `ws_uplink_queue_size = 64` frames (drop-oldest non-EOS; preserves `FLAG_EOS`).
- Downlink WebSocket queue: `ws_downlink_queue_size = 128` items (control frames prioritized; stale items purged).
- Sarvam outbound chunk cap: `SARVAM_MAX_FRAME_BYTES = 16_000` bytes (500 ms @ 16 kHz mono PCM16, sliced on even sample boundaries).
- Sarvam inbound event queue: `_EVENT_QUEUE_MAXSIZE = 128` (drops oldest under pressure).
- Groq batch utterance buffer: `stt_max_utterance_audio_bytes = 960_000` bytes (30 s @ 16 kHz mono PCM16; emits recoverable `stt_buffer_limit_reached` error without crashing).
- Groq batch event queue: `maxsize = 16`.

### Cancellation Propagation & Deterministic Cleanup
- **Per-turn `TurnCancellationToken`:** Created per utterance (`turn-001`, `turn-002`, ...) with `stt_gen = generation_fence.active_generation_id`. Attached to:
  - `start_task` (cancels pending provider connect on `response.cancel`, `session.config` switch, OTP submission, or disconnect)
  - `consumer_task` (`_consume_stt_events`)
  - Provider background tasks (`_recv_task` and `_final_timer_task` in Sarvam; `_transcribe_task` in Groq)
- **Why `fenced=(stt_gen >= 1)` + `cancel_token`:** `GenerationFence(initial=0).allows(0)` returns `False` by design, so generation-0 transcripts pass `fenced=False` paired with `cancel_token=stt_token` for exact turn-level cancellation across `BoundedDownlinkQueue.enqueue()`, `purge_stale()`, and `_downlink_sender_loop()`'s final pre-wire check.
- **Zero-Loss Cleanup Queue (`_pending_stt_cleanup_tokens`):** `_cancel_inflight_stt_tokens(reason)` synchronously cancels active/in-flight tokens and appends them to `_pending_stt_cleanup_tokens`. `_run_pending_stt_cleanups()` awaits every registered cleanup hook exactly once in `cancel_active_response()`, `async _handle_session_config()` (when route changes mid-stream), and shielded `cleanup()` — guaranteeing provider sockets/tasks close even when `request_close(emit_ended=True)` (e.g., `DELETE /sessions/{id}`) or `session.end` ran synchronously beforehand.
- **EOS Detach Semantics:** On `FLAG_EOS`, `_active_stt_session` is detached so a subsequent utterance can open `turn-(N+1)` while the finalizing turn's token remains tracked in `_inflight_stt_tokens` until `_consume_stt_events()` exits and calls `_close_stt_session_safely()`.

---

## 6. Configuration & Live Provider Verification Kill-Switch

### Configuration Variables (`.env.example` / `app/core/config.py`)
| Variable | Default | Notes |
|---|---|---|
| `STT_PROVIDER` | `groq` | `groq`, `sarvam`, or `auto` |
| `STT_MODE` | `auto` | `auto`, `streaming`, or `batch` |
| `STT_ALLOW_BATCH_FALLBACK` | `false` | Must be explicitly `true` to allow `streaming` -> `batch` fallback (logs warning) |
| `STT_MAX_UTTERANCE_AUDIO_BYTES` | `960000` | Max buffered bytes per utterance in Tier B batch adapter (`>= 1024`) |
| `SARVAM_API_KEY` | unset *(placeholder in `.env.example`)* | Sent only in `Api-Subscription-Key` header; never in URL or logs |
| `SARVAM_STT_WS_URL` | `wss://api.sarvam.ai/speech-to-text-realtime/ws` | Verified Dec 2026 realtime streaming endpoint |
| `SARVAM_STT_MODEL` | `saaras:v4` | Validated against `("saaras:v4", "saaras:v3-realtime")` |
| `SARVAM_STT_LANGUAGE` | `auto` | BCP-47 code or `"auto"` |
| `SARVAM_STT_MODE` | `codemix` | `transcribe`, `translate`, `verbatim`, `translit`, or `codemix` |
| `SARVAM_STT_STREAM_TYPE` | `fast` | `fast`, `balanced`, or `simulated` |
| `SARVAM_STT_ENDPOINTING` | `manual` | `manual` or `vad` |
| `SARVAM_STT_CONNECT_TIMEOUT_SECONDS` | `5.0` | Positive float |
| `SARVAM_STT_FINAL_TIMEOUT_SECONDS` | `8.0` | Positive float |
| `ENABLE_LIVE_PROVIDER_TESTS` | **`false`** | Master fail-safe kill-switch (strict `'true'`/`'false'` only; forbidden in `production`) |

### Two-Level Fail-Safe Kill-Switch Semantics
A live provider test runs **only** when **both** conditions are satisfied:
1. `ENABLE_LIVE_PROVIDER_TESTS=true` (strictly `'true'`/`'false'`, case-insensitive; invalid strings like `'1'`, `'yes'`, `'on'` fail safely and raise `ValidationError` in `Settings`).
2. The provider's required API key env var is set to a non-empty, non-placeholder value (`is_valid_api_key()`).

Expected exact skip reasons:
- Switch unset or `false` (even if API key exists): `Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS`
- Switch invalid: `Live provider verification disabled: invalid ENABLE_LIVE_PROVIDER_TESTS value (expected 'true' or 'false')`
- Switch `true` but key missing/placeholder: `Skipped: SARVAM_API_KEY not configured` / `Skipped: GROQ_API_KEY not configured` / `Skipped: ELEVENLABS_API_KEY not configured`

**Cost & Network Implications:** Enabling `ENABLE_LIVE_PROVIDER_TESTS=true` triggers real billable outbound HTTP/WebSocket calls to external APIs (`api.groq.com`, `api.sarvam.ai`, `api.elevenlabs.io`). Never enable it in CI, Docker defaults, or production (`validate_security_config()` raises `RuntimeError` when `APP_ENV=production` and `ENABLE_LIVE_PROVIDER_TESTS=true`).

### Safe Temporary Live Verification Commands (User-Run Only)
```bash
# 1. Groq Whisper (v1 REST + v2 batch adapter) — incurs Groq usage
cd backend && ENABLE_LIVE_PROVIDER_TESTS=true .venv/bin/pytest \
  tests/test_stt.py::test_groq_whisper_live_smoke \
  tests/test_streaming_stt_providers.py::test_groq_batch_streaming_adapter_live_smoke -v

# 2. Sarvam AI Saaras v4 Realtime — requires SARVAM_API_KEY; incurs Sarvam usage
cd backend && ENABLE_LIVE_PROVIDER_TESTS=true SARVAM_API_KEY="<your-key>" .venv/bin/pytest \
  tests/test_streaming_stt_providers.py::test_sarvam_realtime_stt_live_smoke -v

# 3. ElevenLabs TTS — requires ELEVENLABS_API_KEY; incurs ElevenLabs usage
cd backend && ENABLE_LIVE_PROVIDER_TESTS=true ELEVENLABS_API_KEY="<your-key>" .venv/bin/pytest \
  tests/test_tts.py::test_elevenlabs_tts_live_smoke -v

# 4. Restore disabled state (default shell / .env)
unset ENABLE_LIVE_PROVIDER_TESTS
# Confirm .env has ENABLE_LIVE_PROVIDER_TESTS=false (or omit the variable completely)
```
*(Never paste or commit real API keys into `.env.example`, docs, logs, or Git history.)*

---

## 7. Phase 7 Independent Review Findings & Resolutions

Reviewed independently by `Gemini Neon (Medium)`. All 5 findings were fixed and verified before closing Milestone 21:

1. **Startup Crash with `STT_PROVIDER=sarvam|auto` (`backend/app/main.py`):**
   - *Finding:* v1 `create_stt_service()` raises `ValueError: Unsupported STT_PROVIDER: sarvam`, breaking all 6 Sarvam WS integration tests and preventing server boot when `STT_PROVIDER=sarvam|auto`.
   - *Resolution:* Instantiated v1 REST `/voice` `GroqWhisperSTTService` using `app_settings.model_copy(update={"stt_provider": "groq"})` when `stt_provider` is `"sarvam"` or `"auto"`, while preserving `create_stt_service()`'s `ValueError` for genuinely unknown providers.
2. **Dropped Provider Cleanup After Synchronous Pre-Cancel (`backend/app/services/streaming/session_manager.py`):**
   - *Finding:* When `request_close(emit_ended=True)` (e.g., `DELETE /sessions/{id}`) or `session.end` cancelled in-flight STT tokens synchronously, `_inflight_stt_tokens` became empty before `cleanup()` ran, so `stt_tok.run_cleanups()` was skipped.
   - *Resolution:* Added `_pending_stt_cleanup_tokens` and `_run_pending_stt_cleanups()`, draining all pending cleanups exactly once in `cancel_active_response()`, `_handle_session_config()`, and shielded `cleanup()`.
3. **Teardown `CancelledError` Swallowed When `stt_token` Pre-Cancelled (`backend/app/services/streaming/session_manager.py`):**
   - *Finding:* Inside `_uplink_audio_consumer_loop()` around `await start_task`, checking only `if not stt_token.is_cancelled: raise` could swallow task cancellation during `cleanup()` if `stt_token` was already marked cancelled.
   - *Resolution:* Re-raise `CancelledError` whenever `self._cleaned_up`, `self.state in (ENDED, CLOSED)`, or `not stt_token.is_cancelled`.
4. **Mid-Stream `session.config` Route Change Left Old STT Active (`backend/app/services/streaming/session_manager.py`):**
   - *Finding:* Switching `stt_provider`/`stt_mode` via `session.config` did not cancel in-flight STT sessions from the previous route.
   - *Resolution:* Made `_handle_session_config()` `async`, compared `prev_route` vs `self._stt_route`, and called `_cancel_inflight_stt_tokens("config_changed")` + `await _run_pending_stt_cleanups()`.
5. **Unattached Sarvam Timeout Watchdog & Incomplete Kill-Switch Spy Coverage:**
   - *Resolution:* Attached `self._final_timer_task` to `self._cancel_token` in `backend/app/services/streaming/stt/providers/sarvam.py`. Expanded `test_disabled_live_tests_skip_without_client_instantiation_or_network()` in `backend/tests/test_live_provider_gate.py` to cover all 4 live smoke tests plus `websockets.connect`, `SarvamSaarasStreamingProvider`, and `GroqWhisperSTTService`. Aligned `test_ws_streaming_stt_integration.py` assertions (`stt_network_error`, consuming `stt_invalid_response` prior to `transcript.final`).

---

## 8. Test Commands & Verified Results

All commands executed with `ENABLE_LIVE_PROVIDER_TESTS` unset (default `false`):

| Suite | Command | Result |
|---|---|---|
| Focused M21 suite | `cd backend && .venv/bin/pytest tests/test_live_provider_gate.py tests/test_streaming_stt_providers.py tests/test_streaming_stt_router.py tests/test_ws_streaming_stt_integration.py -v -rs` | **`34 passed, 2 skipped in 2.19s`** |
| M20 + v1 STT/TTS + Auth/OTP | `cd backend && .venv/bin/pytest tests/test_streaming_protocol_spec.py tests/test_streaming_lifecycle.py tests/test_session_store_cas.py tests/test_session_manager.py tests/test_ws_voice_integration.py tests/test_streaming_observability.py tests/test_stt.py tests/test_tts.py tests/test_otp_security.py tests/test_otp_foundation.py tests/test_auth_agent.py -v -rs` | **`111 passed, 2 skipped in 7.28s`** |
| Full backend suite | `cd backend && .venv/bin/pytest -v -rs` | **`213 passed, 4 skipped in 22.57s`** |
| Full frontend suite | `cd frontend && npm test` | **`24 passed (24) in 1.03s`** |

Exact skip summary from full backend run (`-rs`):
```text
SKIPPED [4] app/core/live_provider_gate.py:121: Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS
```
The 4 skipped live external provider tests are:
1. `tests/test_stt.py::test_groq_whisper_live_smoke`
2. `tests/test_tts.py::test_elevenlabs_tts_live_smoke`
3. `tests/test_streaming_stt_providers.py::test_sarvam_realtime_stt_live_smoke`
4. `tests/test_streaming_stt_providers.py::test_groq_batch_streaming_adapter_live_smoke`

Zero live external API calls occurred during Milestone 21 verification.

---

## 9. Known Limitations, Live Blockers & Next Milestone Dependencies

### Known Limitations & Live Blockers
- **Sarvam AI Saaras v4 Live Verification Blocked:** `SARVAM_API_KEY` is not configured in the environment. Protocol conformance is verified against official Dec 2026 documentation using mocked WebSocket transports (`_FakeSarvamWS`); live accuracy, latency, and code-switch behavior remain unmeasured.
- **Groq Live Smoke Skipped by Kill-Switch:** `$GROQ_API_KEY` exists in the VM, but `ENABLE_LIVE_PROVIDER_TESTS=false` intentionally blocked live execution during M21.
- **ElevenLabs TTS Live Smoke Skipped:** `ELEVENLABS_API_KEY` is unset and `ENABLE_LIVE_PROVIDER_TESTS=false`.
- **No End-of-Turn VAD Yet:** In Milestone 21, streaming utterances finalize via explicit `audio.input.end` / `FLAG_EOS` (or Sarvam's optional `endpointing=vad`). Local Silero VAD ONNX endpointing and acoustic barge-in onset detection arrive in **Milestone 22**.
- **No Live LLM/TTS Streaming Dispatch Yet:** `STTTranscriptHandoff` is stored and passed to `on_final_transcript`, ready for **Milestone 23** (`GroqResponseStreamer`) and **Milestone 24** (streaming TTS).
- **In-Process Registry Only:** `ActiveStreamRegistry` remains single-worker in-process; multi-worker horizontal scaling requires Redis Pub/Sub control signaling in a later hardening milestone.

### Dependencies Provided to Milestone 22 & 23
- **Milestone 22 (Silero VAD ONNX & Endpointing):** Hooks directly into `_uplink_audio_consumer_loop()` in `backend/app/services/streaming/session_manager.py` ahead of `stt_session.send_audio()` to drive `speech_start`/`speech_end` framing and `FLAG_EOS` finalization.
- **Milestone 23 (`GroqResponseStreamer` & Dual-Mode Turn Wiring):** Consumes `STTTranscriptHandoff` via `on_final_transcript` callback in `StreamingSessionManager` with `session_id`, `turn_id`, `generation_id`, `provider`, `mode`, `text`, `is_valid`, and `stt_ms`.
