# Milestone 26 — Remediation Ledger

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Phase 4 Input:** `0 Critical / 4 High / 6 Medium / 7 Low` (`17` findings from `71432cb02f9a721d5bd973cf1213bbd1`)
**Plan-Review Edge-Case Polishes:** `3` targeted fixes applied before Phase 5 re-audit
**Phase 5 Re-Audit (`7eb3f7801eebb6d485e41394d3b8d9f7`):** **`PASS`** — all `17` Phase 4 findings and `3` polishes **`VERIFIED CLOSED`** (`0 Critical / 0 High / 0 Medium / 3 Low`)

---

## 1. Phase 4 Findings Remediation Table (17 / 17 Verified Closed)

| ID | Severity | Issue Summary | Root Fix & Location | Verification Test Evidence | Re-Audit Status |
|---|---|---|---|---|---|
| `M26-AUD-H1` | High | Client `ws.close(1008/1009)` threw WHATWG `InvalidAccessError` | Added `_closeForFatalProtocolError(reasonCode)` setting `intentionalClose = true` and calling `ws.close(1000, reasonCode)` (`wsVoiceClient.js:230-232, 282-284, 291-299`). | `streamingIntegration.test.js:673-692` | `VERIFIED CLOSED` |
| `M26-AUD-H2` | High | Non-idempotent `flush`/`cancelAndFlush` disrupted active Turn N+1 | Added `noop` guard (`streamingAudioPlayer.js:859-905`), Cases A/C guards (`pcmPlaybackProcessor.js:317-319, 363-373`), and controller early return (`streamingSessionController.js:656-658`). | `pcmPlaybackProcessor.test.js:251-302, 355-376`; `streamingIntegration.test.js:694-717, 900-956` | `VERIFIED CLOSED` |
| `M26-AUD-H3` | High | `dispose()` bumped `connectionEpoch` before posting `shutdown`, dropping shutdown messages | Reordered `dispose()` to run `stopCapture()`, `_stopActiveBufferSource()`, and `_teardownPlaybackNode()` before `connectionEpoch += 1` (`streamingAudioPlayer.js:1272-1275`). | `streamingIntegration.test.js:661-670` | `VERIFIED CLOSED` |
| `M26-AUD-H4` | High | MP3 `FLAG_EOS` + `tts.audio_end` emitted `eos_noop` on idle PCM worklet, killing MP3/goodbye drain | Tracked `mp3HandledGens` and `hasActiveMp3ForGen()` to suppress PCM fallback EOS and ignore `eos_noop` for MP3 gens (`streamingAudioPlayer.js:133, 155-161, 583-595, 635`; `streamingSessionController.js:937`). | `streamingIntegration.test.js:719-752` | `VERIFIED CLOSED` |
| `M26-AUD-M1` | Medium | `activeGenerationId` stayed set after normal completion | Cleared `activeGenerationId = 0` on `drained`, `eos_noop`, MP3 finish, `fallback`, `chunks_sent === 0`, and `!tts_streaming` (`streamingSessionController.js:810, 828, 839, 921-923, 939-941, 960-962`). | `streamingIntegration.test.js:569-571` | `VERIFIED CLOSED` |
| `M26-AUD-M2` | Medium | REST OTP `audio_base64` cut off on `session_ended` and missed `"speaking"` UI state | Set `uiState: "speaking"`, armed goodbye drain on `turn.session_ended`, and added `isRestOtp` handling in `_handleMp3Finished` (`streamingSessionController.js:524-549, 951-958`; `streamingAudioPlayer.js:750, 781, 803, 812`). | `streamingIntegration.test.js:620-633, 770-794` | `VERIFIED CLOSED` |
| `M26-AUD-M3` | Medium | Unfenced MP3 `decodeAudioData` `catch`, post-truncation MP3 splice, missing cross-codec implicit advance | Fenced `catch` on `disposed`/`epoch`/`minAccepted`, stopped appending once `truncated = true`, and added cross-codec implicit advance (`streamingAudioPlayer.js:550-569, 611-633, 647-654, 697-712`). | `streamingIntegration.test.js:719-767` | `VERIFIED CLOSED` |
| `M26-AUD-M4` | Medium | Mid-ramp context suspend used wrong `cancelledGenerationId` and snapped buffered Turn N+1 to `IDLE` | Tracked `pendingRampCancelledGenId` for `ctx.onstatechange` and preserved buffered Turn N+1 across `immediate: true` flush (`streamingAudioPlayer.js:125, 221-237, 559, 621, 921`; `pcmPlaybackProcessor.js:323-356`). | `pcmPlaybackProcessor.test.js:274-288, 316-353`; `streamingIntegration.test.js:796-810` | `VERIFIED CLOSED` |
| `M26-AUD-M5` | Medium | Capture `flush` raced `audio.input.end`; pending `getUserMedia` raced `session.ended` | Added `flush_ack` (`pcmCaptureProcessor.js:195-199`), bounded `flushCaptureAndWait(..., 150)` (`streamingAudioPlayer.js:1119-1120, 1158-1175`), `captureStartEpoch`, and `!drainingForClose` guard (`streamingSessionController.js:369-385`). | `streamingIntegration.test.js:812-853` | `VERIFIED CLOSED` |
| `M26-AUD-M6` | Medium | Rejected/overflowed binary frames polluted `hasActiveAudioForGen` | Checked `result?.accepted`, `frame.generationId >= minAcceptedGenerationId`, `!result.overflowed`, and `byteLength > 0` (`streamingSessionController.js:610-620`). | `streamingIntegration.test.js:855-869` | `VERIFIED CLOSED` |
| `M26-AUD-L1` | Low | `resampler` not reset on `drained` or `processorerror` | Called `this.resampler.reset()` in `_handleProcessorError` and `case "drained"` (`streamingAudioPlayer.js:403, 473`). | `streamingIntegration.test.js:863` | `VERIFIED CLOSED` |
| `M26-AUD-L2` | Low | Cancel button not wired to streaming mic cancel | Wired `cancelMicInput()` → `useStreamingVoice.cancelMic` → `StreamingApp` `onCancelRecording` (`streamingSessionController.js:396-406`; `StreamingApp.jsx:29, 86`). | `streamingIntegration.test.js:812-822` | `VERIFIED CLOSED` |
| `M26-AUD-L3` | Low | Dead field, missing `captureNode.onprocessorerror`, unwrapped ctors, Stop debounce order, error severity, StrictMode note | Cleaned dead `ttsStartRejectedForGen`, added `captureNode.onprocessorerror`, wrapped both `AudioWorkletNode` ctors in `try/catch`, moved `lastStopSentAt` after `cancelledGen <= 0`, downgraded capture errors to warnings, documented StrictMode `dispose()`. | Code review confirmed (`7eb3f780`) | `VERIFIED CLOSED` |
| `M26-AUD-L4` | Low | Drained per-gen leak, partial goodbye field clear, unclamped `session.ready` caps | Added `clearGeneration` pruning (`playbackQueue.js:293-295`; `streamingAudioPlayer.js:468-472`), full `_finishGoodbyeDrain` clears (`streamingSessionController.js:245-267`), and `session.ready` clamping (`wsVoiceClient.js:262-267`). | `streamingIntegration.test.js:679-686` | `VERIFIED CLOSED` |
| `M26-AUD-L5` | Low | Capture biquad could emit `NaN` or unbounded feedback | Clamped mono input to `[-1, 1]` and reset `z1`/`z2` on non-finite output/state (`pcmCaptureProcessor.js:236-237, 246-254`). | `pcmCaptureProcessor.test.js:130-142` | `VERIFIED CLOSED` |
| `M26-AUD-L6` | Low | Missing insecure-context guard, missing MP3 `durationMs`, dot/empty `sessionId` accepted | Added `window.isSecureContext === false` check (`streamingAudioPlayer.js:196-205`), MP3 `durationMs` in `playback_ended` ack (`:761-764, 803`; `streamingSessionController.js:963-965`), and `sessionId` validation (`protocol.js:379-385`). | `protocol.test.js:223-227`; `streamingIntegration.test.js:750-752` | `VERIFIED CLOSED` |
| `M26-AUD-L7` | Low | Missing targeted adversarial/edge regression tests | Added targeted tests across all 6 test files (`24` v1 + `48` M26 = `72` total tests). | Full Vitest suite `72 passed (72)` | `VERIFIED CLOSED` |

---

## 2. Plan-Review Edge-Case Polishes (3 / 3 Verified Closed)

| # | Location | Fix Applied | Regression Test | Status |
|---|---|---|---|---|
| 1 | `streamingSessionController.js:656-658` | Added `if (flushResult.noop) return;` before `_patchState({ uiState: ... })` in `response.interrupted` so duplicate/stale/delayed interrupts do not clobber `"speaking"`. | `streamingIntegration.test.js:900-956` | `VERIFIED CLOSED` |
| 2 | `pcmPlaybackProcessor.js:298-441` | Structured `handleMessage("flush")` into Cases A/B/C/D: Case B preserves `pendingFlushMeta.renderedSamples` for same `cancelledGenerationId` on mid-ramp `immediate: true`; Case A advances `minAcceptedGenerationId` only when a newer valid active generation is playing. | `pcmPlaybackProcessor.test.js:316-353, 355-376` | `VERIFIED CLOSED` |
| 3 | `streamingAudioPlayer.js:852-905` | Added `hasValidActivePlayback` guard (preserving `activeBufferSourceGen > 0` for REST OTP safety) so delayed interrupts advancing `minAccepted` below an active Turn N+1 only evict stale maps and send a fence-only update without resetting `resampler`/`playbackState`. | `streamingIntegration.test.js:927-956` | `VERIFIED CLOSED` |

---

## 3. Open Non-Blocking Low Items (Deferred Post-M26)
Three newly identified Low items from the Phase 5 `PASS` re-audit (`M26-REAUD-L1`, `M26-REAUD-L2`, `M26-REAUD-L3`) are documented without modifying code post-audit — see [26-independent-audit-report.md](26-independent-audit-report.md#3-accepted-non-blocking-low-findings-post-re-audit-unmodified-code).
