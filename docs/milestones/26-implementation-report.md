# Milestone 26 — Implementation Report

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Baseline:** `main` @ `8d6e7c9d2452405cddd2b772c6a22f604073ff57` (M25 published & remote-verified)
**Architecture Spec:** [26-audio-worklet-playback-architecture.md](26-audio-worklet-playback-architecture.md)
**Pre-Implementation Backup:** `m26_pre_impl_backup_20261226T134843Z.tar.gz` (`29,244` bytes, SHA-256 `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb`)
**Verdict:** Implemented, remediated, and independently re-audited (`PASS`: `0 Critical / 0 High / 0 Medium / 3 Low`).

---

## 1. Approved Architecture Decisions (D1–D6) Mapping

| Decision | Approved Design | Actual Implementation |
|---|---|---|
| **D1** | `VITE_STREAMING_VOICE_ENABLED=false` default | [featureFlag.js](../../frontend/src/streaming/featureFlag.js) (`rawValue === true` or `rawValue.trim().toLowerCase() === "true"`, fail-closed for all other values); `frontend/.env.example` documents default `false`. |
| **D2** | Playback AudioWorklet + Capture AudioWorklet + WS v2.0 Client | `pcmPlaybackProcessor.js`, `pcmCaptureProcessor.js`, `playbackQueue.js`, `streamingAudioPlayer.js`, `protocol.js`, `wsVoiceClient.js`, `streamingSessionController.js`, `useStreamingVoice.js`, `StreamingApp.jsx`. |
| **D3** | Self-contained zero-import AudioWorklet ES modules | `pcmCaptureProcessor.js` and `pcmPlaybackProcessor.js` contain zero `import`/`require` statements; built assets in `frontend/dist/assets/` are byte-identical to source and loaded via `new URL(..., import.meta.url)` with conditional `registerProcessor`. |
| **D4** | Capture 2-pole LPF (`7.2 kHz`) + linear downsample to `16 kHz`; playback stateful `LinearResampler` | Implemented in `pcmCaptureProcessor.js` (with `[-1, 1]` clamp and non-finite state reset) and `pcmCodec.js` (`LinearResampler` with chunk-0 `prevSample = input[0]` and identity fast path). |
| **D5** | Bounded `2 MiB` MP3 (`0x03`) accumulator + post-`await` `decodeAudioData` epoch/gen fence + tracked `AudioBufferSourceNode` fallback | Implemented in `streamingAudioPlayer.js` with stop-on-truncation (no non-contiguous MP3 byte splicing), cross-codec implicit forward advance, `mp3HandledGens`, and `isRestOtp` playback handling. |
| **D6** | Zero new npm dependencies | `frontend/package.json` is untouched (`react`, `react-dom`, `@vitejs/plugin-react`, `vite`, `vitest`). |

---

## 2. File Inventory

### New M26 Runtime Files (11)
- `frontend/src/streaming/featureFlag.js` — Strict fail-safe feature flag parser.
- `frontend/src/streaming/protocol.js` — Hybrid Binary (`!BBBBIII` 16-byte BE header, `0x02`) + JSON v2.0 encoder/decoder, `SequenceTracker`, `resolveWebSocketUrl` (rejects empty/whitespace/`.`/`..` `sessionId`).
- `frontend/src/streaming/wsVoiceClient.js` — Reconnect-aware WebSocket v2.0 client with epoch fencing, `session.ready` size-cap clamping, and WHATWG-compliant fatal protocol close (`1000` + reason code).
- `frontend/src/streaming/streamingSessionController.js` — Full-duplex streaming session coordinator (REST session + OTP coexistence, `response.interrupted` fence with `noop` UI guard, `turn.superseded` match on `discarded_turn_id`, `goodbye` drain, rAF token batching, `cancelMicInput`, `stopSpeaking`).
- `frontend/src/audio/pcmCodec.js` — PCM16 LE encode/decode helpers and stateful `LinearResampler`.
- `frontend/src/audio/pcmPlaybackProcessor.js` — Zero-import playback `AudioWorkletProcessor` / `PCMPlaybackEngine` (ring buffer, prebuffer, 5 ms fade-out ramp, `RAMPING_DOWN`, `eos_noop`, idempotent Cases A–D flush handling).
- `frontend/src/audio/pcmCaptureProcessor.js` — Zero-import capture `AudioWorkletProcessor` / `PCMCaptureEngine` (2-pole Butterworth LPF `7.2 kHz`, linear downsample to `16 kHz`, 512-sample frames, `flush_ack`, `level`, `NaN`/clamp guard).
- `frontend/src/audio/playbackQueue.js` — Bounded main-thread staging queue (`2048` chunks / `4 MiB`), strict FIFO-tail `FLAG_EOS`, race-free `pushSeq` credit ledger, M25 double fencing, and `clearGeneration` pruning.
- `frontend/src/audio/streamingAudioPlayer.js` — Web Audio orchestration, user-gesture unlock, `window.isSecureContext === false` check, `AudioWorklet` loading with `try/catch`, `onstatechange` mid-ramp `immediate: true` flush using `pendingRampCancelledGenId`, MP3 fallback with `decodeAudioData` epoch/gen fence, bounded `flushCaptureAndWait(150ms)`, `captureStartEpoch`, and safe `dispose()` ordering before epoch bump.
- `frontend/src/hooks/useStreamingVoice.js` — React hook wrapping `StreamingSessionController` (StrictMode-safe cleanup).
- `frontend/src/components/StreamingApp.jsx` — Feature-flagged VoiceCare v2 UI shell reusing existing `Header`, `VoiceOrb`, `CallControls`, `SupportContextStrip`, `OtpVerificationCard`, and `ConversationTranscript` plus suspended-audio resume banner and warning banner.

### Modified Tracked Files (5; `110 insertions(+), 29 deletions(-)`)
- `frontend/.env.example` — Added `VITE_STREAMING_VOICE_ENABLED=false`.
- `frontend/src/App.jsx` — Preserved v1 implementation verbatim as `LegacyApp` and exported `App` branching on `isStreamingVoiceEnabled()`.
- `frontend/src/App.css` — Added streaming status/warning banner and resume-audio button styles.
- `frontend/src/components/CallControls.jsx` — Added optional `showStopButton`, `onStopSpeaking`, and `micLabel` props with backward-compatible defaults.
- `frontend/src/components/ConversationTranscript.jsx` — Added optional `interimTranscript` live preview prop with backward-compatible default.

### New M26 Test Files (6)
- `frontend/src/streaming/protocol.test.js` (`9` tests)
- `frontend/src/audio/pcmCodec.test.js` (`8` tests)
- `frontend/src/audio/pcmPlaybackProcessor.test.js` (`9` tests)
- `frontend/src/audio/pcmCaptureProcessor.test.js` (`5` tests)
- `frontend/src/audio/playbackQueue.test.js` (`4` tests)
- `frontend/src/streaming/streamingIntegration.test.js` (`13` tests)

---

## 3. Protected Boundaries Verified
- `backend/`: **0** files modified.
- `frontend/package.json`: **0** files modified (zero new npm dependencies).
- `frontend/src/hooks/useVoiceRecorder.js`: **0** lines modified.
- `frontend/src/styles/tokens.css`: **0** lines modified.
- `docs/STREAMING_PROTOCOL.md`: **0** lines modified.
- `ENABLE_LIVE_PROVIDER_TESTS=false`: preserved; **0** live provider calls executed.

---

## 4. Production Build Output
Executed `cd frontend && npm run build` (`vite v5.4.21`, built in `1.36s`):
- `dist/index.html` — `0.69 kB` (`gzip: 0.39 kB`)
- `dist/assets/pcmCaptureProcessor-Q7rjSXRt.js` — `10.28 kB` (`10,281` bytes; byte-identical to source, zero `import`/`require`)
- `dist/assets/pcmPlaybackProcessor-B76WiABY.js` — `22.59 kB` (`22,586` bytes; byte-identical to source, zero `import`/`require`)
- `dist/assets/index-BVtKLUg3.css` — `16.92 kB` (`gzip: 4.09 kB`)
- `dist/assets/index-BZ4BMAld.js` — `244.07 kB` (`gzip: 72.40 kB`)
