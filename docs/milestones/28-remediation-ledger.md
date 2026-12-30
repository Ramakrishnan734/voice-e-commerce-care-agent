# Milestone 28 — Remediation Ledger

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Phase 9 Implementation Rounds:** `R1 (108d2ad4)` → `R2 (9e974d97)` → `R3 (478acfa3)` → `R4 (b0c948a4)`
> **Final Verdict:** `PASS — 0 Critical / 0 High / 0 Medium / 1 Low` (`b0c948a4f117ad2d32e217f7c160e7e3`)

---

## 1. Evidence Scope Note

Following conversation compaction, full verbatim prose transcripts for pre-compaction subagent messages are not retained in the workspace. Every row below accurately tracks the verified round counts (`14` R1 + `6` R2-new + `4` R3-new + `1` R4-new = `25` distinct Phase 9 findings, or `26` round-entry items counting residual `M28-IMPL-M1` carried into R2) and cites only file paths, mechanisms, and test functions directly verified in the repository source, test docstrings, docs, and preserved subagent task logs (`task-19.log`, `task-52.log`, `task-60.log`, `task-79.log`). No missing sub-bullet prose is fabricated.

---

## 2. Phase 9 Implementation Findings Ledger

### 2.1 Round 1 (`108d2ad4fc53214acf511b4cb447719f` — `0C / 2H / 5M / 7L`)

| ID | Severity | Verified Affected Area / Mechanism | Verified Regression Evidence | Final Status |
|---|---|---|---|---|
| `M28-IMPL-H1` | High | `sarvam.py` bounded `_event_queue` (`maxsize=64`) non-evicting `await put(...)` for audio, end, and sentinel frames | `test_sarvam_streaming_tts.py:498` (`test_sarvam_tts_queue_full_burst_backpressure_and_sentinel`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-H2` | High | `coordinator.py` `create_session`/`PCM16AudioFramer` error cleanup releases `tts_permit` & sets `tts_stopped_event` (`task-79.log` Repro B) | `test_sarvam_streaming_tts.py:660` (`test_coordinator_h2_create_session_capability_error_and_m3_clause_sender_failure`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-M1` | Medium | `sarvam.py` `CancelledError`-safe `_abort_enter_task()` for late-resolving coroutine & async-CM handshakes; residual hardened in R2 | `test_sarvam_streaming_tts.py:524` & `:848` (`test_sarvam_tts_cancel_during_coroutine_connect_closes_socket`, `test_sarvam_tts_r2_m1_async_cm_and_external_cancel_during_abort`) | `VERIFIED CLOSED` (R3) |
| `M28-IMPL-M2` | Medium | Round 1 Medium finding closed in R2 (verbatim pre-compaction subagent description not retained in workspace) | Covered by full offline suite (`519 passed, 6 skipped`) & R2 sign-off | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-M3` | Medium | `coordinator.py` `_clause_sender` records retryable TTS failures on `tts_permit` (`task-79.log` Repro D) | `test_sarvam_streaming_tts.py:660` (`test_coordinator_h2_create_session_capability_error_and_m3_clause_sender_failure`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-M4` | Medium | `errors.py` Step 5/6 unmapped HTTP status (`302`) preserves explicit string-code category (`protocol`) (`task-79.log` Repro A) | `test_provider_matrix_contracts.py:179` (`test_normalize_provider_error_precedence_and_m28_edge_cases`, line `277`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-M5` | Medium | `coordinator.py` ignores trailing `TTSErrorEvent` when `tts_token` cancelled while parent remains active | `test_provider_resilience.py:640` (`test_coordinator_cancelled_tts_token_trailing_error_does_not_trip_circuit`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-L1` | Low | Round 1 Low finding closed in R2 (verbatim pre-compaction description not retained) | Covered by R2 sign-off & `76 passed` M28 suite | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-L2` | Low | `sarvam.py` constructor validates `SARVAM_TTS_MODEL` & extracts `Retry-After` on HTTP `429` `InvalidStatus` | `test_sarvam_streaming_tts.py:578` (`test_sarvam_tts_l2_l3_l7_hygiene_and_edge_cases`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-L3` | Low | `errors.py` prod `ws_url` rejects non-global IP, NAT64 `64:ff9b::/96` blocked, `[REDACTED]` truncation guard | `test_sarvam_streaming_tts.py:578` & `test_provider_matrix_contracts.py:313` (lines `354`, `361`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-L4` | Low | Round 1 Low finding closed in R2 (verbatim pre-compaction description not retained) | Covered by R2 sign-off & `76 passed` M28 suite | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-L5` | Low | `resilience.py` stale non-probe permits ignored in `half_open` | `test_provider_resilience.py:594` (`test_circuit_breaker_ignores_stale_non_probe_settlements_in_half_open`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-L6` | Low | `benchmark.py` `run_opt_in_live_benchmark()` enforces `settings.enable_live_provider_tests=False` even if env var is true | `test_provider_benchmark.py:91` (`test_opt_in_live_benchmark_enforces_triple_gate`, line `149`) | `VERIFIED CLOSED` (R2) |
| `M28-IMPL-L7` | Low | `resilience.py` / `session_manager.py` STT `start_task` failure in `half_open` releases probe slot & re-opens breaker; `sarvam.py` edge cases | `test_provider_resilience.py:337` (line `534`) & `test_sarvam_streaming_tts.py:578` | `VERIFIED CLOSED` (R2) |

### 2.2 Round 2 (`9e974d974ed3c8b886cdbfb40d7c2725` — `0C / 0H / 1M / 6L`)

*(Residual `M28-IMPL-M1` tracked above; 6 new Low findings closed in R3.)*

| ID | Severity | Verified Affected Area / Mechanism | Verified Regression Evidence | Final Status |
|---|---|---|---|---|
| `M28-IMPL-R2-L1` | Low | `resilience.py` stale non-probe settlements while `OPEN` ignored | `test_provider_resilience.py:594` (line `612`) | `VERIFIED CLOSED` (R3) |
| `M28-IMPL-R2-L2` | Low | `sarvam.py` `_NoRedirectWebSocketsConnect` refuses 3xx redirects (`3xx -> tts_protocol_error`) | `test_sarvam_streaming_tts.py:920` (`test_sarvam_tts_r2_l2_l3_no_redirect_finish_input_timeout_and_retry_after_zero`) | `VERIFIED CLOSED` (R3) |
| `M28-IMPL-R2-L3` | Low | `sarvam.py` bounded close on `finish_input` timeout & explicit `is not None` `retry_after: 0` parsing | `test_sarvam_streaming_tts.py:920` | `VERIFIED CLOSED` (R3) |
| `M28-IMPL-R2-L4` | Low | `coordinator.py` Tier 1 deterministic turn reports `fallback_used=False` even when LLM circuit is open | `test_openai_compatible_llm.py:973` (`test_tier1_deterministic_turn_does_not_report_llm_fallback_when_circuit_open`) | `VERIFIED CLOSED` (R3) |
| `M28-IMPL-R2-L5` | Low | `openai_compatible_streamer.py` external task `CancelledError` propagates when `cancel_token` not cancelled | `test_openai_compatible_llm.py:943` (`test_external_task_cancel_propagates_when_cancel_token_not_cancelled`) | `VERIFIED CLOSED` (R3) |
| `M28-IMPL-R2-L6` | Low | `errors.py` Step 7 classifies `(httpx.RequestError, ConnectionError)` as `transient_upstream` (not broad `OSError`); `retry_after=0` | `test_provider_matrix_contracts.py:179` (line `295`) & `test_sarvam_streaming_tts.py:920` | `VERIFIED CLOSED` (R3) |

### 2.3 Round 3 (`478acfa3bedb92391201ab724b3e5011` — `PASS 0C / 0H / 0M / 4L`)

| ID | Severity | Verified Affected Area / Mechanism | Verified Regression Evidence | Final Status |
|---|---|---|---|---|
| `M28-IMPL-R3-L1` | Low | `providers/capabilities.py` lazy imports break circular import on standalone `import app.services.streaming.tts*` (`task-52.log`) | `test_provider_matrix_contracts.py:470` (`test_standalone_tts_imports_have_no_circular_import`) + fresh-interpreter check `STANDALONE_IMPORT_OK` | `VERIFIED CLOSED` (R4) |
| `M28-IMPL-R3-L2` | Low | `sarvam.py` `provider.close()` drains chained late-close tasks via `while self._cleanup_tasks: ... difference_update(pending)` | `test_sarvam_streaming_tts.py:1027` (`test_sarvam_tts_r3_l2_l3_close_drains_late_close_and_config_send_cancel`, line `1029`) | `VERIFIED CLOSED` (R4) |
| `M28-IMPL-R3-L3` | Low | `sarvam.py` config-send `CancelledError` sets terminal flags, pushes sentinel, closes socket before re-raising | `test_sarvam_streaming_tts.py:1027` (line `1058`) | `VERIFIED CLOSED` (R4) |
| `M28-IMPL-R3-L4` | Low | `openai_compatible_streamer.py` `rem_overall <= 0.0` maps to `llm_first_token_timeout` pre-token and `llm_stream_timeout` post-token | `test_openai_compatible_llm.py:1081` (`test_iter_bounded_sse_lines_expired_overall_budget_codes`) | `VERIFIED CLOSED` (R4) |

### 2.4 Round 4 (`b0c948a4f117ad2d32e217f7c160e7e3` — `PASS 0C / 0H / 0M / 1L`)

| ID | Severity | Exact Location | Description | Disposition |
|---|---|---|---|---|
| `M28-IMPL-R4-L1` | Low | `sarvam.py:13` (`import websockets`), `test_openai_compatible_llm.py:11` (`RedisSessionStore`), `test_provider_matrix_contracts.py:10` (`LLMCapabilities`), `test_provider_matrix_contracts.py:17` (`NormalizedProviderError`) | Four unused `F401` imports verified present | `ACCEPTED (NON-BLOCKING LOW)` — preserved untouched to keep Round 4 audited code byte-identical; safe optional cleanup in M31/M32 |

---

## 3. Preserved Prior Milestone Deferred Low Items (Unchanged)

M28 did **not** modify or claim closure of prior accepted Low items:
- **M26:** `M26-PR-L1`, `M26-PR-L2`, `M26-PR-L3` (see [26-remediation-ledger.md](26-remediation-ledger.md))
- **M27:** `M27-AUD-R3-L1`, `M27-AUD-R3-L2`, `M27-AUD-R3-L3` (see [27-latency-waterfall-remediation-ledger.md](27-latency-waterfall-remediation-ledger.md))

---

## 4. Phase 4 Architecture Review Cross-References Verified in Repo Docs

- `M28-ARCH-H1`, `M28-ARCH-H2`, `M28-ARCH-H4`, `M28-ARCH-M4`, `M28-ARCH-M6`, `M28-ARCH-L3` — documented inline in [28-provider-adapter-matrix-architecture.md](28-provider-adapter-matrix-architecture.md).
- `M28-ARCH-R3-L1` (`ip.is_multicast` in `validate_openai_compat_base_url()`) & `M28-ARCH-R3-L2` (`retryable` gating for transient upstream codes with `status_code=None`) — documented in [28-provider-adapter-matrix-implementation-plan.md](28-provider-adapter-matrix-implementation-plan.md) and tested in `test_provider_matrix_contracts.py:258` / `errors.py:381`.
