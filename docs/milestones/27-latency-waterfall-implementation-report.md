# Milestone 27 — Live Latency Waterfall Implementation Report

**Milestone:** `27 — Live Latency Waterfall Instrumentation`
**Date:** `2026-12-30`
**Pre-M27 Baseline:** `main` @ `b2177d1bf2255685aefac5e122e74ca02283ace5` (M26 published & acceptance-audit remediated)
**Architecture Spec:** [27-latency-waterfall-architecture.md](27-latency-waterfall-architecture.md) (Rev 4, Round 4 **`PASS`** `0C/0H/0M/0L`, `7ee14bb590843c8e0c082c381735182e`)
**Implementation Plan:** [27-latency-waterfall-implementation-plan.md](27-latency-waterfall-implementation-plan.md)
**Pre-M27 Backup:** `m27_pre_impl_backup_20261228T053811Z.tar.gz` (`28` files, `121,011` bytes, SHA-256 `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357`)
**Verdict:** Implemented, remediated across Round 1 and Round 2 code & security audits, and independently re-audited (**`PASS`**: `0 Critical / 0 High / 0 Medium / 3 Low`, `c5c13e715760d6aaa6c1527e3df3868b`).

---

## 1. File Inventory (Zero Protected Files Modified)

### New Runtime & UI Files (4)
- `frontend/src/observability/latencySchema.js` — Closed event/domain/status enums, `uint32` modular wraparound (`signedMod32Delta`), `UINT32_MOD` bounds checks, strict privacy metadata allowlist (`sanitizeLatencyMetadata`), explicit `metrics.turn_waterfall` flattening (`flattenServerWaterfallPayload`), clock-safe duration helper (`computeClockSafeDuration`), epoch-scoped backend-to-frontend calibration mapping (`estimateBackendToFrontendMs`), and `createLatencyEvent`.
- `frontend/src/observability/latencyTracker.js` — Bounded correlated event store (`LatencyTracker`) managing `MAX_TURNS_RETAINED = 20` (finalized-first eviction clearing all 7 index/scalar pointers), `MAX_EVENTS_PER_TURN = 64` (`56` normal + `8` reserved terminal slots), `MAX_SESSION_EVENTS = 64`, `MAX_WARNINGS_PER_TURN = 32`, strict `env.turn_id` routing for `session.error`, epoch-fenced `vad_barge_in` attribution with symmetric `±10000 ms` proximity guard and fail-closed missing-`ts_ms` handling, `completed_truncated` outcome preservation (with mid-playback `bargeInStopMs` attribution), REST OTP tracking, and StrictMode-safe `dispose()` / `resetForMount()`.
- `frontend/src/observability/latencyWaterfall.js` — Pure waterfall builder and formatter (`buildTurnWaterfall`, `buildSessionSummary`, `computeSameDomainOverlaps`, `selectBottleneck`, `formatWaterfallText`), keeping `vad_onset_ms` / `vad_endpoint_ms` cumulative timestamps out of duration/bottleneck calculations, deriving `vad_utterance_span` directly, enforcing `BOTTLENECK_CANDIDATE_STAGE_IDS` allowlist, filtering `FRONTEND_MONOTONIC` events in `getFeAnchor()`, `totalMeasurableTurnMs`, and `buildRestOtpWaterfall()`, preserving `MEASUREMENT_STATUS.INVALID` in `makeScalarStage()`, rejecting negative scalars with `negative_duration` warnings (`sanitizeNonNegativeMs`), and gating `buildSessionSummary()` calibration fields to `activeEpoch` (including `activeEpoch === 0`) with finite non-negative `rttMs` checks.
- `frontend/src/components/LatencyWaterfallPanel.jsx` — Collapsed-by-default collapsible diagnostics panel (`aria-expanded`, `aria-controls`, `role="region"`), turn selector, headline metric cards (rendering `invalid` / `reason` before `±uncertaintyMs`), same-domain concurrent stage bars with status badges, warnings list, and expandable plain-text waterfall report; renders exclusively through auto-escaped React JSX text nodes.

### New Test File (1; `31` M27 Tests)
- `frontend/src/observability/latencyWaterfall.test.js` — Deterministic unit and simulated async `StreamingSessionController` + `FakeMessagePort` / `FakeWs` integration suite covering schema/privacy, clock-domain and `uint32` wraparound safety, correlation/reconnect/barge-in/OTP lifecycle, waterfall/bottleneck computation, bounded eviction, feature-flag isolation, and Round 1 + Round 2 audit regressions (`31` tests).

### Modified Non-Protected Files (5)
- `frontend/src/streaming/wsVoiceClient.js` — Optional lifecycle callbacks (`onHeartbeatPong`, `onSocketOpen`, `onSessionStartSent`, `onReconnectScheduled`, `onTransientClose`), `_clearHeartbeatCalibration()` invoked on open/close/drain/reconnect, `uint32` modular RTT/offset unwrap, `<= 0xFFFFFFFF` bounds validation, and `MAX_HEARTBEAT_RTT_MS = 60000` outlier reset.
- `frontend/src/streaming/streamingSessionController.js` — Epoch/metadata forwarding into `LatencyTracker`, FIFO-capped `_flushReasonByGen` (`MAX_FLUSH_REASONS = 32`, retained across `_evictPerGenMaps()`, checked before `!result?.accepted`), pre-`cancelAndFlush` snapshots, `capture.cancelled(start_failed)` orphan closure, WS MP3 failure reason propagation (`empty`, `decode_unavailable`, `decode_error`, `start_failed`), OTP `preempted_by_ws` closure, `getLatencyReport()`, compact `getDiagnostics().latency` summary, and coarse-milestone-only `latencySnapshot` state patches (zero per-frame/per-token React renders).
- `frontend/src/hooks/useStreamingVoice.js` — Exposes `getLatencyReport` callback (`latencySnapshot` propagated via `...state`) with StrictMode `resetForMount()` / `dispose()` pairing.
- `frontend/src/components/StreamingApp.jsx` — Mounts `<LatencyWaterfallPanel snapshot={latencySnapshot} />` inside `.vc-main` (strictly behind `VITE_STREAMING_VOICE_ENABLED`).
- `frontend/src/App.css` — Adds `.vc-waterfall-*` / `.vc-wf-*` styles spanning `grid-column: 1 / -1` using existing `tokens.css` variables, with mobile `@media (max-width: 639px)` overrides ordered after base and `@media (max-width: 1023px)` rules.

---

## 2. Protected Boundaries & Compatibility Verified
- `backend/`: **0** files modified (zero protocol v2.0 or API changes).
- `docs/STREAMING_PROTOCOL.md`: **0** lines modified.
- `frontend/package.json` & `frontend/package-lock.json`: **0** lines modified (zero new npm dependencies).
- `frontend/src/hooks/useVoiceRecorder.js`: **0** lines modified.
- `frontend/src/styles/tokens.css`: **0** lines modified.
- `frontend/src/App.jsx` (`LegacyApp`): **0** lines modified.
- `frontend/src/audio/pcmPlaybackProcessor.js`, `pcmCaptureProcessor.js`, `streamingAudioPlayer.js`: **0** lines modified.
- `VITE_STREAMING_VOICE_ENABLED=false` default preserved; `LatencyWaterfallPanel` and `observability/` are imported solely inside the feature-flagged `StreamingApp.jsx` subtree.
- Deferred M26 items `M26-PR-L1`, `M26-PR-L2`, and `M26-PR-L3` remain untouched and deferred to M31/M32.
- `ENABLE_LIVE_PROVIDER_TESTS=false` preserved; **0** live provider calls executed.

---

## 3. Production Build Output
Executed `cd frontend && npm run build` (`vite v5.4.21`, built in `1.47s`, `55` modules transformed):
- `dist/index.html` — `0.69 kB` (`gzip: 0.39 kB`)
- `dist/assets/pcmCaptureProcessor-BUuFkMvv.js` — `10.60 kB` (`10,602` bytes; byte-identical to source, `0` imports)
- `dist/assets/pcmPlaybackProcessor-BRkD7iUx.js` — `23.27 kB` (`23,273` bytes; byte-identical to source, `0` imports)
- `dist/assets/index-BLU5yBif.css` — `21.41 kB` (`gzip: 4.75 kB`; `21,406` bytes)
- `dist/assets/index-C9p_-lGh.js` — `334.60 kB` (`gzip: 92.17 kB`; `334,610` bytes)

---

## 4. Rollback Instructions
- Revert the 5 additive M27 Conventional Commits cleanly on top of `b2177d1bf2255685aefac5e122e74ca02283ace5` (without rewriting history) or restore pre-M27 files from `m27_pre_impl_backup_20261228T053811Z.tar.gz` (SHA-256 `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357`).
