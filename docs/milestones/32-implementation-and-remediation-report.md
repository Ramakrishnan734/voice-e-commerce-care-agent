# Milestone 32 — Implementation & Remediation Report

> **Milestone:** `32 — Security & Concurrency Hardening`
> **Phase:** `Phase 7 — Consolidation & Documentation (Pre-Gate-4)`
> **Date:** `2027-01-02`
> **Baseline:** `87bc7b52e54688325c01317a30b7f1895fa17d46` (`origin/main` synchronized prior to M32)
> **Pre-M32 Backup:** `m32_pre_impl_backup_20270102T092122Z.tar.gz` (`47` entries/files, `193,991` bytes, SHA-256 `5fa1a8c19cc78ce9723419e0294ff683f5e3c521d2d58f7e7e7ff6b7cdef3ac9`)
> **Model / Runtime Disclosure (Option A Approved):** Active Antigravity planning & execution models; independent read-only audits performed by fresh `research` subagents with `Model="pro"`. Specific commercial model names/tiers not exposed by this runtime were **not** claimed or used.
> **Live-Provider Boundary:** `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0` | **`LIVE-VERIFIED: NONE`**

---

## 1. Executive Summary

Milestone 32 executed targeted, evidence-driven security and asynchronous concurrency hardening across the VoiceCare v2 backend and frontend streaming audio lifecycle without introducing any new Python or npm dependencies, without altering `docs/STREAMING_PROTOCOL.md`, and without modifying `TurnCancellationToken.run_cleanups()`.

Across Wave 3 (initial implementation), Wave 4 (Round 1 Gate 1–3 audit remediation), and Wave 5 (Round 2 Gate 1–3 audit remediation):

- **10 core M32 hardening items** (`M32-SEC-01`..`05`, `M32-CONC-01`..`06`) were implemented across **25 modified tracked files (`+1,582 / -276`)** and **3 new backend files (`2,830` lines total)**.
- **8 prior deferred Low items** were resolved inside M32 (`M26-PR-L1..L3`, `M30-P9R5-L1..L3`, `M31-G3-L1..L2`). `M31-G3-L3` and unrelated M27/M28/M29 deferred Low items remained intentionally untouched.
- **All 23 Round 1 findings** and **all 16 Round 2 findings** were remediated and verified closed across independent Round 3 confirmation re-audits (`0 Critical / 0 High / 0 Medium`; `6` non-blocking Low residual items documented; `M32-G2R3-L1` doc line citations closed in Phase 7).
- Full offline regression passed: **`714 passed, 6 skipped`** backend (`89.41s`), **`120 passed`** frontend (`9/9` Vitest files, `2.09s`), and clean Vite production build (`55` modules, `1.76s`) with both AudioWorklets zero-import and byte-identical.

---

## 2. Complete File Inventory

### 2.1 New Backend Files (`3` files, `2,830` lines)

| File | Lines | Role |
|---|---|---|
| `backend/app/core/async_safety.py` | `117` | `run_shielded_cleanup()` (isolated `ensure_future` + `asyncio.wait` loop under `anyio.CancelScope(shield=True)`), `drain_tasks_shielded()`, `_retrieve_task_exception()` |
| `backend/app/core/security.py` | `29` | `\Z`-anchored `.fullmatch()` `SESSION_ID_RE` / `HEADER_ID_RE`, `is_valid_session_id()`, `sanitize_header_id()` |
| `backend/tests/test_m32_security_and_concurrency_hardening.py` | `2,684` | `26` adversarial security, concurrency, repeated-cancel, ReDoS, protocol, and real-PostgreSQL row-locking tests |

### 2.2 Modified Tracked Backend Files (`20` files)

| File | Diff Stat | Key Change |
|---|---|---|
| `backend/app/agents/auth_agent.py` | `29` lines (`+18/-11`) | Constant-time `verify_otp_hash()` execution on decoy challenges (`customer_id=0`), then `matched = (not challenge.is_decoy and challenge.pending_customer_id is not None and digest_ok)` |
| `backend/app/api/routes/auth.py` | `32` lines | `400` invalid `session_id` check; explicit `SessionVersionConflictError` catch before `SessionStoreError` (`404` for `session_ended`, `409` otherwise) |
| `backend/app/api/routes/dev_otp.py` | `7` lines | `400` invalid `session_id` rejection prior to store/log lookup |
| `backend/app/api/routes/sessions.py` | `6` lines | `400` invalid `session_id` rejection prior to Redis touch |
| `backend/app/api/routes/voice.py` | `21` lines | `400` invalid `session_id`; `get_session()` active-status gate before STT; `SessionVersionConflictError` -> `404`/`409` |
| `backend/app/api/routes/ws_voice.py` | `137` lines | `1008` invalid `session_id` close before Redis; `status != "active"` gate; `try...finally: clear_request_context()` on same task |
| `backend/app/benchmark/reporting.py` | `187` lines | Linear `O(n)` possessive regex hardening: `M30-P9R5-L1..L3`, escaped quotes, RFC `Digest` auth-params, scheme-prefixed KVs, aligned secret keys (`*_api_key`), trailing-token/`auth-param` detection, 6-pass early-exit truncation strip |
| `backend/app/core/logging.py` | `200` lines | Mirror linear `O(n)` possessive secret/OTP/auth-param/escaped-quote/trailing-token redaction; expanded `_SENSITIVE_KEY_NAMES` (`credential`, `signature`, etc.); dict-key, `*_api_key`/`*-api-key`, `set`/`frozenset`, and `str(obj)` sanitization in `sanitize_log_payload()` |
| `backend/app/main.py` | `6` lines | Sanitize `X-Request-ID` & `X-Session-ID` via `sanitize_header_id()`; removed dead pre-routing `request.path_params.get("session_id")` lookup |
| `backend/app/orchestrator/graph.py` | `79` lines | Shared monotonic `drain_deadline` (`1.5s`) in Phase 1; `status != "active"` checks (`L242, 496, 564, 791`); `_save_session_cas_or_clear_otp()` on `verify_otp_for_session` & `resend_otp_for_session` (`L585, 754, 811, 906`) |
| `backend/app/orchestrator/nodes.py` | `48` lines | `load_session_node()` `status != "active"` + `loaded_state_version`; `auth_agent_node()` independent mobile normalization (`entity` fallback to `transcript`) + `clear_dev_otp(session_state.session_id)`; `persist_session_state()` fail-closed `missing_cas_version` + `clear_dev_otp` |
| `backend/app/orchestrator/state.py` | `1` line | Added `loaded_state_version: int` to `OrchestratorGraphState` |
| `backend/app/services/otp/mock_delivery.py` | `18` lines | `max_entries` & `ttl_seconds` strict `int`/`bool` validation; expired prune; resend recency refresh; bounded FIFO/LRU eviction |
| `backend/app/services/session_store.py` | `78` lines | `_ATOMIC_INCR_EXPIRE_LUA` self-healing counters; `_require_positive_int` + `bool`-rejecting guards; Lua `decoded["status"] ~= "active"`; `acquire_session_lock()` `asyncio.shield(set_task)` + unified post-drain `need_release` check; `session_lock()` `finally:` via `run_shielded_cleanup(..., timeout=2.0, suppress_exceptions=True)` |
| `backend/app/services/streaming/lifecycle.py` | `17` lines | Per-handle `try/except Exception` isolation strictly inside `ActiveStreamRegistry.close_all()` (`L696-712`). **`TurnCancellationToken.run_cleanups()` completely untouched.** |
| `backend/app/services/streaming/llm/coordinator.py` | `124` lines | `_outer_cleanup` sub-timeouts (`0.4 + 0.15 + 0.25 + 0.7 = 1.5s <= 1.8s`) + `except asyncio.CancelledError:` (`L1679-1691`); Case A/B fallback gathers (`L1720/1725`, `L1738/1743`) & post-LLM tail drain (`L1815/1823`) using `drain_tasks_shielded([tts_consumer_task], timeout=0.8)` |
| `backend/app/services/streaming/protocol.py` | `41` lines | `_as_byte_view()` normalizing C-contiguous typed/multi-dim `memoryview` to 1D `"B"` view in `validate_binary_frame_fields`, `pack_binary_frame`, and `unpack_binary_frame`; `latest.status != "active"` in `validate_optimistic_commit()` |
| `backend/app/services/streaming/session_manager.py` | `31` lines | `_close_stt_session_safely` (`timeout=1.5`); immediate `_retrieve_task_exception` after `task.cancel()` (`L3058-3059`); `cleanup()` outer `timeout=2.0`; `run_connection()` `drain_tasks_shielded(..., timeout=0.5)` |
| `backend/app/services/streaming/stt/providers/groq_whisper.py` | `30` lines | Immediate `_retrieve_task_exception` after `task.cancel()` (`L317-318`) and on `asyncio.TimeoutError` (`L326-327`); `run_shielded_cleanup(..., timeout=1.5, suppress_exceptions=True)` preserving sentinel push |
| `backend/app/services/streaming/stt/providers/sarvam.py` | `49` lines | Immediate `_retrieve_task_exception` after `recv_task.cancel()` (`L708-709`) and on `asyncio.TimeoutError` (`L733-734`); `run_shielded_cleanup(..., timeout=1.5, suppress_exceptions=True)` preserving sentinel push |

### 2.3 Modified Tracked Frontend Files (`5` files)

| File | Diff Stat | Key Change |
|---|---|---|
| `frontend/src/audio/pcmPlaybackProcessor.js` | `11` lines | `fenceOnly: true` resets real fields (`rampStartSample = 0`, `remainingRampSamples = 0`) and clears ring while preserving click-free `RAMPING_DOWN` completion (`M26-PR-L1`, `M32-G2-H1`) |
| `frontend/src/audio/streamingAudioPlayer.js` | `68` lines | Identity-guarded `initPromise` + `dispose()` reset + stale-context `onAudioError` guards for **both** `startCapture()` (`captureInitPromise`, `M32-G2-M3`) and `initPlayback()` (`playbackInitPromise`, `M32-G2R2-M1`) |
| `frontend/src/streaming/streamingSessionController.js` | `57` lines | `_micToggleSeq` cross-call & same-call double-click guards (`M26-PR-L3`); `_finishGoodbyeDrain`/`_cleanupOnFatalClose`/HTTP 404 full teardown + `isAudioSuspended: false`; `drainingForClose` pre- and post-await guards in `_submitOtpAction` (`M26-PR-L2`, `M32-G2-M2`, `M32-G2R2-L3`) |
| `frontend/src/audio/pcmPlaybackProcessor.test.js` | `134` lines | Real-field `fenceOnly` assertions, `RAMPING_DOWN` + stale Gen 2 + `fenceOnly(3)` + Gen 3 recovery, `bufferedSamples === 0`, `minAcceptedGenerationId === 3` |
| `frontend/src/streaming/streamingIntegration.test.js` | `447` lines | Tests for `_finishGoodbyeDrain` OTP abort, post-`playBase64Audio` fatal close, HTTP 404 `goodbyeTimer` + `isAudioSuspended`, `drainingForClose` pre/post-await, overlapping `captureInitPromise` & `playbackInitPromise` isolation, and same-call `toggleMic` double-click |

---

## 3. Wave-by-Wave Remediation Highlights

### Wave 3 (Initial Implementation)
Implemented all 10 hardening items (`M32-SEC-01..05`, `M32-CONC-01..06`) plus adversarial backend suite (`16` tests) and frontend tests (`116` total). Offline baseline: `704 passed, 6 skipped` backend, `116 passed` frontend.

### Wave 4 (Gate 1–3 Round 1 Remediation)
Closed all `23` Round 1 findings (`0C/2H/10M/11L`):
- **Critical catches fixed:**
  - `pcmPlaybackProcessor.js`: fixed `rampTotalSamples`/`rampRemainingSamples` typo to real `rampStartSample`/`remainingRampSamples` (`M32-G2-H1`).
  - `async_safety.py`: replaced `asyncio.wait_for(asyncio.shield(task))` with `asyncio.wait({task}, timeout=remaining)` to fix `external_cancel` priority, `suppress_exceptions=True`, and internal `CancelledError` misclassification (`M32-G2-M1`).
  - `security.py`: switched `$` + `.match()` to `\Z` + `.fullmatch()` rejecting trailing `\n` (`M32-G1-M1`).
  - `reporting.py`: eliminated quadratic `(?:\s*|\b)` backtracking (`12.1s` -> `3.05 ms` on 8k spaces), preserved `[REDACTED_OTP]`, added 2-pass strip loop (`M32-G1-M3`).
  - `session_store.py:289-297`: awaited `asyncio.shield(set_task)` with unified post-drain `need_release` check so synchronous `acquired=False` skips redundant Lua `EVAL`.
  - `nodes.py:437` *(now `L438` post-Wave 5)*: caught and fixed Wave 4 `NameError` (`session_id` -> `session_state.session_id`), verified with `ruff check --select F821 backend/app` (`All checks passed!`).
  - `streamingAudioPlayer.js`: fixed `captureInitPromise` cross-call leak (`M32-G2-M3`).
  - `streamingSessionController.js`: added full teardown to HTTP 404 branch and `drainingForClose` entry guard (`M32-G2-M2`).
- Expanded backend M32 tests to `23` (`711 passed, 6 skipped`) and frontend tests to `118`.

### Wave 5 (Gate 1–3 Round 2 Remediation)
Closed all `16` Round 2 findings (`0C/0H/4M/12L`):
- `nodes.py:424-426`: fixed malformed-entity cross-session OTP lockout/throttle bypass (`M32-G1R2-M1`).
- `logging.py` & `reporting.py`: closed trailing-token, `Digest` auth-param, standalone `Basic`/`Token`/`Digest`, escaped-quote with spaces, glued-suffix, multi-space/quoted/`otp_code`/`one-time` OTP, scheme-prefixed KV, `*_api_key`/aligned-key, dict-key, `set`/`frozenset`, and arbitrary object serialization gaps with strictly linear `O(n)` possessive regexes and 6-pass early-exit truncation (`M32-G1R2-M2`, `M32-G1R2-M3`, `M32-G1R2-L2`).
- `graph.py`, `protocol.py`, `session_store.py`, `mock_delivery.py`, `main.py`: unified `status != "active"`, `ttl_seconds` bool guards, removed dead middleware `path_params` lookup (`M32-G1R2-L1`, `M32-G1R2-L2`).
- `coordinator.py`, `session_manager.py`, `sarvam.py`, `groq_whisper.py`: added `_outer_cleanup` `CancelledError` guard (`M32-G2R2-L1`) and immediate `_retrieve_task_exception` after `.cancel()` (`M32-G2R2-L2`).
- `streamingAudioPlayer.js`: mirrored `captureInitPromise` hardening onto sibling `playbackInitPromise` (`M32-G2R2-M1`).
- `streamingSessionController.js`: added post-await `drainingForClose` bail (`L746`) and HTTP 404 `isAudioSuspended: false` (`L858`) (`M32-G2R2-L3`).
- `docs/milestones/32-architecture-and-hardening-plan.md`: synced §2.2, §2.5, §2.6, §2.7, §2.9 (`M32-G2R2-L4`; remaining line-number citations updated in Phase 7 closing `M32-G2R3-L1`).
- Expanded backend M32 tests to `26` (`714 passed, 6 skipped`) and frontend tests to `120`.

---

## 4. Scope, Protected Paths & Safety Verification

- **`TurnCancellationToken.run_cleanups()` (`backend/app/services/streaming/lifecycle.py`):** UNTOUCHED (zero diff).
- **`anyio.CancelScope` exclusivity:** Present solely in `backend/app/core/async_safety.py:45` (plus docstring `L32`).
- **Protected files untouched:** `docs/STREAMING_PROTOCOL.md`, `backend/requirements.txt`, `frontend/package.json`, `frontend/package-lock.json`.
- **New dependencies:** `0` Python, `0` npm.
- **AudioWorklet integrity:** Both `pcmCaptureProcessor-BUuFkMvv.js` (`10,602` B, SHA-256 `bbf7a7061573562f98cbe2b1a9f7a30893a104fb0f91cc0f71817302260de074`) and `pcmPlaybackProcessor-DuBNMZOo.js` (`23,623` B, SHA-256 `f091799e0ff454219944803b13fa7762f7435a24cc69ddb1c3f672a67ea3593b`) contain zero `import` / `export default` statements and are byte-identical to `frontend/src/audio/`.
- **M31 / prior milestone backups:** All `16` archives under `$SCRATCH/m*.tar.gz` verified `gzip -t` OK; M31 (`218bcd63ecb5f7eff5aeb5f950d4d41e2c552023ac3888e8595443e323c8f106`) and M32 (`5fa1a8c19cc78ce9723419e0294ff683f5e3c521d2d58f7e7e7ff6b7cdef3ac9`) checksums unchanged.
- **Live provider calls:** `0` (`ENABLE_LIVE_PROVIDER_TESTS=false`, `LIVE-VERIFIED: NONE`).
