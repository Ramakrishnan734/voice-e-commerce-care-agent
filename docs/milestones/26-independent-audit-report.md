# Milestone 26 — Independent Audit Report

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Final Audit Verdict:** **`PASS`** (`0 Critical / 0 High / 0 Medium / 3 Low`)

---

## 1. Reviewer Model Disclosure
- **Claude Opus / Claude Sonnet:** **Unavailable** as selectable subagent models in this execution environment and **NOT used** for any M26 review.
- **Actual Independent Reviewers Used:** Fresh, strictly read-only `research` subagents running **`Model="pro"`**:

| Review Gate | Subagent Conversation ID | Role | Model | Verdict | Counts (`C/H/M/L`) |
|---|---|---|---|---|---|
| **Gate 1 — Architecture (Round 3)** | `07626d95ba2b7db157c1df7ab206973a` | Independent M26 Gate 1 Architecture Reviewer | `pro` | `PASS` | `0 / 0 / 0 / 0` |
| **Phase 4 — Code & Security Audit** | `71432cb02f9a721d5bd973cf1213bbd1` | Independent M26 Code & Security Auditor | `pro` | `ACTION REQUIRED` | `0 / 4 / 6 / 7` |
| **Phase 5 — Remediation Re-Audit** | `7eb3f7801eebb6d485e41394d3b8d9f7` | Independent M26 Remediation Re-Auditor | `pro` | **`PASS`** | **`0 / 0 / 0 / 3`** |

*Note on transcript availability:* In the resumed container session, local JSONL transcript logs for earlier subagents (`07626d95...`, `71432cb0...`) are not mounted; the Phase 5 re-auditor (`7eb3f780...`) directly inspected the live repository source, tests, git diff, and built `frontend/dist/assets/` bundles.

---

## 2. Phase 5 Remediation Re-Audit Summary (`7eb3f7801eebb6d485e41394d3b8d9f7`)

- **All 17 Phase 4 Findings (`M26-AUD-H1`..`H4`, `M1`..`M6`, `L1`..`L7`):** Confirmed **`VERIFIED CLOSED`** with exact `file:line` code and test evidence (detailed in [26-remediation-ledger.md](26-remediation-ledger.md)).
- **All 3 Plan-Review Edge-Case Polishes:** Confirmed implemented and verified:
  1. `streamingSessionController.js:656-658` — `if (flushResult.noop) return;` prevents clobbering `uiState: "speaking"` on duplicate/stale/delayed interrupts.
  2. `pcmPlaybackProcessor.js:298-441` — Cases A/B/C/D keep active Turn N+1 intact on late flush, preserve `pendingFlushMeta.renderedSamples` across mid-ramp `immediate: true` flush, and maintain idempotent ramp/idle behavior.
  3. `streamingAudioPlayer.js:852-905` — `hasValidActivePlayback` guard preserves `resampler`, `playbackState`, and `pendingRampFlush` on delayed interrupts while protecting REST OTP playback (`activeBufferSourceGen === 0`).
- **Security & Boundary Checks:**
  - Modified tracked files: strictly `5` (`frontend/.env.example`, `frontend/src/App.css`, `frontend/src/App.jsx`, `frontend/src/components/CallControls.jsx`, `frontend/src/components/ConversationTranscript.jsx`).
  - Zero edits to `backend/`, `frontend/package.json`, `frontend/src/hooks/useVoiceRecorder.js`, `frontend/src/styles/tokens.css`, or `docs/STREAMING_PROTOCOL.md`.
  - Zero `dangerouslySetInnerHTML`, `\beval\s*\(`, `innerHTML`, `outerHTML`, `document.write`, or `new Function` in non-test `frontend/src/**/*.{js,jsx}`.
  - Zero secrets, hardcoded credentials, or PII in `getDiagnostics()`.
  - Built worklet bundles (`pcmCaptureProcessor-Q7rjSXRt.js`, `pcmPlaybackProcessor-B76WiABY.js`) are byte-identical to source and contain zero `import`/`require` statements.
  - Feature flag `featureFlag.js:6-10` is fail-closed (`false` default; accepts `true` or case-insensitive trimmed `"true"`).
  - `LegacyApp` in `App.jsx` preserves v1 behavior untouched.

---

## 3. Accepted Non-Blocking Low Findings (Post-Re-Audit, Unmodified Code)

No code changes were made after the Phase 5 `PASS` re-audit so that the committed tree matches the audited tree verbatim. The three newly noted Low findings are tracked for follow-up hardening (e.g., M31/M32):

| ID | Severity | Location | Impact & Deferred Fix |
|---|---|---|---|
| `M26-REAUD-L1` | Low | `streamingAudioPlayer.js:458, 889-898`; `pcmPlaybackProcessor.js:407-435`; `streamingSessionController.js:906-914` | If an MP3 Turn 2 (`gen=3`) plays while the PCM worklet is `IDLE` (`minAccepted=0`), a delayed `response.interrupted(1, 2)` posts a fence-only flush without a `fenceOnly` flag; Case D emits `flushed`, setting `uiState` to `listening`/`idle` while MP3 continues playing until `onended`. Fix: pass `fenceOnly: true` and return early in worklet after advancing `minAcceptedGenerationId`. |
| `M26-REAUD-L2` | Low | `streamingAudioPlayer.js:750, 806-813`; `streamingSessionController.js:526-548` | If `source.start()` throws synchronously during REST OTP playback, `onMp3Finished` fires before `playBase64Audio` returns `true`, so the controller sets `uiState: "speaking"` and (on `turn.session_ended`) waits for the `12 s` fallback drain timer. Fix: return `false` from `_playDecodedBuffer` on sync throw and propagate. |
| `M26-REAUD-L3` | Low | `pcmPlaybackProcessor.js:321-357` | If `AudioContext` suspends in the narrow window right after a ramp finishes on the audio thread before `flushed` reaches the main thread (no Turn N+1 yet), `immediate: true` emits a duplicate `flushed(..., renderedSamples: 0, rampCompleted: true)`. Fix: return early when `!fenceAdvanced && !hasActiveStale && state === "IDLE" && pendingFlushMeta === null`. |

### Minor Non-Defect Observations Noted by Re-Auditor
- `streamingIntegration.test.js:689` exercises `_closeForFatalProtocolError` via JSON `unsupported_version` (binary `unsupported_version`/`payload_too_large` and `json_too_large` share the same helper).
- `pcmPlaybackProcessor.js:491-502` `eos_noop` from `BUFFERING` leaves worklet `activeGenerationId` non-zero (controller clears its own `activeGenerationId`).
- `streamingAudioPlayer.js:1167-1172` leaves a settled no-op callback in `flushAckWaiters` on timeout until the next flush/stop/reset.
- If `cancelledGen === 0` during `otp_submit` and a delayed `response.interrupted(1, 2)` arrives after REST OTP audio (`gen === 0`) begins, `result.changed` is `true` so REST OTP audio stops under the fresh server fence.
