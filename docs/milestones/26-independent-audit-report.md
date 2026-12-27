# Milestone 26 — Independent Audit Report

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Final Independent Audit Verdict:** **`PASS`** (`0 Critical / 0 High / 0 Medium / 3 Low`, subagent `5eb9498c51fed67775c4eb4b8c9c387e`)

---

## 1. Reviewer Model Disclosure & Complete Review History
- **Claude Opus / Claude Sonnet:** **Unavailable** as selectable subagent models in this execution environment and **NOT used** for any M26 review.
- **Actual Independent Reviewers Used:** Fresh, strictly read-only `research` subagents running **`Model="pro"`**:

| Review Gate | Subagent Conversation ID | Role | Model | Verdict | Counts (`C/H/M/L`) | Status |
|---|---|---|---|---|---|---|
| **Gate 1 — Architecture (Round 3)** | `07626d95ba2b7db157c1df7ab206973a` | Independent M26 Gate 1 Architecture Reviewer | `pro` | `PASS` | `0 / 0 / 0 / 0` | Historical (approved D1–D6) |
| **Phase 4 — Initial Code & Security Audit** | `71432cb02f9a721d5bd973cf1213bbd1` | Independent M26 Code & Security Auditor | `pro` | `ACTION REQUIRED` | `0 / 4 / 6 / 7` | Remediated (`17/17` closed) |
| **Phase 5 — Remediation Re-Audit** | `7eb3f7801eebb6d485e41394d3b8d9f7` | Independent M26 Remediation Re-Auditor | `pro` | `PASS` | `0 / 0 / 0 / 3` | **Superseded by `d1a82d80`** *(missed `M26-FA-H1`, `M1`–`M3`, and Trigger A of `M4`)* |
| **Final Acceptance Audit (on `d4adc13`)** | `d1a82d80ab319f753da6974298651297` | Independent M26 Final Acceptance Auditor | `pro` | `ACTION REQUIRED` | `0 / 1 / 4 / 9` (`11` real defects + `3` concerns) | Remediated (`13/13` code/test closed; `M26-FA-L8` docs aligned) |
| **Post-Remediation Final Audit** | `5eb9498c51fed67775c4eb4b8c9c387e` | Independent M26 Post-Remediation Final Auditor | `pro` | **`PASS`** | **`0 / 0 / 0 / 3`** | **CURRENT AUTHORITATIVE VERDICT** |

*Note:* Earlier subagent JSONL transcript logs (`07626d95...`, `71432cb0...`) are not mounted inside the resumed container session; `d1a82d80...` and `5eb9498c...` directly inspected live repository source, diffs, tests, built `frontend/dist/assets/` bundles, and executed read-only Node reproducers.

---

## 2. Final Acceptance Audit Summary (`d1a82d80ab319f753da6974298651297`, on `d4adc13`)
- Returned **`ACTION REQUIRED`** (`0 Critical / 1 High / 4 Medium / 9 Low`, consisting of `11` real defects and `3` non-blocking concerns):
  - `M26-FA-H1` (High): REST OTP `audio_base64` silently dropped after any naturally drained WS turn.
  - `M26-FA-M1` (Medium): Delayed backend `auth.py` `response.interrupted(reason="otp_submitted")` stopped active REST OTP playback.
  - `M26-FA-M2` (Medium): Incoming WS PCM/MP3 audio failed to stop active REST OTP `AudioBufferSourceNode` when `queue.activeGenerationId === 0`.
  - `M26-FA-M3` (Medium): Fatal protocol closes (`unsupported_version`, `json_too_large`, `payload_too_large`) reused code `1000` and displayed `"Call ended"`.
  - `M26-FA-M4` (Medium): Delayed `flushed` callbacks clobbered active `uiState: "processing"` (PCM ramp overlap) and `uiState: "speaking"` / `playbackState: "playing"` (delayed interrupt during MP3 Turn 2).
  - `M26-FA-L1`..`L6` (Low real defects) and `M26-FA-L7`..`L9` (Low non-blocking concerns).
- Full item-by-item closure is recorded in [26-remediation-ledger.md](26-remediation-ledger.md).

---

## 3. Post-Remediation Final Audit Summary (`5eb9498c51fed67775c4eb4b8c9c387e`)
- **Verdict:** **`PASS`** (`0 Critical / 0 High / 0 Medium / 3 Low`, `+ 1` non-blocking concern, `2` pre-existing minor observations).
- **Verified Closed (`13 / 13` code & test findings):** `M26-FA-H1`, `M26-FA-M1`–`M4`, `M26-FA-L1`–`L7`, and `M26-FA-L9` — all verified via code inspection, `8/8` (`81/81`) Vitest run, and targeted read-only Node reproducers. `M26-FA-L8` (documentation alignment) is closed in this documentation commit.
- **Security & Boundary Checks:**
  - Protected files (`backend/`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/src/hooks/useVoiceRecorder.js`, `frontend/src/styles/tokens.css`, `docs/STREAMING_PROTOCOL.md`): **0** modifications.
  - Built worklets (`pcmCaptureProcessor-BUuFkMvv.js` `10,602 B`, `pcmPlaybackProcessor-BRkD7iUx.js` `23,273 B`): byte-identical to source (`cmp -s`), zero `import`/`require` statements.
  - `TC-UI16` / XSS scan: **0** violations across non-test `frontend/src/`.

---

## 4. Accepted Non-Blocking Low Findings (Post-Audit Snapshot — Unmodified Code)
No runtime code changes were made after `5eb9498c` returned `PASS` so the committed code matches the audited code verbatim. Tracked for M31/M32 follow-up hardening:

| ID | Severity | Location | Impact & Minimal Fix |
|---|---|---|---|
| `M26-PR-L1` | Low | `pcmPlaybackProcessor.js:315-322` | `fenceOnly: true` clears a stale ring without resetting `PLAYING`/`BUFFERING` to `IDLE` (backend M24 does not emit `fallback` after PCM chunks, so only reachable on anomalous input; self-heals on next turn/reset). Fix: reset `state = "IDLE"` and `lastOutputSample = 0` after clearing stale ring inside `fenceOnly`. |
| `M26-PR-L2` | Low | `streamingSessionController.js:274-294` | `_cleanupOnFatalClose` does not bump `callToken` or abort an in-flight REST OTP POST, allowing a late OTP response to flip `uiState` from `"error"` to `"idle"` (retaining `errorMessage` and `sessionId: null`). Fix: add `this.callToken += 1; this._abortActiveRequest();` at top of `_cleanupOnFatalClose`. |
| `M26-PR-L3` | Low | `streamingSessionController.js:394-435` | `toggleMic()` lacks a cross-call `callToken`/`micToggleSeq` ownership guard across `startCall()`/`endCall()`. Fix: capture `token` and `micToggleSeq` and check before `setCaptureEnabled(false)` and `finally`. |

### Additional Non-Blocking Concern & Pre-Existing Minor Observations
- **Non-blocking concern:** Delayed `otp_submitted` arriving during in-flight REST POST or `decodeAudioData` after a drained WS turn briefly sets `uiState` to `"idle"`/`"listening"` until audio begins (`uiFinal: "speaking"`).
- **Pre-existing observations (outside remediation diff):** (1) `dispose()`/`resetForNewCall()` do not clear `captureInitPromise` if `getUserMedia` is pending across call restart; (2) when `M26-FA-M2` stops REST OTP `AudioBufferSourceNode` upon an accepted WS chunk, `playbackState` stays `"playing"` during prebuffer/decode.
