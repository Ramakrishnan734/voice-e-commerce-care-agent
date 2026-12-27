# Milestone 26 — Implementation Report

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Pre-M26 Baseline:** `main` @ `8d6e7c9d2452405cddd2b772c6a22f604073ff57` (M25 published & remote-verified)
**M26 Initial Published Baseline:** `main` @ `d4adc135a43012ea75369b72fefe1311e323d71c` (5 commits, 28 files)
**Architecture Spec:** [26-audio-worklet-playback-architecture.md](26-audio-worklet-playback-architecture.md)
**Original Pre-Implementation Backup:** `m26_pre_impl_backup_20261226T134843Z.tar.gz` (`29,244` bytes, SHA-256 `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb`)
**Remediation Backup:** `m26_remediation_backup_20261227T141312Z.tar.gz` (`101,874` bytes, `28` files, SHA-256 `96dccea803c5b423047d78282d284c09abe928ec12619eefb9e6cbefdf82cc49`)
**Verdict:** Implemented, remediated across acceptance-audit findings (`M26-FA-H1`, `M1`–`M4`, `L1`–`L9`), and independently re-audited (**`PASS`**: `0 Critical / 0 High / 0 Medium / 3 Low`, `5eb9498c51fed67775c4eb4b8c9c387e`).

---

## 1. Approved Architecture Decisions (D1–D6) Mapping

| Decision | Approved Design | Actual Implementation |
|---|---|---|
| **D1** | `VITE_STREAMING_VOICE_ENABLED=false` default | [featureFlag.js](../../frontend/src/streaming/featureFlag.js) (`rawValue === true` or `rawValue.trim().toLowerCase() === "true"`, fail-closed for all other values); `frontend/.env.example` documents default `false`. |
| **D2** | Playback AudioWorklet + Capture AudioWorklet + WS v2.0 Client | `pcmPlaybackProcessor.js`, `pcmCaptureProcessor.js`, `playbackQueue.js`, `streamingAudioPlayer.js`, `protocol.js`, `wsVoiceClient.js`, `streamingSessionController.js`, `useStreamingVoice.js`, `StreamingApp.jsx`. |
| **D3** | Self-contained zero-import AudioWorklet ES modules | `pcmCaptureProcessor.js` and `pcmPlaybackProcessor.js` contain zero `import`/`require` statements (each retains one named ES class export for direct Node Vitest unit testing); built assets in `frontend/dist/assets/` are byte-identical to source and loaded via `new URL(..., import.meta.url)` with conditional `registerProcessor`. |
| **D4** | Capture 2-pole LPF (`7.2 kHz`) + linear downsample to `16 kHz`; playback stateful `LinearResampler` | Implemented in `pcmCaptureProcessor.js` (RBJ DF2T 2-pole Butterworth LPF with `[-1, 1]` clamp and non-finite state reset) and `pcmCodec.js` (`LinearResampler` with chunk-0 `prevSample = input[0]` and identity fast path). |
| **D5** | Bounded `2 MiB` MP3 (`0x03`) accumulator + post-`await` `decodeAudioData` epoch/gen fence + tracked `AudioBufferSourceNode` fallback | Implemented in `streamingAudioPlayer.js` with stop-on-truncation, cross-codec implicit forward advance, `mp3HandledGens`, explicit `activeBufferSourceIsRestOtp` coordination, pre-`atob()` base64 length cap, `source.start()`-before-ack error propagation, and silent `fenceOnly` flush updates. |
| **D6** | Zero new npm dependencies | `frontend/package.json` is untouched (`react`, `react-dom`, `@vitejs/plugin-react`, `vite`, `vitest`). |

---

## 2. File Inventory (Initial M26 + Additive Remediation)

### New M26 Runtime Files (11)
- `frontend/src/streaming/featureFlag.js` — Strict fail-safe feature flag parser.
- `frontend/src/streaming/protocol.js` — Hybrid Binary (`!BBBBIII` 16-byte BE header, `0x02`) + JSON v2.0 encoder/decoder, `SequenceTracker`, `resolveWebSocketUrl`.
- `frontend/src/streaming/wsVoiceClient.js` — Reconnect-aware WS v2.0 client with epoch fencing, `session.ready` size-cap clamping & backoff reset (`M26-FA-L6`), guarded constructor/URL init (`M26-FA-L6`), and separate `fatalProtocolErrorCode`/`Message` preservation across WHATWG `close(1000)` (`M26-FA-M3`).
- `frontend/src/streaming/streamingSessionController.js` — Full-duplex streaming session coordinator with `wsGenAtPost`/`interruptSeqAtPost` REST OTP snapshots (`M26-FA-H1`), `_cleanupOnFatalClose` (`M26-FA-M3`/`L1`), `clearError()` stale-session cleanup (`M26-FA-L1`), REST OTP `stopSpeaking()` support (`M26-FA-L2`), `uiState`-safe `_handlePlaybackFlushed` (`M26-FA-M4`), and serialized `toggleMic` + atomic `disableAfterFlush` (`M26-FA-L5`).
- `frontend/src/audio/pcmCodec.js` — PCM16 LE encode/decode helpers and stateful `LinearResampler`.
- `frontend/src/audio/pcmPlaybackProcessor.js` — Zero-import playback `AudioWorkletProcessor` / `PCMPlaybackEngine` (Cases A–D flush handling, silent `fenceOnly: true` mode `M26-FA-M4`, `IDLE` immediate-flush no-op guard `M26-FA-L4`).
- `frontend/src/audio/pcmCaptureProcessor.js` — Zero-import capture `AudioWorkletProcessor` / `PCMCaptureEngine` (`7.2 kHz` LPF, downsample to `16 kHz`, 512-sample frames, `NaN`/clamp guard, atomic `disableAfterFlush` + `flushSeq` echo in `flush_ack` `M26-FA-L5`).
- `frontend/src/audio/playbackQueue.js` — Bounded main-thread staging queue (`2048` chunks / `4 MiB`), strict FIFO-tail `FLAG_EOS`, race-free `pushSeq` credit ledger, M25 double fencing, and `clearGeneration` pruning.
- `frontend/src/audio/streamingAudioPlayer.js` — Web Audio orchestration, user-gesture unlock, `window.isSecureContext === false` check, `AudioWorklet` loading, `activeBufferSourceIsRestOtp` + `nonOtpInterruptSeq` coordination (`M26-FA-H1`/`M1`/`M2`), `stopActiveBufferSource()` (`M26-FA-L2`), `source.start()` error propagation (`M26-FA-L3`), `Map`-based correlated `flushAckWaiters` with injected timers and timeout cleanup (`M26-FA-L5`), pre-`atob()` MP3 cap + stale MP3 drop counter (`M26-FA-L7`), and safe `dispose()`.
- `frontend/src/hooks/useStreamingVoice.js` — React hook wrapping `StreamingSessionController` (StrictMode-safe cleanup).
- `frontend/src/components/StreamingApp.jsx` — Feature-flagged VoiceCare v2 UI shell reusing existing components plus suspended-audio resume and warning banners.

### Modified Tracked Files (5; untouched during remediation)
- `frontend/.env.example`, `frontend/src/App.jsx`, `frontend/src/App.css`, `frontend/src/components/CallControls.jsx`, `frontend/src/components/ConversationTranscript.jsx`.

### New M26 Test Files (6; `81` total Vitest assertions with v1)
- `frontend/src/streaming/protocol.test.js` (`9` tests)
- `frontend/src/audio/pcmCodec.test.js` (`8` tests)
- `frontend/src/audio/pcmPlaybackProcessor.test.js` (`11` tests, incl. `fenceOnly` and `M26-FA-L4`)
- `frontend/src/audio/pcmCaptureProcessor.test.js` (`6` tests, incl. `M26-FA-L5`)
- `frontend/src/audio/playbackQueue.test.js` (`4` tests)
- `frontend/src/streaming/streamingIntegration.test.js` (`19` tests, incl. `asyncPorts: true` FIFO queues and `M26-FA-H1`, `M1`–`M4`, `L1`–`L7` coverage)

---

## 3. Protected Boundaries Verified
- `backend/`: **0** files modified.
- `frontend/package.json` & `frontend/package-lock.json`: **0** files modified (zero new npm dependencies).
- `frontend/src/hooks/useVoiceRecorder.js`: **0** lines modified.
- `frontend/src/styles/tokens.css`: **0** lines modified.
- `docs/STREAMING_PROTOCOL.md`: **0** lines modified.
- `ENABLE_LIVE_PROVIDER_TESTS=false`: preserved; **0** live provider calls executed.

---

## 4. Production Build Output (Post-Remediation)
Executed `cd frontend && npm run build` (`vite v5.4.21`, built in `1.26s`, `51` modules transformed):
- `dist/index.html` — `0.69 kB` (`gzip: 0.39 kB`)
- `dist/assets/pcmCaptureProcessor-BUuFkMvv.js` — `10.60 kB` (`10,602` bytes; byte-identical to source, zero `import`/`require`)
- `dist/assets/pcmPlaybackProcessor-BRkD7iUx.js` — `23.27 kB` (`23,273` bytes; byte-identical to source, zero `import`/`require`)
- `dist/assets/index-BVtKLUg3.css` — `16.92 kB` (`gzip: 4.09 kB`)
- `dist/assets/index-BuvnLdZ2.js` — `248.65 kB` (`gzip: 73.24 kB`)
