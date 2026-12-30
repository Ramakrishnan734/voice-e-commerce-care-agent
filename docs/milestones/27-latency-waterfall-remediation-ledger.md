# Milestone 27 — Remediation Ledger

**Milestone:** `27 — Live Latency Waterfall Instrumentation`
**Date:** `2026-12-30`
**Baseline:** `main` @ `b2177d1bf2255685aefac5e122e74ca02283ace5`
**Current Authoritative Audit (`c5c13e715760d6aaa6c1527e3df3868b`):** **`PASS`** (`0 Critical / 0 High / 0 Medium / 3 Low`)

---

## 1. Pre-Audit Fixes (5 / 5 Closed)

| Item | Summary | Status |
|---|---|---|
| `PRE-1` | Aligned `getDiagnostics().latency` summary fields to `buildTurnWaterfall()` output (`milestones` / `stages`). | `CLOSED` |
| `PRE-2` | Added `lastVadSpeechStart` / `pendingBargeInInterruptedTurnKey` / `bargeInVadStartBackendMs` tracking for `vad_barge_in` attribution (hardened further in `M27-AUD-M1` & `R2-L3`). | `CLOSED` |
| `PRE-3` | Marked `interrupt_recv_to_flush` as `unavailable` with note `pre_flushed_by_client_stop` on manual `stopSpeaking()`. | `CLOSED` |
| `PRE-4` | Scoped `buildSessionSummary()` calibration and WS handshake events to `activeEpoch` (hardened further in `M27-AUD-L2` & `R2-L4`). | `CLOSED` |
| `PRE-5` | Added guards against negative server scalar durations (hardened further in `M27-AUD-M3` & `L1`). | `CLOSED` |

---

## 2. Code & Security Audit Round 1 (`8823cbb4` → `8 / 8` Closed; Non-Regression Verified by `c5c13e71`)

| ID | Severity | Issue Summary | Root Fix & Runtime Evidence (`file:line`) | Test Evidence (`file:line`) | Status |
|---|---|---|---|---|---|
| `M27-AUD-M1` | Medium | Stale `lastVadSpeechStart` misattributed during `vad_barge_in` | Cleared `lastVadSpeechStart` on `vad.speech_end`/`stt.final`/`turn.agent_result`/`playback.*`/`turn.superseded`/consume; added epoch, `turnKey !==`, `newerThanOwn`, symmetric `±10000 ms` guard, and `wasOpen` gate (`latencyTracker.js:568-604, 1032-1066, 1105-1108`). | `latencyWaterfall.test.js:1215-1294` *(test sub-cases strengthened in `M27-AUD-R2-M1`)* | `VERIFIED CLOSED` |
| `M27-AUD-M2` | Medium | `totalMeasurableTurnMs` returned `null` when `metrics.turn_waterfall` (`BACKEND_REPORTED`) arrived last | Filtered `turn.events` to `FRONTEND_MONOTONIC` before `computeClockSafeDuration` (`latencyWaterfall.js:905-911`). | `latencyWaterfall.test.js:1296-1312` | `VERIFIED CLOSED` |
| `M27-AUD-M3` | Medium | Negative `cancel_propagation_ms` / `total_ms` / REST OTP `total_ms` passed through | Added `sanitizeNonNegativeMs()` emitting `negative_duration` warning (`latencyWaterfall.js:133-140, 380, 976-978`). | `latencyWaterfall.test.js:1314-1338` | `VERIFIED CLOSED` |
| `M27-AUD-M4` | Medium | Mobile `@media (max-width: 639px)` waterfall overrides shadowed by base/tablet rules | Moved mobile waterfall rules after base and `@media (max-width: 1023px)` (`App.css:1188, 1252, 1375, 1381`). | `latencyWaterfall.test.js:1340-1357` | `VERIFIED CLOSED` |
| `M27-AUD-L1` | Low | `makeScalarStage()` silently accepted negative server scalars without warning | Emitted `MEASUREMENT_STATUS.INVALID`, `durationMs: null`, `note: "negative_duration"`, and `warnings.add("negative_duration")` (`latencyWaterfall.js:173-190`). | `latencyWaterfall.test.js:748-770, 1314-1338` | `VERIFIED CLOSED` |
| `M27-AUD-L2` | Low | `buildSessionSummary()` leaked prior-epoch calibration onto uncalibrated current epoch | Gated `rttMs`, `serverOffsetMs`, `heartbeatEpoch`, and `hasHeartbeatSync` on `calMatchesEpoch` (`latencyWaterfall.js:1015-1018, 1048-1074`). | `latencyWaterfall.test.js:1359-1373` | `VERIFIED CLOSED` |
| `M27-AUD-L3` | Low | Orphan turn left open on failed `startCapture()`; WS MP3 `empty`/`decode_unavailable` misclassified | Emitted `capture.cancelled(start_failed)` (`streamingSessionController.js:541-544`), defaulted WS MP3 `played === false && !reason` to `"start_failed"` (`:1418`), mapped failure reasons to `"failed"` (`latencyTracker.js:951-958`). | `latencyWaterfall.test.js:1375-1390` *(expanded with `decode_error` in `R2-L4`)* | `VERIFIED CLOSED` |
| `M27-AUD-L4` | Low | Polish: `ts_ms < UINT32_MOD`, `rttMs >= 0`, `completed -> completed_truncated`, `missing_heartbeat_sync`, eviction pointer cleanup, OTP `preempted_by_ws`, panel memoization/footers | Implemented across `latencySchema.js:548-550`, `latencyTracker.js:187-203, 872-876, 1125-1127`, `latencyWaterfall.js:838-840`, `streamingSessionController.js:1282-1284, 1403-1405`, `LatencyWaterfallPanel.jsx`. | `latencyWaterfall.test.js:1392-1466` | `VERIFIED CLOSED` |

---

## 3. Code & Security Audit Round 2 (`a5452b12` → `5 / 5` Verified Closed by `c5c13e71`)

| ID | Severity | Issue Summary | Root Fix & Runtime Evidence (`file:line`) | Test Evidence (`file:line`) | Round 3 Status |
|---|---|---|---|---|---|
| `M27-AUD-R2-M1` | Medium | False-green `M27-AUD-M1` test sub-cases (missing `playback.stopped`, unseeded `lastVadSpeechStart`, nonexistent `trk.currentEpoch ?? trk.activeEpoch`) | Rewrote Repro 2 with real playback + `playback.stopped` assertion + seeded stale `t-abandoned` (`11000 ms`); rewrote late `t4` sub-case using `trk.connectionEpoch`, seeded fresh `t5` (`60050 ms`), and strict `bargeInVadStartBackendMs`/`pendingBargeInInterruptedTurnKey`/`outcome` assertions. | `latencyWaterfall.test.js:1250-1294` | `VERIFIED CLOSED` |
| `M27-AUD-R2-L1` | Low | `getFeAnchor()` fallback omitted `FRONTEND_MONOTONIC` filter | Filtered `(turn.events || []).find(...)` to `FRONTEND_MONOTONIC` with numeric `monotonicMs` (`latencyWaterfall.js:34-39`). | `latencyWaterfall.test.js:1468-1488` | `VERIFIED CLOSED` |
| `M27-AUD-R2-L2` | Low | `makeScalarStage()` coerced `status: "invalid"` to `"unavailable"` when `value` was non-numeric | Preserved `MEASUREMENT_STATUS.INVALID` (`latencyWaterfall.js:153-171`) and propagated `vadSpanNote` (`:444-462, 501-511`). | `latencyWaterfall.test.js:1490-1507` | `VERIFIED CLOSED` |
| `M27-AUD-R2-L3` | Low | Proximity guard bypassed when `interruptTs === null`; eager `completed_truncated` suppressed mid-playback `bargeInStopMs` | Required valid finite uint32 `interruptTs` in `recordVadEvent()` (`latencyTracker.js:586-600`) and `recordResponseInterrupted()` (`:1032-1066`, failing closed and clearing pending key); allowed `truncatedStillPlaying` attribution while preserving `completed_truncated` outcome. | `latencyWaterfall.test.js:1509-1554` | `VERIFIED CLOSED` |
| `M27-AUD-R2-L4` | Low | `buildSessionSummary()` ignored `activeEpoch === 0` & lacked finite/non-negative `rttMs` checks; `buildRestOtpWaterfall()` lacked FE filter/warning; `LatencyWaterfallPanel.jsx` showed `±uncertaintyMs` on `invalid` calibrated E2E; test polish | Updated `buildSessionSummary()` (`latencyWaterfall.js:1015-1018, 1048-1074`), `buildRestOtpWaterfall()` (`:319-325`), `LatencyWaterfallPanel.jsx:208-224`, relaxed `M27-AUD-M4` regex, added `decode_error` to `M27-AUD-L3`, and added `UINT32_MOD` / `activeEpoch=0` / negative `rttMs` / negative calibrated E2E tests. | `latencyWaterfall.test.js:1344-1345, 1384-1389, 1556-1599` | `VERIFIED CLOSED` |

---

## 4. Accepted Residual Low Items (From `c5c13e71` `PASS` Audit — Optional M31/M32 Follow-Up)

| ID | Severity | Location | Summary |
|---|---|---|---|
| `M27-AUD-R3-L1` | Low | `latencyTracker.js:951-963, 1033-1037` | Clear `pendingBargeInInterruptedTurnKey` on `playback.ended`/`mp3_finished`/`eos_noop` and exclude `!turn.byName?.["playback.eos_noop"]` in `truncatedStillPlaying`. |
| `M27-AUD-R3-L2` | Low | `latencyTracker.js:1044-1047`, `latencySchema.js:542-552`, `latencyWaterfall.js:1019-1031, 1049` | Validation symmetry hardening for direct non-controller callers (`Math.floor` on `interruptTs`, finite checks in `estimateBackendToFrontendMs()`, `activeEpoch = null` handling in `buildSessionSummary()`). |
| `M27-AUD-R3-L3` | Low | `latencyWaterfall.test.js:476`, `latencyWaterfall.js:319-325`, `LatencyWaterfallPanel.jsx:218-224` | Direct unit assertions missing for `buildRestOtpWaterfall()` non-FE filtering and `LatencyWaterfallPanel` invalid calibrated-E2E subtitle; minor test-name wording nit at `:476`. |

*Previously deferred M26 items (`M26-PR-L1`, `M26-PR-L2`, `M26-PR-L3`) remain untouched and deferred to M31/M32.*
