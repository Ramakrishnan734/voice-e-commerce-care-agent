# Milestone 28 — Provider Adapter Matrix Implementation Plan

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Baseline HEAD:** `cfad5502c70766f2da40ebcbd6c0e285bd383c87`
> **Architecture Gate:** `PHASE 4 PASSED (b2df4a33a2c34ab63e2213015e2f74e0 — 0C/0H/0M/3L)`
> **Backup Archive:** `m28_pre_impl_backup_20261230T073908Z.tar.gz` (`SHA-256: 9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8`)
> **Dependency Policy:** Zero new Python or npm dependencies (`backend/requirements.txt` and `frontend/package.json` untouched).

---

## 1. Protected Paths (Zero Edits)
- `frontend/package.json`, `frontend/package-lock.json`
- `frontend/src/hooks/useVoiceRecorder.js`
- `frontend/src/styles/tokens.css`
- `frontend/src/audio/**`
- `frontend/src/App.jsx`
- `docs/STREAMING_PROTOCOL.md`
- `backend/requirements.txt`

## 2. Exact File & Symbol Map (Dependency Order)

### Layer A — Shared Core (`backend/app/services/streaming/providers/`)
1. `__init__.py` — Clean re-exports of shared provider matrix primitives.
2. `errors.py` — `NormalizedProviderError`, `ProviderCircuitOpenError`, `RETRYABLE_CATEGORIES`, `NON_RETRYABLE_CATEGORIES`, `sanitize_provider_error_message()`, `parse_retry_after_seconds()`, `normalize_provider_error()` (8-step precedence incl. `M28-ARCH-R3-L2`), `validate_openai_compat_base_url()` (incl. `M28-ARCH-R3-L1` `ip.is_multicast`), `validate_sarvam_tts_ws_url()`.
3. `capabilities.py` — `VerificationTier` (5 tiers incl. `"unverified"`), `ProviderMetadata`, `CommonCapabilitySummary`, `ProviderCapabilityRecord`, `ProviderRegistryValidationError`, `ProviderCapabilityRegistry` (dynamic `is_configured_fn` / `circuit_state_fn` on read).
4. `resilience.py` — `TimeoutBudget`, `RetryPolicy`, `execute_with_retry()`, `ProviderCircuitBreaker`, `CircuitPermit`, `ProviderCircuitRegistry` (`enabled=False` default, read-only `check_not_open()` vs lease-based `acquire_permit()`).
5. `benchmark.py` — `BenchmarkConfig`, `MetricStats` (nearest-rank), `run_offline_adapter_benchmark()` (`"LOCAL ADAPTER BENCHMARK — NOT LIVE PROVIDER LATENCY"`), `run_opt_in_live_benchmark()` (triple-gated).

### Layer B — Core Config, Logging & Kill-Switch
6. `backend/app/core/logging.py` — Add `openai_compat_api_key`, `openai_api_key`, `gemini_api_key`, `x-goog-api-key`, `x_goog_api_key` to `_SENSITIVE_KEY_NAMES`.
7. `backend/app/core/live_provider_gate.py` — Add `your_openai_api_key_here`, `your_gemini_api_key_here`, `your_openai_compat_api_key_here` to `_PLACEHOLDER_API_KEYS`.
8. `backend/app/core/config.py` — Add safe default settings for `llm_provider`, `openai_compat_*`, `sarvam_tts_*`, and `provider_circuit_*`; validate all allowlists, URLs, numeric/bool bounds, and production mock blocks in `validate_security_config()`.

### Layer C — Layer Adapters & Routers
9. `backend/app/services/streaming/stt/providers/mock.py` — `MockStreamingSTTProvider` & `MockStreamingSTTSession` (non-prod only).
10. `backend/app/services/streaming/stt/router.py` — Optional `circuit_registry` (`check_not_open`) and non-prod `mock_provider`.
11. `backend/app/services/streaming/llm/events.py` — Add `"llm_quota_exhausted"`, `"llm_protocol_error"` to `LLMErrorCode`; optional `retry_after_seconds` on `StreamingLLMError`.
12. `backend/app/services/streaming/llm/openai_compatible_streamer.py` — `OpenAICompatibleResponseStreamer` (`ALLOWED_OPENAI_COMPAT_ALIASES`, zero tool calling, `follow_redirects=False`, `Content-Type` media check, `64 KiB` line / `1 MiB` total caps, optional pre-output `retry_policy`, HTTP `408` → `llm_connect_timeout`).
13. `backend/app/services/streaming/llm/router.py` — `LLMRouteDecision`, `LLMConfigurationError`, `LLMCapabilityError`, `LLMProviderRouter`, `create_llm_provider_router()`.
14. `backend/app/services/streaming/llm/coordinator.py` — Optional `llm_router` & `circuit_registry`; pre-emit resolve + permit acquisition; Tier 1/2 `"provider"` emission; TTS `CircuitPermit` lifecycle.
15. `backend/app/services/streaming/tts/events.py` — Add `"tts_quota_exhausted"` to `TTSErrorCode`; optional `retry_after_seconds` on `TTSErrorEvent`; `sample_rate_by_codec` & `sample_rate_for_codec()` on `TTSCapabilities`.
16. `backend/app/services/streaming/tts/providers/sarvam.py` — `SARVAM_TTS_SUPPORTED_LANGUAGES`, `normalize_sarvam_tts_language()`, `SarvamBulbulStreamingTTSProvider`, `SarvamBulbulStreamingTTSSession` (`bulbul:v4-flash`, `linear16` 8k/16k/24k + `mp3` 22050, `max_size=262_144`, strict base64, odd-length PCM16 pass-through to `PCM16AudioFramer`).
17. `backend/app/services/streaming/tts/router.py` — Optional `default_voice_ids_by_provider` (validated via `validate_voice_id()`), `circuit_registry` (`check_not_open`), `sample_rate_for_codec()`, `sarvam_provider`.

### Layer D — Runtime Wiring & Non-Protected M27 Observability
18. `backend/app/main.py` — Fix `main.py:121` (`"sarvam", "auto", "mock"`), wire routers/registries, close all owned providers in `lifespan`, preserve `app.state.llm_streamer` & `app.state.tts_provider`.
19. `backend/app/services/streaming/session_manager.py` — `llm_router` + `circuit_registry`, `_validate_llm_route()` on `session.start`/`session.config`, top-level `session.ready.llm_provider`, conditional TTS voice carry-over on provider switch, STT `CircuitPermit` ownership transfer to `_consume_stt_events()`.
20. `frontend/src/observability/latencySchema.js` — Extend `PROVIDER_RE` with `openai_compatible`, `openai`, `gemini`.
21. `frontend/src/observability/latencyTracker.js` — Forward `provider` on `llm.response_start` & `llm.response_end`.
22. `frontend/src/observability/latencyWaterfall.js` — Populate `providers.llm` from `llmStart`/`llmEnd`/`wfMeta`.

### Layer E — Offline Tests
23. `backend/tests/test_provider_matrix_contracts.py`
24. `backend/tests/test_provider_resilience.py`
25. `backend/tests/test_openai_compatible_llm.py`
26. `backend/tests/test_sarvam_streaming_tts.py`
27. `backend/tests/test_provider_benchmark.py`
28. `backend/tests/test_live_provider_gate.py` (new placeholder assertions)
29. `frontend/src/observability/latencyWaterfall.test.js` (`PROVIDER_RE` + `providers.llm` propagation)

## 3. Live-Provider Safety Gate
- `ENABLE_LIVE_PROVIDER_TESTS=false` throughout implementation, unit tests, regressions, and offline benchmark runs.
- Live benchmark execution is triple-gated (`explicit_opt_in=True` + `not settings.is_production` + `evaluate_live_provider_gate()`) and capped at `max_samples <= 5`.
- Existing 6 live provider smoke tests remain skipped.

## 4. Planned Conventional Commit Sequence (Post-Phase 9 Audit)
1. `feat(providers): add shared error taxonomy, capability registry, resilience, and benchmark core`
2. `feat(config): add M28 provider settings, SSRF validators, secret redaction, and kill-switch placeholders`
3. `feat(streaming): add mock STT, OpenAI-compatible LLM, Sarvam TTS adapters, and router wiring`
4. `feat(observability): propagate OpenAI-compatible and Gemini LLM provider tokens in M27 waterfall`
5. `test(providers): add offline contract, resilience, adapter, benchmark, and M27 provider tests`
6. `docs(m28): record Phase 4–9 reviews, benchmark evidence, test results, and project status`

## 5. Rollback Strategy
- Before publication: restore individual tracked files or revert working tree from verified archive `m28_pre_impl_backup_20261230T073908Z.tar.gz` (`SHA-256: 9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8`), preserving all prior M26/M27 backups untouched.
- After publication: additive `git revert` per Conventional Commit (never force-push or rewrite history).
