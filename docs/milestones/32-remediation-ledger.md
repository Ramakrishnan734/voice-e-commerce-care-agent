# Milestone 32 — Remediation Ledger

> **Milestone:** `32 — Security & Concurrency Hardening`
> **Phase:** `Phase 7 — Consolidation & Documentation (Pre-Gate-4)`
> **Date:** `2027-01-02`
> **Baseline:** `87bc7b52e54688325c01317a30b7f1895fa17d46`
> **Live-Provider Boundary:** `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0` | **`LIVE-VERIFIED: NONE`**

---

## 1. Prior Milestone Deferred Findings Disposition

| Finding ID | Origin | M32 Disposition | Evidence |
|---|---|---|---|
| `M26-PR-L1` | M26 | **CLOSED (M32)** | `pcmPlaybackProcessor.js:315-329` resets real fields (`rampStartSample`, `remainingRampSamples`), clears ring, preserves `RAMPING_DOWN`; verified in `pcmPlaybackProcessor.test.js:545-571` |
| `M26-PR-L2` | M26 | **CLOSED (M32)** | `streamingSessionController.js:314-369,699,746,796,842-865` aborts OTP POST and resets timers/flags on fatal close, goodbye drain, and HTTP 404; verified in `streamingIntegration.test.js` |
| `M26-PR-L3` | M26 | **CLOSED (M32)** | `streamingSessionController.js:501-578` `_micToggleSeq` + `callToken` cross-call & same-call double-click guards; verified in `streamingIntegration.test.js` |
| `M30-P9R5-L1` | M30 | **CLOSED (M32)** | `reporting.py` `_CLEAN_TAIL` / `_CLEAN_KV_TAIL` allow closing punctuation before `]` while rejecting bare `[REDACTED]]` |
| `M30-P9R5-L2` | M30 | **CLOSED (M32)** | `reporting.py` `_NEXT_HEADER_LABEL_LA` + 6-pass `_safe_truncate()` linear possessive `_DANGLING_TRUNC_SECRET_LABEL_RE` |
| `M30-P9R5-L3` | M30 | **CLOSED (M32)** | `reporting.py` `[REDACTED_OTP]` collapse + unclosed `[REDACTED` / `[REDACTEDSECRET` handling |
| `M31-G3-L1` | M31 | **CLOSED (M32)** | `protocol.py` `_as_byte_view()` normalizes C-contiguous typed/multi-dim `memoryview` to 1D `"B"` view |
| `M31-G3-L2` | M31 | **CLOSED (M32)** | `coordinator.py:1599-1826` bounded `_outer_cleanup()` + `CancelledError` guard + Case A/B & tail drains |
| `M31-G3-L3` | M31 | **OUT OF SCOPE (Preserved)** | Minor test parametrization/scaling-ratio/`sleep(0.02/0.05)` polish intentionally left untouched |
| `M27-AUD-R3-L1..L3`, `M28-IMPL-R4-L1`, `M29-P9-L4` | M27–M29 | **OUT OF SCOPE (Preserved)** | Unrelated prior accepted Low findings preserved untouched in their milestone ledgers |

---

## 2. Round 1 Findings (`23` Total — ALL CLOSED in Wave 4)

| ID | Gate | Severity | Summary | Status | Verified Closed By |
|---|---|---|---|---|---|
| `M32-G1-M1` | G1 R1 | Medium | `security.py` `$` + `.match()` accepted trailing `\n` | **CLOSED** | Gate 1 R2 (`7c02534c`) |
| `M32-G1-M2` | G1 R1 | Medium | `logging.py` missed `token`/`secret`/quoted/unclosed/spaced OTP & corrupted `Bearer [REDACTED]` | **CLOSED*** | Gate 1 R2/R3 (`eed74e22`) |
| `M32-G1-M3` | G1 R1 | Medium | `reporting.py` mid-scheme truncation, `[REDACTED_OTP]` -> `[REDACTED]]`, quadratic `\s*` | **CLOSED*** | Gate 1 R2/R3 (`eed74e22`) |
| `M32-G1-L1` | G1 R1 | Low | `nodes.py` unconditional save fallback; Lua `~= "active"` | **CLOSED** | Gate 1 R2 (`7c02534c`) |
| `M32-G1-L2` | G1 R1 | Low | `clear_dev_otp` on lockout & inactive/ended sessions (`nodes.py:437` Wave 4 typo fixed; now `L438` post-Wave 5) | **CLOSED** | Gate 1 R2 (`7c02534c`) |
| `M32-G1-L3` | G1 R1 | Low | `bool` checks, resend recency refresh, spaced OTP, timeout alignment | **CLOSED** | Gate 1 R2 (`7c02534c`) |
| `M32-G2-H1` | G2 R1 | **High** | `pcmPlaybackProcessor.js` set nonexistent `rampTotalSamples`/`rampRemainingSamples` | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G2-M1` | G2 R1 | Medium | `async_safety.py` `wait_for(shield(task))` broke cancel priority / `suppress_exceptions` / internal cancel | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G2-M2` | G2 R1 | Medium | `streamingSessionController.js` 404 teardown incomplete + missing `drainingForClose` guard | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G2-M3` | G2 R1 | Medium | `streamingAudioPlayer.js` `captureInitPromise` leaked across `dispose()` + unguarded `onAudioError` | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G2-L1` | G2 R1 | Low | `coordinator.py` nested cleanup sub-timeouts + Case A/B fallback gathers | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G2-L2` | G2 R1 | Low | `session_manager`/`sarvam`/`groq_whisper` pending task retrievers & timeouts | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G2-L3` | G2 R1 | Low | `graph.py` Phase 1 shared monotonic `drain_deadline` | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G2-L4` | G2 R1 | Low | `session_store.py` `acquire_session_lock()` `asyncio.shield(set_task)` skips redundant `EVAL` on `False` | **CLOSED** | Gate 2 R2 (`c0259cdb`) |
| `M32-G3-H1` | G3 R1 | **High** | Missing repeated-cancel tests across 7 sites | **CLOSED** | Gate 3 R2 (`a59f931c`) |
| `M32-G3-M1` | G3 R1 | Medium | Tautological ramp-field typo test in `pcmPlaybackProcessor.test.js` | **CLOSED** | Gate 3 R2 (`a59f931c`) |
| `M32-G3-M2` | G3 R1 | Medium | Tautological WS `get_session_id()` & missing `X-Session-ID` drop check | **CLOSED** | Gate 3 R2 (`a59f931c`) |
| `M32-G3-M3` | G3 R1 | Medium | Missing HTTP `409`/`404` routes, STT 0-call spy, `nodes.py` fail-closed tests | **CLOSED** | Gate 3 R2 (`a59f931c`) |
| `M32-G3-M4` | G3 R1 | Medium | Missing 6 frontend lifecycle tests in `streamingIntegration.test.js` | **CLOSED** | Gate 3 R2 (`a59f931c`) |
| `M32-G3-L1` | G3 R1 | Low | Atomicity spy, forced-`True` decoy, mock OTP recency/cap tests | **CLOSED** | Gate 3 R2 (`a59f931c`) |
| `M32-G3-L2` | G3 R1 | Low | Log variants/`exc_info`, error codes matrix, reporting/50k perf tests | **CLOSED** | Gate 3 R2 (`a59f931c`) |
| `M32-G3-L3` | G3 R1 | Low | `drain_tasks_shielded` already-done `failing` test (`PARTIAL` in R2 -> closed in R3) | **CLOSED** | Gate 3 R3 (`9d4279b6`) |
| `M32-G3-L4` | G3 R1 | Low | Real PostgreSQL concurrent `request_return` race test | **CLOSED** | Gate 3 R2 (`a59f931c`) |

*\*Follow-on edge cases from R1 `M32-G1-M2/M3` were tracked and closed under R2 `M32-G1R2-M2/M3`.*

---

## 3. Round 2 Findings (`16` Total — ALL CLOSED in Wave 5 / Phase 7)

| ID | Gate | Severity | Summary | Status | Verified Closed By |
|---|---|---|---|---|---|
| `M32-G1R2-M1` | G1 R2 | Medium | `nodes.py:424-426` malformed entity bypassed cross-session lockout/throttle | **CLOSED** | Gate 1 R3 (`eed74e22`) |
| `M32-G1R2-M2` | G1 R2 | Medium | `logging.py` trailing token, `Digest`, standalone scheme, glued/escaped, OTP, dict-key & object gaps | **CLOSED** | Gate 1 R3 (`eed74e22`) |
| `M32-G1R2-M3` | G1 R2 | Medium | `reporting.py` scheme-prefixed KV, `Digest` params, missing keys, escaped quotes w/ spaces | **CLOSED** | Gate 1 R3 (`eed74e22`) |
| `M32-G1R2-L1` | G1 R2 | Low | `status == "ended"` drift vs `status != "active"` in `graph.py` & `protocol.py` | **CLOSED** | Gate 1 R3 (`eed74e22`) |
| `M32-G1R2-L2` | G1 R2 | Low | `ttl_seconds` bool guards, dead `main.py` `path_params`, 6-pass truncation strip | **CLOSED** | Gate 1 R3 (`eed74e22`) |
| `M32-G2R2-M1` | G2 R2 | Medium | `streamingAudioPlayer.js` sibling `playbackInitPromise` lacked identity guard/`dispose()` reset/`catch` guard | **CLOSED** | Gate 2 R3 (`e065c45e`) |
| `M32-G2R2-L1` | G2 R2 | Low | `coordinator.py:1679-1691` `_outer_cleanup` `CancelledError` guard | **CLOSED** | Gate 2 R3 (`e065c45e`) |
| `M32-G2R2-L2` | G2 R2 | Low | Immediate `_retrieve_task_exception` after `.cancel()` in `session_manager`/`sarvam`/`groq_whisper` | **CLOSED** | Gate 2 R3 (`e065c45e`) |
| `M32-G2R2-L3` | G2 R2 | Low | `streamingSessionController.js:746` post-await `drainingForClose` bail & HTTP 404 `isAudioSuspended: false` | **CLOSED** | Gate 2 R3 (`e065c45e`) |
| `M32-G2R2-L4` | G2 R2 | Low | `32-architecture-and-hardening-plan.md` Wave 4/5 behavioral sync (line numbers closed via `M32-G2R3-L1`) | **CLOSED (Phase 7)** | Phase 7 doc sync |
| `M32-G3R2-L1` | G3 R2 | Low | Direct tests for `nodes.py:424-437,815-816`, Case A fallback cancel, STT timeout retriever | **CLOSED** | Gate 3 R3 (`9d4279b6`) |
| `M32-G3R2-L2` | G3 R2 | Low | Loop exception handler + `gc.collect()` on `drain_tasks_shielded([failing])` + `_internal_cancel` both modes | **CLOSED** | Gate 3 R3 (`9d4279b6`) |
| `M32-G3R2-L3` | G3 R2 | Low | Forced-`True` decoy `is_decoy=True, pending_customer_id=1` isolation | **CLOSED** | Gate 3 R3 (`9d4279b6`) |
| `M32-G3R2-L4` | G3 R2 | Low | Explicit `Event` gates, cleanup flags, PG error code/DB read, worklet assertions, overlapping init resolves | **CLOSED** | Gate 3 R3 (`9d4279b6`) |
| `M32-G3R2-L5` | G3 R2 | Low | Multi-token/trailing-token/`Digest`/dict-key/object/50k perf tests | **CLOSED** | Gate 3 R3 (`9d4279b6`) |
| `M32-G3R2-L6` | G3 R2 | Low | `_make_settings()` explicitly pins `enable_live_provider_tests=False` | **CLOSED** | Gate 3 R3 (`9d4279b6`) |

---

## 4. Round 3 Residual Findings (`1` Closed in Phase 7 + `6` Accepted Non-Blocking Low)

| ID | Gate | Severity | Status | Summary / Deferral Rationale |
|---|---|---|---|---|
| `M32-G2R3-L1` | G2 R3 | Low | **CLOSED (Phase 7)** | Updated shifted line citations in `docs/milestones/32-architecture-and-hardening-plan.md` (`coordinator.py`, `sarvam.py`, `groq_whisper.py`, `graph.py`, `nodes.py`, `main.py`, `streamingSessionController.js`) |
| `M32-G1R3-L1` | G1 R3 | Low | **ACCEPTED (Deferred)** | Standalone space-separated `Basic|Token|Digest [REDACTED] <cred>` and `token|key=Basic [REDACTED] <cred>` trailing-token gap (synthetic double-redacted shape) |
| `M32-G1R3-L2` | G1 R3 | Low | **ACCEPTED (Deferred)** | Multi-token auth header/KV whose first token is non-`[REDACTED]` drops scheme word in pass 1, leaving 8+-char lowercase trailing token |
| `M32-G1R3-L3` | G1 R3 | Low | **ACCEPTED (Deferred)** | Pre-existing `x-api-key: [REDACTED] secret123` trailing token and non-string `int` phone value in `sanitize_log_payload()` |
| `M32-G3R3-L1` | G3 R3 | Low | **ACCEPTED (Deferred)** | Redundant `if/else` in `key=` loop and missing `"sec1"` assertion on `Bearer "sec1" "sec2"` (both verified redacted in memory) |
| `M32-G3R3-L2` | G3 R3 | Low | **ACCEPTED (Deferred)** | Sarvam/Groq `close()` timeout test checks combined retriever behavior without `elapsed >= 0.9s` assertion |
| `M32-G3R3-L3` | G3 R3 | Low | **ACCEPTED (Deferred)** | Minor fixture polish (`st_lock.otp_challenge`, `await cap2`, unpinned unused API-key fields in `_make_settings()`) |

---

## 5. Gate 4 Pre-Publication Findings (`3` Total — ALL CLOSED Pre-Commit)

Audited by fresh read-only `research` subagent (`Model="pro"`, conversation ID `9500fa8c1806b2848a3e3f1e9bea5b6d`), verdict **`PASS WITH DOCUMENTED LIMITATIONS`** (`0C / 0H / 0M / 3L`, all 17 checklist items PASS).

| ID | Gate | Severity | Status | Summary & Pre-Commit Resolution |
|---|---|---|---|---|
| `M32-G4-L1` | G4 Pre-Pub | Low | **CLOSED (Pre-Commit)** | Clarified in `docs/milestones/32-architecture-and-hardening-plan.md:143` that `_clearPendingTokenRaf()` is called in `_cleanupOnFatalClose()` (`L349`) and HTTP 404 (`L847`), not in `_finishGoodbyeDrain()` |
| `M32-G4-L2` | G4 Pre-Pub | Low | **CLOSED (Pre-Commit)** | Corrected `backend/app/agents/auth_agent.py` diff-stat cell typo in `docs/milestones/32-implementation-and-remediation-report.md:40` from `` `+29/-` `` to `` `29` lines (`+18/-11`) `` |
| `M32-G4-L3` | G4 Pre-Pub | Low | **CLOSED (Pre-Commit)** | Annotated historical Wave 4 `nodes.py:437` citations as *(now `L438` post-Wave 5)* in `32-implementation-and-remediation-report.md:86`, `32-regression-test-report.md:30`, and `32-remediation-ledger.md:36` |
