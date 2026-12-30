# Milestone 28 — Implementation Report

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent`
> **Branch:** `main`
> **Baseline HEAD (`origin/main`):** `cfad5502c70766f2da40ebcbd6c0e285bd383c87` (M27 published & remote-verified)
> **Pre-Implementation Backup:** `m28_pre_impl_backup_20261230T073908Z.tar.gz` (`56` files, `178,959` bytes, `SHA-256: 9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8`)
> **Architecture Review Gate:** `PASS — 0C/0H/0M/3L` (`b2df4a33a2c34ab63e2213015e2f74e0`, `research` subagent `Model="pro"`)
> **Final Implementation Audit:** `PASS — 0C/0H/0M/1L` (`b0c948a4f117ad2d32e217f7c160e7e3`, `research` subagent `Model="pro"`)
> **New Dependencies:** `0` (`backend/requirements.txt`, `frontend/package.json`, `frontend/package-lock.json` untouched)
> **Live Provider Verification:** `LIVE-VERIFIED: NONE` (`ENABLE_LIVE_PROVIDER_TESTS=false`)

---

## 1. Executive Summary

Milestone 28 transforms VoiceCare v2's STT, LLM, and TTS streaming layers into a typed, capability-aware, pluggable provider adapter matrix without changing the WebSocket v2.0 wire protocol, adding dependencies, or modifying protected frontend/backend contracts. All work is additive on top of the M27 baseline (`cfad5502c70766f2da40ebcbd6c0e285bd383c87`) and passed Phase 4 architecture review (3 rounds) and Phase 9 implementation audit (4 rounds) with zero Critical, High, or Medium findings remaining.

Key delivered capabilities:
- Shared provider matrix core: 8-step normalized error taxonomy, SSRF/URL validators, secret redaction, dynamic `ProviderCapabilityRegistry`, monotonic `TimeoutBudget`, bounded pre-output `RetryPolicy`, opt-in lease-based `ProviderCircuitBreaker` / `ProviderCircuitRegistry` (`enabled=False` default), and offline/triple-gated-live adapter benchmark harness.
- Safe configuration, logging, and kill-switch hardening across `config.py`, `logging.py`, and `live_provider_gate.py` with fail-closed validation and placeholder key detection.
- Adapter matrix additions: `MockStreamingSTTProvider` (non-prod only), `OpenAICompatibleResponseStreamer` (SSE, zero tool keys, redirect rejection, byte caps, pre-output retry), `LLMProviderRouter`, `SarvamBulbulStreamingTTSProvider` (`bulbul:v4-flash` WS, `linear16` 8k/16k/24k + `mp3` 22050, close-on-barge-in, non-evicting bounded queue), and router/coordinator/session/lifespan wiring.
- Non-protected M27 observability extension propagating `openai_compatible`, `openai`, and `gemini` LLM provider tokens into the latency waterfall (`latencySchema.js`, `latencyTracker.js`, `latencyWaterfall.js`).

---

## 2. File Inventory (40 Files Total in M28 Publication)

### 2.1 New Backend Implementation Files (9 files, 3,478 lines)

| File | Lines | Purpose |
|---|---|---|
| `backend/app/services/streaming/providers/__init__.py` | 81 | Re-exports of shared provider matrix primitives |
| `backend/app/services/streaming/providers/errors.py` | 538 | `NormalizedProviderError`, `ProviderCircuitOpenError`, 8-step `normalize_provider_error()`, `sanitize_provider_error_message()`, `parse_retry_after_seconds()`, `validate_openai_compat_base_url()`, `validate_sarvam_tts_ws_url()` |
| `backend/app/services/streaming/providers/capabilities.py` | 279 | `VerificationTier`, `ProviderMetadata`, `CommonCapabilitySummary`, `ProviderCapabilityRecord`, `ProviderCapabilityRegistry` (lazy imports for cycle-free standalone TTS imports) |
| `backend/app/services/streaming/providers/resilience.py` | 416 | `TimeoutBudget`, `RetryPolicy`, `execute_with_retry()`, `ProviderCircuitBreaker`, `CircuitPermit`, `ProviderCircuitRegistry` |
| `backend/app/services/streaming/providers/benchmark.py` | 340 | `BenchmarkConfig`, `MetricStats` (nearest-rank), `run_offline_adapter_benchmark()`, triple-gated `run_opt_in_live_benchmark()` |
| `backend/app/services/streaming/stt/providers/mock.py` | 243 | `MockStreamingSTTProvider` & `MockStreamingSTTSession` (non-prod only) |
| `backend/app/services/streaming/llm/openai_compatible_streamer.py` | 540 | `OpenAICompatibleResponseStreamer` (`ALLOWED_OPENAI_COMPAT_ALIASES`, zero tools, `follow_redirects=False`, bounded SSE, pre-output retry) |
| `backend/app/services/streaming/llm/router.py` | 130 | `LLMRouteDecision`, `LLMConfigurationError`, `LLMCapabilityError`, `LLMProviderRouter`, `create_llm_provider_router()` |
| `backend/app/services/streaming/tts/providers/sarvam.py` | 911 | `SarvamBulbulStreamingTTSProvider`, `SarvamBulbulStreamingTTSSession`, `SARVAM_TTS_SUPPORTED_LANGUAGES`, `normalize_sarvam_tts_language()`, `_NoRedirectWebSocketsConnect` |

### 2.2 Modified Tracked Files (15 files, `+1,071 / -116`)

| File | Diff Stat | Summary |
|---|---|---|
| `backend/app/core/config.py` | `+115/-` | M28 provider settings, allowlists, URL/bounds validators, prod mock blocks |
| `backend/app/core/live_provider_gate.py` | `+3` | Placeholder keys (`your_openai_api_key_here`, `your_gemini_api_key_here`, `your_openai_compat_api_key_here`) |
| `backend/app/core/logging.py` | `+5` | Sensitive key additions (`openai_compat_api_key`, `openai_api_key`, `gemini_api_key`, `x-goog-api-key`, `x_goog_api_key`) |
| `backend/app/main.py` | `+218/-` | `STT_PROVIDER=mock` startup fix (`("sarvam", "auto", "mock")`), registry/router/circuit wiring, lifespan cleanup |
| `backend/app/services/streaming/llm/coordinator.py` | `+401/-` | `llm_router` & `circuit_registry` integration, pre-emit resolution, Tier 1/2 `provider` emission, TTS `CircuitPermit` lifecycle |
| `backend/app/services/streaming/llm/events.py` | `+4` | `llm_quota_exhausted`, `llm_protocol_error`, optional `retry_after_seconds` |
| `backend/app/services/streaming/session_manager.py` | `+296/-` | `_validate_llm_route()`, `session.ready.llm_provider`, conditional TTS voice carry-over on switch, STT `CircuitPermit` ownership transfer |
| `backend/app/services/streaming/stt/router.py` | `+38/-` | Optional `circuit_registry` (`check_not_open`) and non-prod `mock_provider` |
| `backend/app/services/streaming/tts/events.py` | `+10` | `tts_quota_exhausted`, `retry_after_seconds`, `sample_rate_by_codec`, `sample_rate_for_codec()` |
| `backend/app/services/streaming/tts/router.py` | `+43/-` | Per-provider default voice IDs, `circuit_registry` (`check_not_open`), `sample_rate_for_codec()`, `sarvam_provider` |
| `backend/tests/test_live_provider_gate.py` | `+10` | Placeholder key gate assertions |
| `frontend/src/observability/latencySchema.js` | `+2/-` | Extend `PROVIDER_RE` with `openai_compatible`, `openai`, `gemini` |
| `frontend/src/observability/latencyTracker.js` | `+2` | Forward `provider` on `llm.response_start` & `llm.response_end` |
| `frontend/src/observability/latencyWaterfall.js` | `+2/-` | Populate `providers.llm` from `llmStart`/`llmEnd`/`wfMeta` |
| `frontend/src/observability/latencyWaterfall.test.js` | `+38` | M28 `PROVIDER_RE` and `providers.llm` propagation test |

### 2.3 New Backend Test Files (5 files, 3,604 lines)

- `backend/tests/test_provider_matrix_contracts.py` (`482` lines)
- `backend/tests/test_provider_resilience.py` (`758` lines)
- `backend/tests/test_openai_compatible_llm.py` (`1,121` lines)
- `backend/tests/test_sarvam_streaming_tts.py` (`1,083` lines)
- `backend/tests/test_provider_benchmark.py` (`160` lines)

### 2.4 Documentation Files (10 M28 milestone docs + `docs/PROJECT_STATUS.md`)

- Phase 1–5 design/planning: `28-provider-research-matrix.md`, `28-provider-selection-decision.md`, `28-provider-adapter-matrix-architecture.md`, `28-provider-adapter-matrix-implementation-plan.md`, `28-provider-resilience-design.md`, `28-provider-benchmark-methodology.md`
- Phase 9 closing docs: `28-implementation-report.md`, `28-test-report.md`, `28-independent-audit-report.md`, `28-remediation-ledger.md`
- Updated status ledger: `docs/PROJECT_STATUS.md`

---

## 3. Protected Paths Verification

Zero edits (`git diff --name-only` returned empty) across all protected paths:

| Protected Path | Status |
|---|---|
| `frontend/package.json` | Untouched |
| `frontend/package-lock.json` | Untouched |
| `frontend/src/hooks/useVoiceRecorder.js` | Untouched |
| `frontend/src/styles/tokens.css` | Untouched |
| `frontend/src/audio/**` | Untouched |
| `frontend/src/App.jsx` | Untouched |
| `docs/STREAMING_PROTOCOL.md` | Untouched |
| `backend/requirements.txt` | Untouched |

---

## 4. Safe Defaults, Security Guarantees & Backup Preservation

- `ENABLE_LIVE_PROVIDER_TESTS=false` (6 live external provider smoke tests remain opt-in skipped; zero external calls).
- `PROVIDER_CIRCUIT_BREAKER_ENABLED=false` (opt-in only; zero silent cross-provider failover; zero mid-stream WS retries).
- Production mock providers blocked by `validate_security_config()`.
- SSRF protections enforce HTTPS/WSS in production and reject localhost/private/link-local/NAT64 `64:ff9b::/96`/multicast IPs, credentials in URLs, query strings, fragments, and CRLF injection; redirects refused on both OpenAI-compatible SSE (`follow_redirects=False`) and Sarvam TTS WS (`_NoRedirectWebSocketsConnect`).
- Secret redaction strips OSC ANSI sequences, prevents splitting `[REDACTED]` on truncation, and masks OpenAI-compatible/OpenAI/Gemini keys.
- Verified pre-existing backups outside the repository remain intact and unchanged:
  - `m26_pre_impl_backup_20261226T134843Z.tar.gz` — `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb`
  - `m26_remediation_backup_20261227T141312Z.tar.gz` — `96dccea803c5b423047d78282d284c09abe928ec12619eefb9e6cbefdf82cc49`
  - `m27_pre_impl_backup_20261228T053811Z.tar.gz` — `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357`
  - `m28_pre_impl_backup_20261230T073908Z.tar.gz` — `9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8`

---

## 5. Known Limitations & Preserved Prior Deferred Items

- **`LIVE-VERIFIED: NONE`:** Live Groq, Sarvam, OpenAI-compatible, Gemini, and ElevenLabs endpoints were not called during M28.
- **Accepted non-blocking M28 Low item:** `M28-IMPL-R4-L1` (4 unused `F401` imports — see [28-remediation-ledger.md](28-remediation-ledger.md)).
- **Preserved prior deferred Low items (unchanged; not claimed closed by M28):**
  - M26: `M26-PR-L1`, `M26-PR-L2`, `M26-PR-L3`
  - M27: `M27-AUD-R3-L1`, `M27-AUD-R3-L2`, `M27-AUD-R3-L3`
  - Hardware/browser checks in headless VM remain `NOT RUN / BLOCKED`.
