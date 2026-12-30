# Milestone 27 — Independent Audit Report

**Milestone:** `27 — Live Latency Waterfall Instrumentation`
**Date:** `2026-12-30`
**Final Independent Audit Verdict:** **`PASS`** (`0 Critical / 0 High / 0 Medium / 3 Low`, subagent `c5c13e715760d6aaa6c1527e3df3868b`)

---

## 1. Reviewer Model Disclosure & Complete Review History
- **Claude Opus / Claude Sonnet:** **Unavailable** as selectable subagent models in this execution environment and **NOT used** for any M27 review.
- **Actual Independent Reviewers Used:** Fresh, strictly read-only `research` subagents running **`Model="pro"`**.

| Review Gate | Subagent Conversation ID | Role | Model | Verdict | Counts (`C/H/M/L`) | Status |
|---|---|---|---|---|---|---|
| **Phase 2 — Architecture R1** | `c40ec063902de689fb20fb24299c508d` | Independent M27 Architecture Reviewer | `pro` | `ACTION REQUIRED` | `0 / 4 / 5 / 2` | Remediated in Rev 2 (`9/11` closed in R2) |
| **Phase 2 — Architecture R2** | `d12d16b28dc6d730d9e7c70778c998c0` | Independent M27 Architecture Re-Reviewer | `pro` | `ACTION REQUIRED` | `0 / 0 / 2 / 3` | Remediated in Rev 3 |
| **Phase 2 — Architecture R3** | `7def43822d7c6129a497ebe460bf8a9b` | Independent M27 Architecture Final Verifier | `pro` | `ACTION REQUIRED` | `0 / 0 / 1 / 3` | Remediated in Rev 4 |
| **Phase 2 — Architecture R4** | `7ee14bb590843c8e0c082c381735182e` | Independent M27 Architecture Round 4 Verifier | `pro` | **`PASS`** | **`0 / 0 / 0 / 0`** | **Approved Rev 4 architecture** |
| **Phase 8 — Code & Security Audit R1** | `8823cbb4f0e3a7c2497f3e8a986ce287` | Independent M27 Code & Security Auditor | `pro` | `ACTION REQUIRED` | `0 / 0 / 4 / 4` | Remediated (`M27-AUD-M1`..`M4`, `L1`..`L4`) |
| **Phase 8 — Code Audit R2 (Aborted)** | `897499f4d2e2e960b03ebe16a4d4e716` | Independent M27 Round 2 Code & Security Re-Auditor | `pro` | `ERROR (Quota)` | `n/a` | Did not execute (`resource_exhausted` individual quota); re-run after quota reset |
| **Phase 8 — Code & Security Audit R2** | `a5452b122318a0234c5c561cabd20f2d` | Independent M27 Round 2 Code & Security Re-Auditor | `pro` | `ACTION REQUIRED` | `0 / 0 / 1 / 4` | Verified R1 runtime fixes; flagged `R2-M1` (false-green test) & `R2-L1`..`L4` |
| **Phase 8 — Code & Security Audit R3** | `c5c13e715760d6aaa6c1527e3df3868b` | Independent M27 Round 3 Final Code & Security Auditor | `pro` | **`PASS`** | **`0 / 0 / 0 / 3`** | **CURRENT AUTHORITATIVE VERDICT** |

*Note:* Audits R1–R3 inspected live repository source files, diffs against `b2177d1bf2255685aefac5e122e74ca02283ace5`, and tests in strictly read-only mode (no files modified). Automated test/build runs (`112/112` FE, `vite build`, `443 passed, 6 skipped` BE) were executed immediately before Audit R3.

---

## 2. Final Audit Summary (`c5c13e715760d6aaa6c1527e3df3868b`)
- **Verdict:** **`PASS`** (`0 Critical / 0 High / 0 Medium / 3 Low`).
- **Round 2 Closures Verified (`5 / 5`):** `M27-AUD-R2-M1`, `M27-AUD-R2-L1`, `M27-AUD-R2-L2`, `M27-AUD-R2-L3`, `M27-AUD-R2-L4` — all verified in both runtime code and tests (with minor optional assertion note in `R3-L3`).
- **Round 1 Non-Regression Verified (`8 / 8`):** `M27-AUD-M1`..`M4` and `L1`..`L4` all `INTACT`.
- **Security, Privacy & Boundary Checks:**
  - Protected files (`backend/`, `docs/STREAMING_PROTOCOL.md`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/src/hooks/useVoiceRecorder.js`, `frontend/src/styles/tokens.css`, `frontend/src/App.jsx`, `frontend/src/audio/`): **0** modifications.
  - `git diff --check`: Clean (`DIFF_CHECK_OK`).
  - `TC-UI16` & XSS scan: **0** matches across non-test `frontend/src/`; no `console.*`, `localStorage`, `sessionStorage`, `indexedDB`, or `fetch()` calls in new runtime files.
  - Privacy: `sanitizeLatencyMetadata()` enforces closed allowlists and drops unknown keys, free text, non-finite numbers, and non-primitives; transcripts, audio bytes/base64, OTP codes, phone numbers, `devMockOtp`, and raw error messages are excluded.
  - Secrets: No real secrets in M27 files (synthetic test inputs only in `latencyWaterfall.test.js:491,493,513`).
  - Clock-domain safety, bounded memory (`20` turns / `56+8` events / `64` session / `32` warnings / `32` flush reasons), StrictMode cleanup, and `VITE_STREAMING_VOICE_ENABLED=false` isolation: all verified.

---

## 3. Accepted Residual Low Findings (Post-Audit Snapshot — Unmodified Code)
No runtime or test code edits were made after `c5c13e71` returned **`PASS`** so the committed code matches the audited snapshot verbatim. Tracked for optional M31/M32 follow-up hardening alongside deferred M26 items (`M26-PR-L1`..`L3`):

| ID | Severity | Location | Summary & Optional Follow-Up |
|---|---|---|---|
| `M27-AUD-R3-L1` | Low | `latencyTracker.js:951-963, 1033-1037` | `playback.ended`/`mp3_finished`/`eos_noop` do not clear `pendingBargeInInterruptedTurnKey`, and `truncatedStillPlaying` does not exclude `!turn.byName?.["playback.eos_noop"]`. No incorrect `bargeInStopMs` is emitted (requires `playback.stopped`), though rare out-of-order sequences could write internal `bargeInVadStartBackendMs`. |
| `M27-AUD-R3-L2` | Low | `latencyTracker.js:1044-1047`, `latencySchema.js:542-552`, `latencyWaterfall.js:1019-1031, 1049` | Minor validation symmetry hardening for direct non-controller callers (`Math.floor(env.ts_ms)` on `interruptTs`, finite type checks in `estimateBackendToFrontendMs()`, and `activeEpoch = null` with zero epoch>0 events in `buildSessionSummary()`). |
| `M27-AUD-R3-L3` | Low | `latencyWaterfall.test.js:476`, `latencyWaterfall.js:319-325`, `LatencyWaterfallPanel.jsx:218-224` | Verified correct in code, but lacks direct unit assertions for `buildRestOtpWaterfall()` non-FE event filtering/warning forwarding and `LatencyWaterfallPanel.jsx` invalid calibrated-E2E subtitle rendering; test title at `:476` says `"UUID v4 discarded_turn_id"` while `TURN_ID_TOKEN_RE` accepts `/^[a-zA-Z0-9_-]{1,64}$/`. |
