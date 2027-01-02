# Milestone 32 — Adversarial Security & Concurrency Test Report

> **Milestone:** `32 — Security & Concurrency Hardening`
> **Phase:** `Phase 7 — Consolidation & Documentation (Pre-Gate-4)`
> **Date:** `2027-01-02`
> **Model / Runtime Disclosure (Option A Approved):** Active Antigravity planning & execution models; independent test audit performed by fresh strictly read-only `research` subagent (`Model="pro"`, Gate 3 Round 3 `9d4279b64b93d356f2b8251d9e9317ee`).
> **Live-Provider Boundary:** `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0` | **`LIVE-VERIFIED: NONE`**

---

## 1. Execution Summary

| Suite | Command | Result | Duration |
|---|---|---|---|
| M32 Backend Adversarial Suite (`26` tests) | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v tests/test_m32_security_and_concurrency_hardening.py` *(from `backend/`)* | **`26 passed`** (`0 failed`) | `4.94s` |
| Reporting & OTP Security Regression (`20` tests) | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v tests/test_benchmark_reporting_and_security.py tests/test_otp_security.py` *(from `backend/`)* | **`20 passed`** (`0 failed`) | `29.96s` |
| Frontend Vitest (`9` files, `120` tests) | `npm --prefix frontend test -- --run` *(from repo root)* | **`Test Files 9 passed (9), Tests 120 passed (120)`** | `2.09s` |

Zero live external provider calls occurred; `_make_settings()` explicitly pins `enable_live_provider_tests=False` and `otp_delivery_provider="mock"`.

---

## 2. Backend Adversarial Test Inventory (`26` Tests)

File: `backend/tests/test_m32_security_and_concurrency_hardening.py` (`2,684` lines)

| # | Line | Test Function | Target Finding(s) | Key Verification |
|---|---|---|---|---|
| 1 | `154` | `test_m32_sec01_atomic_incr_expire_lua_self_heals_and_validates_args` | `M32-SEC-01` | Self-healing TTL repair on legacy `TTL=-1` key; rejects `0`/`-1`/`bool` args |
| 2 | `219` | `test_m32_sec04_decoy_otp_runs_verify_otp_hash_and_never_matches` | `M32-SEC-04` | Invokes `verify_otp_hash()` on decoy challenges to prevent timing oracle |
| 3 | `278` | `test_m32_sec04_mock_otp_delivery_prunes_expired_and_caps_entries` | `M32-SEC-04` | Prunes expired entries and enforces `max_entries` cap |
| 4 | `305` | `test_m32_sec04_log_sanitization_redacts_secrets_preserves_dates_and_is_linear` | `M32-SEC-04` | Masks secrets/OTPs/phones, preserves dates/order IDs, linear timing |
| 5 | `352` | `test_m32_sec04_session_id_header_validation_rest_and_ws` | `M32-SEC-04`, `M32-G1-M1` | REST `400`, WS `1008`, `\n`/control/oversize rejection, `X-Session-ID` header drop |
| 6 | `453` | `test_m32_sec02_delete_during_paused_turn_verify_resend_never_resurrects_session` | `M32-SEC-02`, `M32-CONC-02` | Concurrent `DELETE` vs paused `run_turn`/`verify_otp`/`resend_otp` never resurrects |
| 7 | `571` | `test_m32_sec02_ended_session_returns_404_on_voice_verify_and_resend` | `M32-SEC-02`, `M32-G3-M3` | `404` and `stt_calls == 0` on ended sessions across voice, verify, resend |
| 8 | `619` | `test_m32_conc01_session_lock_releases_under_triple_raw_cancel` | `M32-CONC-01` | Triple raw `Task.cancel()` inside `session_lock` `finally:` still releases mutex |
| 9 | `668` | `test_m32_conc01_acquire_session_lock_cancelled_mid_set_releases_lock` | `M32-CONC-01` | Mid-`SET NX` raw cancel releases lock ownership before propagating `CancelledError` |
| 10 | `703` | `test_m32_conc01_run_shielded_cleanup_timeout_and_cancel_propagation` | `M32-CONC-01`, `M32-G2-M1`, `M32-G3R2-L2` | Bounded timeout, `suppress_exceptions=True/False`, `external_cancel` priority, internal `CancelledError` both modes, `drain_tasks_shielded([failing])` loop exception handler + `gc.collect()` == `[]` |
| 11 | `791` | `test_m32_conc01_sarvam_and_groq_stt_close_push_sentinel_under_double_cancel` | `M32-CONC-01` | Double raw cancel during Sarvam/Groq `close()` completes and pushes sentinel |
| 12 | `1081` | `test_m32_conc03_coordinator_outer_finally_survives_double_raw_cancel` | `M32-CONC-03`, `M31-G3-L2` | Triple raw cancel inside `_outer_cleanup()` finishes bounded teardown with `loop_errors == []` |
| 13 | `1181` | `test_m32_conc01_active_stream_registry_close_all_isolates_failures` | `M32-CONC-01` | Exception in one handle does not prevent teardown of remaining sessions |
| 14 | `1207` | `test_m32_sec03_binary_frame_typed_and_multidim_memoryviews_and_rejections` | `M32-SEC-03`, `M31-G3-L1` | `"H"`/`"I"`/2D/non-contiguous `memoryview` handling & strict rejection |
| 15 | `1271` | `test_m32_postgres_concurrent_locking_and_idor_isolation` | `M32-SEC-02`, PG | Real PostgreSQL concurrent `SELECT ... FOR UPDATE` cancel race & cross-customer IDOR isolation |
| 16 | `1452` | `test_m32_sec05_reporting_redaction_closes_p9r5_l1_l2_l3_and_truncation_sweep` | `M32-SEC-05`, `M30-P9R5-L1..L3` | `Basic [REDACTEDSECRET`, `[REDACTED]]`, adjacent header preservation, truncation sweeps |
| 17 | `1497` | `test_m32_w4_logging_and_reporting_hardening_m2_m3_l2_l3` | `M32-G1-M2/M3`, `M32-G3-L2` | Quoted/unclosed/AWS4/spaced-OTP/`JsonFormatter` `exc_info`, `[REDACTED_OTP]` collapse, 8k ReDoS (`< 0.05s`), 50k `assert_report_safe` (`< 0.5s`) |
| 18 | `1588` | `test_m32_w4_sec01_atomicity_spy_decoy_forced_true_and_mock_otp_edges` | `M32-G3-L1`, `M32-G3R2-L3` | Redis spy (`eval==2, incr==0, expire==0`); forced-`True` decoy (both `pending_customer_id=None` and `pending_customer_id=1`); `max_entries` bool/negative + resend recency refresh |
| 19 | `1716` | `test_m32_w4_conc01_repeated_cancel_all_remaining_sites` | `M32-G3-H1`, `M32-G3R2-L4` | Event-gated repeated cancel across `acquire_session_lock` (`acquired=False` skips `EVAL`), `graph` Phase 1 (`cls_cleanup_done`), `_close_stt_session_safely`, `cleanup()`, `run_connection()` (`recv_started` + `recv_cleanup_done`), `_run_tts_consumer` (`tts_events_started`), and post-LLM tail drain (`post_cancel_started`) |
| 20 | `2125` | `test_m32_w4_ws_clear_context_same_task_and_nodes_fail_closed` | `M32-G3-M2/M3` | Same-task `voice_stream_websocket` `clear_request_context()` on invalid ID & exception; `load_session_node(ended)`; `persist_session_state(cas=None)` -> `missing_cas_version` + `clear_dev_otp` |
| 21 | `2202` | `test_m32_w4_http_409_vs_404_version_conflict_mapping_all_routes` | `M32-G3-M3` | HTTP `409` (`version_conflict_stale_turn`) vs `404` (`session_ended`) across `/voice`, `/auth/otp/verify`, `/auth/otp/resend` |
| 22 | `2244` | `test_m32_w4_protocol_error_codes_matrix` | `M32-G3-L2` | Exact `invalid_frame` vs `invalid_payload` code matrix |
| 23 | `2281` | `test_m32_w4_pg_concurrent_request_return_race` | `M32-G3-L4`, `M32-G3R2-L4` | Real PG 4-way concurrent `request_return`: `1` success / `3` `OrderBusinessRuleError` (`code == "return_already_requested"`), persisted `status == "return_requested"`, row deleted in `finally:` |
| 24 | `2328` | `test_m32_w5_auth_node_malformed_entity_and_nodes_session_ended_and_ttl_bools` | `M32-G1R2-M1`, `L2`, `M32-G3R2-L1` | `ttl_seconds=True` rejected; malformed entity `"98765"` + transcript `"9876543210"` hits lockout (`clear_dev_otp`) & send throttle; `persist_session_state` `session_ended` -> `SessionNotFoundError` + `clear_dev_otp` |
| 25 | `2456` | `test_m32_w5_logging_and_reporting_redaction_round2_and_perf` | `M32-G1R2-M2/M3`, `M32-G3R2-L5` | All 29 Round 2 secret/OTP/auth-param/escaped-quote repros, dict-key/`*_api_key`/`set`/`ValueError` payload sanitization, 3-layer truncation (`max_chars=34` -> `'prefix...'`), prose preservation, 50k hostile inputs (`< 0.5s`) |
| 26 | `2541` | `test_m32_w5_coordinator_fallback_cancel_and_stt_timeout_retriever` | `M32-G3R2-L1` | Sarvam/Groq `close()` 1.0s timeout with late-raising task (`loop_errors == []` after `gc.collect()`); Coordinator Case A fallback gather double raw cancel drain |

---

## 3. Frontend M32 Audio & Controller Tests

- **`frontend/src/audio/pcmPlaybackProcessor.test.js` (`12/12` passed):**
  - Verifies real engine fields (`rampStartSample`, `remainingRampSamples`), `fenceOnly(3)` during Gen 1 `RAMPING_DOWN` with stale Gen 2 ring (`activeGenerationId === 0`, `bufferedSamples === 0`, `minAcceptedGenerationId === 3`, intact `RAMPING_DOWN` + `pendingFlushMeta`, ramp completion emits `1` `flushed` event, Gen 3 recovers cleanly).
- **`frontend/src/streaming/streamingIntegration.test.js` (`25/25` passed):**
  - `_finishGoodbyeDrain()` bumps `callToken`/`_micToggleSeq` and aborts in-flight OTP POST.
  - Fatal WS `4004` during `playBase64Audio` triggers post-await guard (`recordOtpAudioPlayStarted` never called).
  - HTTP `404` clears `goodbyeTimer`, resets `drainingForClose`/`pendingSessionEndedClose`/`isAudioSuspended: false`, stays `"error"` after `GOODBYE_DRAIN_FALLBACK_MS + 1000`.
  - `drainingForClose` blocks both `_submitOtpAction` entry and post-await resolution.
  - `captureInitPromise` & `playbackInitPromise` cleared on `dispose()`; overlapping Call 1 resolve/reject while Call 2 init is still pending preserves Call 2 promises, stops orphaned tracks, and emits zero `onAudioError`.
  - Same-call `toggleMic()` double-click preserves `micTogglePending` and `_micToggleSeq`.

---

## 4. Linear `O(n)` ReDoS Verification (Gate 1 Round 3 Confirmed)

Independently measured across `10k` / `50k` / `100k` hostile inputs (`logging.py` / `reporting.py` / `assert_report_safe`):

| Pattern | `n=10k` (`ms`) | `n=50k` (`ms`) | `n=100k` (`ms`) |
|---|---|---|---|
| `a*N` | `2.6 / 4.0 / 44.7` | `12.4 / 16.4 / 217.6` | `25.0 / 33.9 / 429.0` |
| `Authorization: [REDACTED] x*N` | `3.1 / 3.8 / 39.5` | `18.0 / 19.8 / 203.3` | `31.1 / 43.4 / 423.4` |
| `Authorization: Bearer [REDACTED] (a1b2c )*` | `5.1 / 4.9 / 25.6` | `11.2 / 12.6 / 117.9` | `21.2 / 30.1 / 246.0` |
| `token=(}]a)*` | `12.5 / 15.3 / 32.7` | `53.8 / 75.6 / 165.0` | `108.9 / 148.0 / 343.3` |
| `otp (1 )*` | `11.0 / 17.6 / 29.7` | `55.5 / 85.8 / 149.6` | `113.3 / 179.1 / 308.0` |
| `Authorization: Bearer [REDACTED] + spaces` | `17.7 / 0.4 / 37.4` | `88.5 / 1.3 / 200.8` | `191.9 / 2.6 / 391.3` |
| `x Authorization: (Bearer Basic Token Digest )*` | `8.0 / 10.1 / 24.5` | `35.5 / 53.0 / 109.7` | `69.1 / 101.9 / 237.1` |
| `Authorization: Digest (a=b,)*` | `0.6 / 0.9 / 33.9` | `3.0 / 4.7 / 169.1` | `5.4 / 9.0 / 342.3` |
| `token="(\")*` | `5.6 / 2.6 / 26.7` | `20.7 / 16.6 / 132.8` | `40.5 / 26.7 / 266.9` |

*(Wave 5 executor 50k smoke timings: `log_spaces=0.0899s`, `log_quotes=0.0270s`, `log_digest=0.0011s`, `bmk_digest=0.0037s`, `bmk_assert_x=0.2079s`, `bmk_assert_sp=0.1938s`.)*

---

## 5. Honest Verification Boundaries & Limitations

- **Offline / mocked provider boundary:** All tests ran with `ENABLE_LIVE_PROVIDER_TESTS=false` and `live_provider_calls=0` (`LIVE-VERIFIED: NONE`). Real Groq/Sarvam/ElevenLabs/Twilio endpoints were not called.
- **No external penetration test or formal certification:** M32 validates application-level controls against concrete threat-model scenarios and local PostgreSQL/Redis, not third-party pen-testing or compliance certification.
- **Headless VM browser limitation:** Physical microphone/speaker/AEC behavior, audible `5 ms` barge-in, 5-minute soak, Firefox, and Safari AudioWorklet runs remain `NOT RUN / BLOCKED` in this environment.
