# Milestone 27 — Live Latency Waterfall Implementation Plan

> **Milestone:** `27 — Live Latency Waterfall Instrumentation`
> **Date:** `2026-12-28`
> **Approved Architecture:** [27-latency-waterfall-architecture.md](27-latency-waterfall-architecture.md) (Rev 4, Round 4 **`PASS`** `0C/0H/0M/0L`, `7ee14bb590843c8e0c082c381735182e`)
> **M26 Baseline:** `main` @ `b2177d1bf2255685aefac5e122e74ca02283ace5`
> **Pre-M27 Backup:** `m27_pre_impl_backup_20261228T053811Z.tar.gz` (`28` files, `121,011` B, SHA-256 `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357`)

---

## 1. Ordered Implementation Phases

1. **Phase 4a — Schema, Privacy & Clock Utilities:** Create `frontend/src/observability/latencySchema.js`.
2. **Phase 4b — Bounded Correlated Event Tracker:** Create `frontend/src/observability/latencyTracker.js`.
3. **Phase 4c — Waterfall Builder & Text Formatter:** Create `frontend/src/observability/latencyWaterfall.js`.
4. **Phase 4d — WS Client Calibration & Lifecycle Hooks:** Update `frontend/src/streaming/wsVoiceClient.js`.
5. **Phase 4e — Controller Instrumentation Integration:** Update `frontend/src/streaming/streamingSessionController.js` & `frontend/src/hooks/useStreamingVoice.js`.
6. **Phase 4f — Collapsible Diagnostic Panel UI:** Create `frontend/src/components/LatencyWaterfallPanel.jsx`; mount in `frontend/src/components/StreamingApp.jsx`; add `.vc-waterfall-*` styles in `frontend/src/App.css`.
7. **Phase 5 — Targeted Unit & Async Integration Tests:** Create `frontend/src/observability/latencyWaterfall.test.js`.
8. **Phase 6 — Full Regression Suites:** Run `frontend` Vitest, `vite build`, worklet byte-identity/zero-import check, and `backend` offline pytest (`ENABLE_LIVE_PROVIDER_TESTS=false`).
9. **Phase 7 — Static, Security & Protected-File Checks:** `git diff --check`, protected-file check, secret scan, `TC-UI16`/XSS scan, backup SHA-256 verification.
10. **Phase 8 — Independent Code & Security Audit:** Fresh read-only `research` subagent (`Model="pro"`). Remediate any Critical/High/Medium findings before publication.
11. **Phase 9–11 — Final Documentation, Conventional Commits & GitHub Verification:** Publish clean additive commits fast-forward to `origin/main` and verify remotely.

---

## 2. Exact File Inventory (Zero Protected Files)

### New Files (5)
- `frontend/src/observability/latencySchema.js`
- `frontend/src/observability/latencyTracker.js`
- `frontend/src/observability/latencyWaterfall.js`
- `frontend/src/components/LatencyWaterfallPanel.jsx`
- `frontend/src/observability/latencyWaterfall.test.js`

### Modified Non-Protected Files (5)
- `frontend/src/streaming/wsVoiceClient.js`
- `frontend/src/streaming/streamingSessionController.js`
- `frontend/src/hooks/useStreamingVoice.js`
- `frontend/src/components/StreamingApp.jsx`
- `frontend/src/App.css`

### Protected & Untouched Files (0 Edits)
- `backend/`
- `docs/STREAMING_PROTOCOL.md`
- `frontend/package.json` & `frontend/package-lock.json`
- `frontend/src/hooks/useVoiceRecorder.js`
- `frontend/src/styles/tokens.css`
- `frontend/src/App.jsx` (`LegacyApp`)
- `frontend/src/audio/pcmPlaybackProcessor.js` & `frontend/src/audio/pcmCaptureProcessor.js`
- `frontend/src/audio/streamingAudioPlayer.js`

### Deferred M26 Items (Explicitly Out of Scope)
`M26-PR-L1`, `M26-PR-L2`, and `M26-PR-L3` remain deferred to M31/M32 and untouched.

---

## 3. Functions & Contracts to Add / Modify

| File | Key Exports / Changes |
|---|---|
| `latencySchema.js` | `UINT32_MOD`, `UINT32_HALF`, `MAX_TURNS_RETAINED` (`20`), `MAX_NORMAL_EVENTS_PER_TURN` (`56`), `MAX_EVENTS_PER_TURN` (`64`), `MAX_SESSION_EVENTS` (`64`), `MAX_WARNINGS_PER_TURN` (`32`), `CLOCK_DOMAINS`, `MEASUREMENT_STATUS`, `LATENCY_EVENT_NAMES`, `TERMINAL_EVENT_NAMES`, `SINGLETON_EVENT_NAMES`, `BOTTLENECK_CANDIDATE_STAGE_IDS`, `signedMod32Delta`, `sanitizeLatencyMetadata`, `flattenServerWaterfallPayload`, `computeClockSafeDuration`, `estimateBackendToFrontendMs`, `createLatencyEvent` |
| `latencyTracker.js` | `LatencyTracker` (`recordSessionEvent`, `recordCaptureEvent`, `recordVadEvent`, `recordSttEvent`, `recordResponseEvent`, `recordFirstAudioChunk`, `recordPlaybackEvent`, `recordInterruptEvent`, `recordSupersededEvent`, `recordOtpEvent`, `recordServerWaterfall`, `recordHeartbeatPong`, `incrementCounter`, `onEpochChange`, `finalizeOpenTurns`, `resetForNewCall`, `resetForMount`, `dispose`, `getSnapshot`, `getReport`) |
| `latencyWaterfall.js` | `buildTurnWaterfall`, `buildSessionSummary`, `computeSameDomainOverlaps`, `selectBottleneck`, `formatWaterfallText` |
| `wsVoiceClient.js` | Optional callbacks `onHeartbeatPong`, `onSocketOpen`, `onSessionStartSent`, `onReconnectScheduled`, `onTransientClose`; `_clearHeartbeatCalibration()` called in `_openSocket`, `ws.onclose`, `detachForGoodbyeDrain`, `close`; `uint32` `rawRtt` unwrap, `<= 0xFFFFFFFF` validation, negative elapsed guard, outlier reset (`< 0 \|\| > 60000`), `anchorFeMs` / `anchorServerTsMs` emission |
| `streamingSessionController.js` | Forward `(epoch, meta)` on `onEpochChange` and `epoch` on `onSessionReady`/`onControlEvent`/`onBinaryFrame`; per-gen `_flushReasonByGen` (FIFO cap `32`, NOT pruned in `_evictPerGenMaps()`, checked before `if (!result?.accepted) return;` in `_handleBinaryFrame`, guarded `cancelledGen > 0`); pre-`cancelAndFlush` snapshots; OTP `inFlightOtpTurnKey` vs `playingOtpTurnKey`; `latencySnapshot` in state (coarse milestones only); `getLatencyReport()`; compact summary in `getDiagnostics()`; `lastLatency` unchanged |
| `useStreamingVoice.js` | Expose `getLatencyReport` callback (`latencySnapshot` auto-spread via `...state`) |
| `LatencyWaterfallPanel.jsx` | Collapsed-by-default collapsible region (`aria-expanded`, `aria-controls`, `role="region"`), turn selector, headline metrics, concurrent same-domain stage bars with status badges, warnings list, expandable plain-text waterfall |
| `StreamingApp.jsx` & `App.css` | Render `<LatencyWaterfallPanel snapshot={latencySnapshot} />` inside `.vc-main` with `grid-column: 1 / -1`, reusing `tokens.css` variables and `prefers-reduced-motion` safety |

---

## 4. Test Coverage Plan (`frontend/src/observability/latencyWaterfall.test.js`)

- **Schema & Privacy:** Closed enums, strict token regexes, `discarded_turn_id` 36-char UUID v4, nested `metrics.turn_waterfall` flattening + stale-gen fence, zero leakage of transcripts/audio/OTP/phone/secrets/free-text `err.message`/WS `event.reason`.
- **Clock Correctness:** Cross-domain subtraction rejected (`invalid_clock_domain`), cross-epoch backend subtraction rejected (`cross_epoch_backend_clock`), ±1 hour `Date.now()` jump immunity, `uint32` wraparound (`0xFFFFFF00 → 0x00000100`) & phase-skew `signedMod32Delta` (incl. odd RTT `0.5 ms`), `ws.onopen` `connectPerfMs` shift immunity, invalid pong clearing all 5 fields, outlier pong clearing WS calibration, reconnect clearing calibration.
- **Correlation & Lifecycle:** Realistic async `StreamingSessionController` + async `FakeMessagePort` / `FakeWs` harness: full streaming turn, overlapping VAD barge-in with pre-handoff `stt_gen = 1`, VAD-disabled push-to-talk manual stop (`pendingInputEndTurnKey` no split turn!), repeated turns, reconnect with `turn-001` reset, `turn.superseded(discarded_turn_id)`, idle `otp_submitted` `force_fence` preserving completed turn, Case B `completed_truncated` preserved across `playback.ended`, `fallback_text_only`, WS MP3 `!playbackNode` sync `playback.stopped`, back-to-back REST OTP (`start_failed` orphan closure, no-audio fallback `else` branch, WS preemption, `stopSpeaking()` before `_finishGoodbyeDrain()`), `implicit_advance` `_flushReasonByGen` retention across `_evictPerGenMaps()`, StrictMode remount re-arming, duplicate singleton preservation.
- **Waterfall & Bottleneck:** Sequential & same-domain concurrent overlaps (zero cross-domain numeric overlaps), `vad_onset_ms`/`vad_endpoint_ms` cumulative timestamps NOT rendered as durations or bottleneck, `vad_utterance_span` direct diff, `BOTTLENECK_CANDIDATE_STAGE_IDS` allowlist (excluding user/AI speech & composite `agent_processing` when split stages present), incomplete/failed turns, missing-event warnings, `formatWaterfallText`.
- **Bounded Memory & Cleanup:** `MAX_TURNS_RETAINED = 20` finalized-first eviction + all 7 pointer/index cleanup, `MAX_EVENTS_PER_TURN = 64` preserving reserved terminal events, `MAX_WARNINGS_PER_TURN = 32` dedup, cleanup on `startCall`/`endCall`/`onEpochChange`/`dispose()`.
- **Compatibility:** `VITE_STREAMING_VOICE_ENABLED=false` default preserved; `LegacyApp` untouched; `TC-UI16` zero matches (including comments).

---

## 5. Rollback Strategy & Commit Plan

- **Rollback:** Untracked new files can be removed and modified files restored cleanly from `m27_pre_impl_backup_20261228T053811Z.tar.gz` (or `git checkout -- <file>`) without touching M26 commit history (`b2177d1`).
- **Planned Conventional Commits (after Phase 8 `PASS`):**
  1. `docs(m27): approve latency waterfall instrumentation architecture`
  2. `feat(observability): add correlated voice latency event instrumentation`
  3. `feat(observability): add latency waterfall diagnostics`
  4. `test(observability): cover latency event lifecycle and waterfall correctness`
  5. `docs(m27): record implementation, test evidence, audit, and final status`
