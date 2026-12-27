# Milestone 26 — Remediation Ledger

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Initial Published Baseline:** `d4adc135a43012ea75369b72fefe1311e323d71c`
**Current Authoritative Audit (`5eb9498c51fed67775c4eb4b8c9c387e`):** **`PASS`** (`0 Critical / 0 High / 0 Medium / 3 Low`)

---

## 1. Phase 4 Findings Remediation Table (17 / 17 Closed — Historical)

| ID | Severity | Issue Summary | Root Fix & Location | Verification Test Evidence | Status |
|---|---|---|---|---|---|
| `M26-AUD-H1` | High | Client `ws.close(1008/1009)` threw WHATWG `InvalidAccessError` | Added `_closeForFatalProtocolError` (`wsVoiceClient.js`). | `streamingIntegration.test.js` (`M26-AUD-H1/L4`) | `CLOSED` *(UX finished by `M26-FA-M3`)* |
| `M26-AUD-H2` | High | Non-idempotent `flush`/`cancelAndFlush` disrupted active Turn N+1 | Added `noop` guard, Cases A/C, and controller early return. | `pcmPlaybackProcessor.test.js`; `streamingIntegration.test.js` | `CLOSED` |
| `M26-AUD-H3` | High | `dispose()` bumped `connectionEpoch` before posting `shutdown` | Sent `shutdown` before `connectionEpoch += 1`. | `streamingIntegration.test.js` | `CLOSED` |
| `M26-AUD-H4` | High | MP3 `FLAG_EOS` + `tts.audio_end` emitted `eos_noop` on idle PCM worklet | Tracked `mp3HandledGens` and `hasActiveMp3ForGen()`. | `streamingIntegration.test.js` | `CLOSED` |
| `M26-AUD-M1` | Medium | `activeGenerationId` stayed set after normal completion | Cleared on `drained`, `eos_noop`, MP3 finish, `fallback`, `chunks_sent === 0`, `!tts_streaming`. | `streamingIntegration.test.js` | `CLOSED` |
| `M26-AUD-M2` | Medium | REST OTP `audio_base64` cut off on `session_ended` and missed `"speaking"` | Armed goodbye drain on `turn.session_ended` and `isRestOtp` handling. | `streamingIntegration.test.js` | `CLOSED` *(extended by `M26-FA-H1`/`M1`/`M2`)* |
| `M26-AUD-M3` | Medium | Unfenced MP3 `decodeAudioData` `catch`, post-truncation splice, missing cross-codec advance | Fenced `catch`, stopped appending after truncation, added cross-codec advance. | `streamingIntegration.test.js` | `CLOSED` |
| `M26-AUD-M4` | Medium | Mid-ramp suspend used wrong `cancelledGenerationId` and snapped Turn N+1 to `IDLE` | Tracked `pendingRampCancelledGenId` and preserved buffered Turn N+1. | `pcmPlaybackProcessor.test.js`; `streamingIntegration.test.js` | `CLOSED` |
| `M26-AUD-M5` | Medium | Capture `flush` raced `audio.input.end`; `getUserMedia` raced `session.ended` | Added `flush_ack`, `flushCaptureAndWait`, `captureStartEpoch`. | `streamingIntegration.test.js` | `CLOSED` *(hardened by `M26-FA-L5`)* |
| `M26-AUD-M6` | Medium | Rejected/overflowed binary frames polluted `hasActiveAudioForGen` | Guarded with `accepted && !overflowed && byteLength > 0`. | `streamingIntegration.test.js` | `CLOSED` |
| `M26-AUD-L1`..`L7` | Low | Resampler reset, Cancel wiring, error handling/StrictMode notes, per-gen pruning, biquad clamp/`NaN`, `isSecureContext`/MP3 `durationMs`/`sessionId` check, regression tests | All 7 implemented and verified by Phase 5 re-audit `7eb3f780`. | Vitest suite (`72 -> 81` tests) | `CLOSED` |

---

## 2. Final Acceptance Audit Remediation Table (`d1a82d80` → Verified Closed by `5eb9498c`)

| ID | Severity | Classification | Exact File & Function | Root Cause | Remediation Applied | Regression Test | Post-Remediation Audit Status |
|---|---|---|---|---|---|---|---|
| `M26-FA-H1` | High | Real Defect | `streamingAudioPlayer.js` (`playBase64Audio`), `streamingSessionController.js` (`_submitOtpAction`) | Compared cumulative `lastActiveWsGenerationId` against `minAcceptedBeforePost` (`0` after drained WS turn), dropping REST OTP audio. | Snapshotted `wsGenAtPost` and `interruptSeqAtPost` before REST POST; suppressed only on newer WS gen or non-OTP interrupt. | `streamingIntegration.test.js` (`M26-FA-H1`) | `VERIFIED CLOSED` |
| `M26-FA-M1` | Medium | Real Defect | `streamingAudioPlayer.js` (`_playDecodedBuffer`, `cancelAndFlush`) | Sentinel `activeBufferSourceGen = 0` caused delayed `auth.py` `response.interrupted(reason="otp_submitted")` to stop active REST OTP audio. | Added explicit `activeBufferSourceIsRestOtp` flag and `isOtpCancelEcho` guard preserving REST OTP across `otp_submitted`/`otp_submit` echoes. | `streamingIntegration.test.js` (`M26-FA-M1/L2`) | `VERIFIED CLOSED` |
| `M26-FA-M2` | Medium | Real Defect | `streamingAudioPlayer.js` (`handleBinaryFrame`, `_handleMp3Frame`) | Stopping `activeBufferSource` depended on `implicitAdvanceFrom != null`, leaving REST OTP playing under newer WS audio when `queue.activeGenerationId === 0`. | Stopped active REST OTP or older-gen `AudioBufferSourceNode` on accepted non-empty WS PCM/MP3 frames. | `streamingIntegration.test.js` (`M26-FA-M2`) | `VERIFIED CLOSED` |
| `M26-FA-M3` | Medium | Real Defect | `wsVoiceClient.js` (`_closeForFatalProtocolError`, `onclose`, `connect`, `close`), `streamingSessionController.js` (`_handleWsClose`, `_cleanupOnFatalClose`) | Fatal protocol closes reused WHATWG code `1000`, which controller treated as normal `"Call ended"`. | Stored `fatalProtocolErrorCode`/`fatalProtocolErrorMessage`, forwarded in `onClose`, and routed to `_cleanupOnFatalClose` (`uiState: "error"`, `sessionId: null`). | `streamingIntegration.test.js` (`M26-AUD-H1/L4`, `M26-FA-M3/L1`) | `VERIFIED CLOSED` |
| `M26-FA-M4` | Medium | Real Defect | `pcmPlaybackProcessor.js` (`handleMessage`), `streamingAudioPlayer.js` (`cancelAndFlush`, `case "flushed"`), `streamingSessionController.js` (`_handlePlaybackFlushed`) | Delayed `flushed` callbacks clobbered active `processing` and active MP3 `speaking`/`playing`; fence-only flushes lacked silent mode. | Added silent `fenceOnly: true` flag and guarded `playbackState`/`uiState` resets against active `processing`, newer gen, or active `AudioBufferSourceNode`. | `pcmPlaybackProcessor.test.js` (`M26-FA-M4`), `streamingIntegration.test.js` (`asyncPorts: true`) | `VERIFIED CLOSED` |
| `M26-FA-L1` | Low | Real Defect | `streamingSessionController.js` (`_handleWsClose`, `clearError`) | Unrecoverable WS close left `sessionId` set with a closed socket. | Routed unrecoverable close to `_cleanupOnFatalClose`; added `staleClosedSession` cleanup in `clearError()`. | `streamingIntegration.test.js` (`M26-FA-M3/L1`) | `VERIFIED CLOSED` |
| `M26-FA-L2` | Low | Real Defect | `streamingAudioPlayer.js` (`stopActiveBufferSource`), `streamingSessionController.js` (`stopSpeaking`) | Visible Stop button returned `false` when `activeGenerationId === 0` during REST OTP playback. | Added `stopActiveBufferSource()` and invoked it from `stopSpeaking()` when `hasActiveBufferSource` is true (handling goodbye drain too). | `streamingIntegration.test.js` (`M26-FA-M1/L2`) | `VERIFIED CLOSED` |
| `M26-FA-L3` | Low | Real Defect | `streamingAudioPlayer.js` (`_playDecodedBuffer`, `playBase64Audio`, `finalizeMp3Generation`) | Emitted `first_audio_played` before `source.start()` and ignored sync `start()` throw. | Called `source.start()` first, cleaned up and returned `false` on throw, propagated boolean from `playBase64Audio`/`finalizeMp3Generation`. | `streamingIntegration.test.js` (`M26-FA-L3/L6/L7`) | `VERIFIED CLOSED` |
| `M26-FA-L4` | Low | Real Defect | `pcmPlaybackProcessor.js` (`handleMessage`) | Missing `IDLE` no-op guard on `immediate: true` branch emitted duplicate `flushed`/`playback_stopped`. | Short-circuited when `!fenceAdvanced && !hasActiveStale && state === "IDLE" && pendingFlushMeta === null`. | `pcmPlaybackProcessor.test.js` (`M26-FA-L4`), `streamingIntegration.test.js` (`asyncPorts: true`) | `VERIFIED CLOSED` |
| `M26-FA-L5` | Low | Real Defect | `pcmCaptureProcessor.js`, `streamingAudioPlayer.js`, `streamingSessionController.js` | `toggleMic` awaited `flush` before `set_enabled(false)` and `flushAckWaiters` lacked IDs/timeout cleanup. | Added atomic `disableAfterFlush: true` + `flushSeq` echo, `Map`-based correlated `flushAckWaiters` with injected timers and deletion on timeout, and `micTogglePending` guard. | `pcmCaptureProcessor.test.js` (`M26-FA-L5`), `streamingIntegration.test.js` (`asyncPorts: true`) | `VERIFIED CLOSED` |
| `M26-FA-L6` | Low | Real Defect | `wsVoiceClient.js` (`_openSocket`, `_handleMessage`) | `onopen` reset `reconnectAttempts = 0` (flap loop); unguarded `new WebSocketCtor(url)`. | Reset `reconnectAttempts = 0` on `session.ready`; wrapped URL/WebSocket constructor in `try/catch` routing to `onClose`. | `streamingIntegration.test.js` (`M26-FA-L3/L6/L7`) | `VERIFIED CLOSED` |
| `M26-FA-L7` | Low | Concern | `streamingAudioPlayer.js` (`playBase64Audio`, `_handleMp3Frame`) | Uncapped `atob()` input length; stale MP3 drops omitted `staleDroppedChunks += 1`. | Added pre-`atob()` base64 length cap + decoded `byteLength <= maxMp3Bytes` check; incremented `staleDroppedChunks` on stale MP3 drops. | `streamingIntegration.test.js` (`M26-FA-L3/L6/L7`) | `VERIFIED CLOSED` |
| `M26-FA-L8` | Low | Concern | `26-audio-worklet-playback-architecture.md`, `26-independent-audit-report.md`, `26-implementation-report.md`, `26-test-report.md`, `26-remediation-ledger.md`, `PROJECT_STATUS.md` | Stale Gate 1 footer, inaccurate `tts_audio_start_rejected` wording, pre-push status text, superseded audit verdict. | Updated all 6 documentation files to reflect verified code behavior and final `5eb9498c` `PASS` audit. | Manual diff inspection | `CLOSED` (this commit) |
| `M26-FA-L9` | Low | Concern | `pcmPlaybackProcessor.test.js`, `pcmCaptureProcessor.test.js`, `streamingIntegration.test.js` | Synthetic OTP test bypassed drained `lastActiveWsGenerationId`; sync `FakeMessagePort` masked async races. | Added `asyncPorts: true` FIFO queues, `dropCaptureFlushAck`, `startBufferSourceThrows`, `wsConstructorThrows`, and full `H1`/`M1`–`M4`/`L1`–`L7` regression coverage (`72 -> 81` tests). | `npm test -- --run` (`81/81` passed) | `VERIFIED CLOSED` |

---

## 3. Accepted Non-Blocking Low Items (From `5eb9498c` `PASS` Audit — Deferred to M31/M32)

| ID | Severity | Classification | Summary |
|---|---|---|---|
| `M26-PR-L1` | Low | Real Defect (Non-Blocking) | `fenceOnly: true` clears a stale ring without resetting `PLAYING`/`BUFFERING` to `IDLE` on anomalous `fallback` after PCM chunks. |
| `M26-PR-L2` | Low | Real Defect (Non-Blocking) | `_cleanupOnFatalClose` does not bump `callToken` or abort an in-flight REST OTP POST. |
| `M26-PR-L3` | Low | Real Defect (Non-Blocking) | `toggleMic()` lacks cross-call `callToken`/`micToggleSeq` ownership guard across `startCall()`/`endCall()`. |

*See [26-independent-audit-report.md](26-independent-audit-report.md#4-accepted-non-blocking-low-findings-post-audit-snapshot--unmodified-code) for exact locations and minimal fixes.*
