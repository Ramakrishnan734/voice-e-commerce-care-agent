# Milestone 26 — Browser AudioWorklet & Streaming Playback Queue Architecture

**Status:** Implemented, Remediated & Independently Re-Audited — **PASS (`0 Critical / 0 High / 0 Medium / 3 Low`)** | Gate 1 Round 3 Review PASS (`0C/0H/0M/0L`) | Post-Publication Acceptance Audit (`d1a82d80`) remediated and re-audited PASS (`5eb9498c`) — *See [26-implementation-report.md](26-implementation-report.md), [26-test-report.md](26-test-report.md), [26-independent-audit-report.md](26-independent-audit-report.md), and [26-remediation-ledger.md](26-remediation-ledger.md)*
**Date:** `2026-12-27` *(Gate 1 approved `2026-12-26`; initial publish `d4adc13` + remediation cycle `2026-12-27`)*
**Published M25 Baseline:** `main` @ `8d6e7c9d2452405cddd2b772c6a22f604073ff57` | **M26 Initial Publish:** `d4adc135a43012ea75369b72fefe1311e323d71c`
**VoiceCare v2 Progress:** `9 / 18` completed (`50.00%`; M18–M26 published and remote-verified)
**Backups:** Original `m26_pre_impl_backup_20261226T134843Z.tar.gz` (`10` files, `29,244` bytes, SHA-256 `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb`); Remediation `m26_remediation_backup_20261227T141312Z.tar.gz` (`28` files, `101,874` bytes, SHA-256 `96dccea803c5b423047d78282d284c09abe928ec12619eefb9e6cbefdf82cc49`)
**Protocol Version:** `v2.0` (Binary `0x02` / JSON `"v": 2` — **zero backend runtime or protocol version changes required**)

---

## 1. Current Architecture & Observed Limitations

### 1.1 Verified M25 Baseline
- **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` (branch `main`, clean working tree at `8d6e7c9d2452405cddd2b772c6a22f604073ff57`).
- **M25 Regression Baseline:** Backend `443 passed, 6 skipped` (`ENABLE_LIVE_PROVIDER_TESTS=false`, `6` opt-in live smoke tests skipped); Frontend `24 passed (24)` in Vitest.
- **Backend Streaming Stack (Ready & Published):** Full-duplex WebSocket endpoint `WS /api/v1/sessions/{session_id}/stream` ([ws_voice.py](../../backend/app/api/routes/ws_voice.py#L38-L109)), binary `v2.0` framing ([protocol.py](../../backend/app/services/streaming/protocol.py#L13-L242)), Silero VAD v6.3 ONNX & `BargeInGate` (M22/M25), dual-mode grounded LLM streaming (M23), `PCM16AudioFramer` + streaming TTS (M24), and synchronous zero-await server-side barge-in cancellation + `response.interrupted` fencing (M25).

### 1.2 Existing Frontend Architecture (Pure v1 REST)
- **Transport ([voiceApi.js](../../frontend/src/api/voiceApi.js#L1-L122)):** Pure REST (`checkHealth`, `startSession`, `sendVoiceTurn`, `verifyOtp`, `resendOtp`, `fetchDevMockOtp`, `endSession`, `base64ToAudioUrl`). Zero WebSocket code exists in `frontend/src/`.
- **Capture ([useVoiceRecorder.js](../../frontend/src/hooks/useVoiceRecorder.js#L1-L120)):** Push-to-talk `MediaRecorder` buffering WebM/MP4/Ogg chunks into a single `Blob` uploaded after clicking Stop.
- **Playback ([App.jsx](../../frontend/src/App.jsx#L175-L253)):** Decodes full `audio_base64` via `base64ToAudioUrl()`, plays through `new Audio(url)` (`HTMLAudioElement`), and attaches a lazy `AudioContext.createMediaElementSource(audio)` + `AnalyserNode` (`fftSize = 64`) for `VoiceOrb` animation.
- **React Entrypoint ([main.jsx](../../frontend/src/main.jsx)):** Uses `<React.StrictMode>`, so effects mount, clean up, and remount in development.
- **UI Components:** `CallControls.jsx`, `VoiceOrb.jsx` (`idle`, `listening`, `processing`, `speaking`, `error`, `ended`), `ConversationTranscript.jsx`, `SupportContextStrip.jsx`, `OtpVerificationCard.jsx`, `Header.jsx`.
- **State Helpers:** `extractSupportContext()` and `classifyMessageCategory()` ([sessionContext.js](../../frontend/src/utils/sessionContext.js#L17-L64)) and `deriveOtpUiState()` ([otpHelpers.js](../../frontend/src/utils/otpHelpers.js#L99-L207)) consume structured turn fields (`intent`, `agent`, `status`, `structured_data`, `error`, `session_ended`, `response_text`).

### 1.3 Verified Repository Constraints & Observed Gaps
- **Zero Extra Frontend Dependencies ([package.json](../../frontend/package.json#L1-L22)):** Runtime deps are strictly `react@^18.3.1` and `react-dom@^18.3.1`; dev deps are `@vitejs/plugin-react@^4.3.4`, `vite@^5.4.11`, and `vitest@^2.1.8`.
- **Node Vitest Test Environment ([vite.config.js](../../frontend/vite.config.js#L1-L9)):** Configured with `test: { environment: "node" }` (no `jsdom`, no `happy-dom`, no Playwright). Pure DSP/engine/queue/protocol modules and fake-port/fake-socket simulations run deterministically without adding packages.
- **Static QA Audit Invariants ([qaAudit.test.js](../../frontend/src/api/qaAudit.test.js#L87-L188)):**
  - `TC-UI16`: Scans **all text including comments** across every non-test file matching `frontend/src/**/*.{js,jsx}` and forbids literal `dangerouslySetInnerHTML` and `\beval\s*\(`. No new M26 source file or comment may contain those substrings.
  - `TC-A11`: `useVoiceRecorder.js` must retain `navigator.mediaDevices?.getUserMedia`, `isStartingRef`, `cancelledDuringStartRef`.
  - `TC-A16`: `App.jsx` must retain `callTokenRef`, `abortControllerRef`, `AbortError`.
  - `TC-A10`/`TC-A15`/`TC-UI15`: `useVoiceRecorder.js` must retain `NotAllowedError`, `NotFoundError`, `track.stop()`; `App.jsx` must retain `URL.revokeObjectURL`, `cancelAnimationFrame`, `audioCtxRef.current.close()`, `audio.onerror = () => finish(false)`, and `audio.play().catch(() => finish(false))`.
  - *Design Impact:* Keep the entire v1 REST path intact behind `VITE_STREAMING_VOICE_ENABLED=false` (default), rendering `<StreamingApp />` vs `<LegacyApp />` (never calling hooks conditionally).
- **Nginx Reverse Proxy Limitation ([nginx.conf](../../frontend/nginx.conf#L19-L29)):** `location /api/` proxies HTTP/1.1 without `Upgrade` / `Connection "upgrade"` WebSocket headers and enforces `proxy_read_timeout 30s`. Local dev connects directly to `ws://127.0.0.1:8000/api/v1/sessions/{encodedId}/stream` (`CORS_ORIGINS` already allows `http://localhost:5173,http://127.0.0.1:5173`); production Docker/Nginx/Caddy WSS upgrade is deferred to **M34**.
- **Observed Streaming Limitations Today:**
  1. No browser WebSocket client for `/api/v1/sessions/{session_id}/stream`.
  2. No continuous 16 kHz mono Int16 LE uplink capture (512-sample / 32 ms frames).
  3. No real-time PCM16 downlink `AudioWorklet` playback queue (M25 cancels the server, but cannot silence audio already buffered in an `HTMLAudioElement`).
  4. No client-side `generation_id` fencing or click-free queue flush on `response.interrupted`.
  5. No client-side `metrics.playback_ack` (`first_audio_played`, `playback_stopped`, `playback_ended`) anchors feeding M27 TTFA / effective barge-in stop telemetry.

---

## 2. Exact Existing Event & Binary Contracts (Protocol v2.0)

M26 consumes the published normative [STREAMING_PROTOCOL.md](../STREAMING_PROTOCOL.md) verbatim. **Zero backend runtime edits and zero protocol version changes are required.**

### 2.1 Binary Audio Framing (`!BBBBIII`, 16-byte Big-Endian Header)
Verified directly in [protocol.py](../../backend/app/services/streaming/protocol.py#L13-L242):

| Offset | Size | Type | Field | Verified Constraint |
|---|---|---|---|---|
| `0` | `1 B` | `uint8` | `version` | Must equal `0x02` (`unsupported_version` closes WS `1008`) |
| `1` | `1 B` | `uint8` | `frame_type` | `0x01` = `FRAME_UPLINK` (C→S), `0x02` = `FRAME_DOWNLINK` (S→C) |
| `2` | `1 B` | `uint8` | `codec` | `0x01`=`PCM_S16LE_16K`, `0x02`=`PCM_S16LE_24K`, `0x03`=`MP3` (downlink only), `0x04`=`PCM_S16LE_8K` |
| `3` | `1 B` | `uint8` | `flags` | `FLAG_EOS=0x01`, `FLAG_CLIENT_VAD_SPEECH=0x02`, `FLAG_FIRST_AUDIO_CHUNK=0x04`, `FLAG_EXT_HEADER=0x08` (rejected in v2.0), `0xF0` reserved (`0`) |
| `4` | `4 B` | `uint32 BE` | `generation_id` | Must be `0` on uplink; must be `>= 1` on downlink |
| `8` | `4 B` | `uint32 BE` | `seq` | Per-direction monotonic starting at `1` (`0` invalid) |
| `12` | `4 B` | `uint32 BE` | `ts_ms` | Relative monotonic ms since WS connect (`uint32` wrap) |
| `16+` | `var` | `bytes` | `payload` | `<= 65,536` bytes (`MAX_BINARY_PAYLOAD_BYTES`); `0` bytes allowed **only** with `FLAG_EOS`; even byte length required for PCM16 codecs |

- **Backend Downlink Sizing ([audio_framer.py](../../backend/app/services/streaming/tts/audio_framer.py#L37-L148)):** `first_chunk_ms=20` (`960 B` @ 24 kHz, `640 B` @ 16 kHz, `320 B` @ 8 kHz) flagged with `FLAG_FIRST_AUDIO_CHUNK`; steady `chunk_ms=40` (`tts_downlink_chunk_ms`, `1,920 B` @ 24 kHz); 1-byte odd carry buffer guarantees even-byte PCM16 payloads. MP3 (`0x03`) is passthrough-sliced strictly `<= max_payload_bytes` (**not** on MPEG frame boundaries, `audio_framer.py:94-102`).
- **Downlink EOS Frame ([coordinator.py](../../backend/app/services/streaming/llm/coordinator.py#L588-L595)):** Server emits a 0-byte `0x02` frame with `flags=FLAG_EOS` (`0x01`) after `flush_final()` when `chunks_sent > 0` and the turn was not cancelled.
- **Downlink Sequence Allocation ([session_manager.py](../../backend/app/services/streaming/session_manager.py#L1268-L1363)):** `send_audio_chunk_paced()` allocates `_downlink_audio_seq` strictly *after* queue space is confirmed, so cancelled chunks do not create phantom sequence gaps. If a packet is lost or dropped, `SequenceTracker` advances on `seq > expected_seq` and drops `seq < expected_seq` without stalling live audio.

### 2.2 JSON Control Envelopes (`"v": 2`, UTF-8, `<= 32,768` Bytes)
Verified in [protocol.py](../../backend/app/services/streaming/protocol.py#L289-L366), [session_manager.py](../../backend/app/services/streaming/session_manager.py), and [coordinator.py](../../backend/app/services/streaming/llm/coordinator.py):

Required fields: `v` (`2`), `type`, `session_id`, `turn_id` (`string | null`), `response_id` (`string | null`), `generation_id` (`uint32`), `seq` (`uint32 >= 1`), `ts_ms` (`int >= 0`), `payload` (`object`).

**Client → Server Events:**

| Event `type` | Verified Backend Handler | Key Payload Fields & M26 Rules |
|---|---|---|
| `session.start` | `session_manager.py:1852-1992` | `client_version`, `response_mode`, `audio: {sample_rate: 16000, channels: 1, encoding: "pcm_s16le", frame_ms: 32}`. **Omit** `stt_provider`, `tts_provider`, `tts_voice_id`, `tts_codec` unless explicitly user-configured so keyless/disabled dev backends degrade cleanly instead of emitting `tts_disabled` (`session_manager.py:1724, 1835, 1886-1891`). |
| `session.config` | `session_manager.py:1504` | Optional live provider/mode/`vad.barge_in_enabled` updates between turns |
| `audio.input.end` | `session_manager.py:1506-1535` | `{reason: "manual_stop" \| "mute" \| "eos"}` (enqueues internal `FLAG_EOS` uplink marker) |
| `response.cancel` | `session_manager.py:1536-1597` | `{target_generation_id, reason: "user_stop" \| "barge_in" \| "otp_submit" \| "new_turn"}` (rate-limited; returns recoverable `cancel_rate_limited` on spam, `session_manager.py:1563-1574`). Skip sending when `target_generation_id === 0`. |
| `metrics.playback_ack` | `session_manager.py:1598-1619` | `{event: "first_audio_played" \| "playback_stopped" \| "playback_ended", generation_id, client_ts_ms, played_ms?}` *(skip emitting if WS is already closed during goodbye drain)* |
| `ping` / `pong` | `session_manager.py:1620-1633`, `lifecycle.py:546-550` | Client-initiated `ping: {client_ts_ms}` uses `Math.floor(performance.now() - connectPerfMs)`; server replies `pong: {client_ts_ms, server_ts_ms}`. For **server-initiated** `ping: {server_ts_ms}` (every `15.0 s`, `config.py:112`), client echoes `pong: {client_ts_ms: serverTsMs}` (if strict non-negative integer) so `HeartbeatTracker.record_pong()` compares matching clock origins and avoids negative RTT; fallback uses `Math.floor(performance.now() - connectPerfMs)`. |
| `session.end` | `session_manager.py:1634-1662` | `{reason: "user_hangup" \| "navigate_away"}` → server emits `session.ended` and closes `1000` |

**Server → Client Events:**

| Event `type` | Verified Emission Site | Client Handling in M26 *(All response events fenced on `generation_id >= minAcceptedGenerationId`!)* |
|---|---|---|
| `session.ready` | `session_manager.py:1965-1991` | Store negotiated capabilities (`active_generation_id`, `tts_streaming`, `tts_codec`, `tts_sample_rate`, `vad_enabled`, `barge_in_enabled`, `max_binary_bytes`, `max_json_bytes`); reset epoch state & seed `minAcceptedGenerationId`. |
| `vad.speech_start` / `vad.speech_end` | `session_manager.py:2447, 2500` | Update orb/listening diagnostics |
| `transcript.partial` / `transcript.final` | `session_manager.py:2616, 2650` | Show live interim user bubble; replace/commit sanitized final transcript |
| `turn.agent_result` | `coordinator.py:749-765` (`unclear_audio`), `951-959` | **Fenced (`fenced=False` on backend!)**: feed `extractSupportContext` & `classifyMessageCategory`; store pending turn result for OTP derivation (do **not** invoke `deriveOtpUiState()` here — `turn.agent_result.payload` omits `response_text`, and calling it twice double-increments `challengeNonce` and `resetDigitsSignal`, `otpHelpers.js:193-205`); arm `drainingForClose = true` if `payload.session_ended === true`. |
| `llm.response_start` / `llm.token` / `llm.response_end` | `coordinator.py:767-777, 963-989, 1040, 1153, 1196, 1367` | **All fenced (`response_start`/`response_end` are `fenced=False` on backend!)**: batch `llm.token` updates via `requestAnimationFrame`; on `llm.response_end`, finalize bubble, invoke `deriveOtpUiState({ ...pendingAgentResult, response_text: payload.full_text })` **once per turn**, clear `devMockOtp` on `session_ended`/`auth_locked`/expiry, and transition `processing -> idle` if `!tts_streaming`. |
| `tts.audio_start` | `coordinator.py:409-426` | **Fenced (`fenced=False` on backend!)**: record `{provider, model, codec, sample_rate, channels, voice_id, alignment_enabled, source_mode}` for `generation_id`. Binary header `codec` byte remains authoritative for PCM rate. |
| `tts.alignment` | `coordinator.py:294-307` | Optional no-op / debug store when `TTS_EMIT_ALIGNMENT=true` (fenced) |
| `tts.audio_end` | `coordinator.py:228-263` | **Fenced (`fenced=False` on backend!)**: payload `{provider, codec, total_bytes, chunks_sent, ttfb_ms, total_ms, tts_fallback, finish_reason, audio_duration_ms?, fallback_reason?}`. Message fallback flag is strictly `Boolean(payload.tts_fallback)` (never keyed off `finish_reason === "truncated"` alone, since `text_truncated=True` sends `tts_fallback: false` at `coordinator.py:233-235`). Reconcile Case A/B and zero-sample `IDLE` safely (§11). |
| `response.interrupted` | `session_manager.py:853-860` | **Authoritative M25 cancellation fence**: `{cancelled_generation_id, active_generation_id, reason, trigger_source, cancelled_at_stage, purged_downlink_items, history_patch_scheduled, cancel_propagation_ms}` → synchronously fence & flush queue + worklet + any in-flight MP3 decode/source. |
| `turn.superseded` | `coordinator.py:898-908` | Match `payload.discarded_turn_id` against the client's active pending turn ID (do **not** trust envelope `generation_id`, which carries `active_generation_id`); clear processing spinner if no newer generation is active. |
| `session.error` | `session_manager.py:1365-1374` | Recoverable codes (e.g., `cancel_rate_limited`, `invalid_vad_config`) display non-fatal warning while keeping WS open; fatal errors surface error UI. |
| `session.ended` | `session_manager.py:1115-1118` (`request_close`), `1655-1661` (`session.end`) | Detach WS/mic & disable reconnect; **if `drainingForClose === true`, keep playback AudioContext + worklet alive until `drained` or `12 s` fallback timer** before calling `dispose()`. |

### 2.3 WebSocket URL Construction & Protocol Gaps (Non-Blocking)
- **URL Derivation:** Derive `ws:`/`wss:` scheme from `new URL(resolveApiBase(), window.location.origin)` (converting `http:` → `ws:`, `https:` → `wss:`), targeting `/api/v1/sessions/${encodeURIComponent(sessionId)}/stream`.
- **Minor Backend Observations (Deferred to M27, Zero M26 Blockers):**
  - `session_manager.py:1598-1619` validates `metrics.playback_ack.event` and logs `ack_event`, `ack_generation_id`, `client_ts_ms`, ignoring `played_ms` today; backend `SPEAKING -> LISTENING` still transitions on `_run_response_turn()`'s `finally` (`STREAMING_PROTOCOL.md:243`). M26 sends `played_ms` per the normative spec; backend logging/transition refinement moves to M27.
  - `session_manager.py:1620-1633` echoes `client_ts_ms` on client `ping`, while server `ping` sends `{server_ts_ms}` — handled cleanly on client per §2.2 above.

---

## 3. Browser Audio Pipeline Design

### 3.1 Architecture Diagram

```mermaid
flowchart LR
    subgraph BrowserMain["Browser Main Thread (React 18 + ES Modules)"]
        MIC["getUserMedia (AEC/NS/AGC, mono)"] --> CAPN["AudioWorkletNode (pcm-capture-processor)"]
        CAPN --> SINK["GainNode(gain=0) muted pull sink"]
        WS["wsVoiceClient.js (WS v2.0 + ping/pong + connectionEpoch)"]
        PROTO["protocol.js (!BBBBIII + JSON envelope + SequenceTracker)"]
        CODEC["pcmCodec.js (LE align + Int16/Float32 + LinearResampler)"]
        Q["playbackQueue.js (2048 chunks / 4 MiB + pushSeq credit ledger)"]
        PLAY["streamingAudioPlayer.js (AudioContext + Gain + Analyser + Bounded MP3)"]
        HOOK["useStreamingVoice.js (Lifecycle + Goodbye Drain + OTP coord)"]
        UI["StreamingApp / VoiceOrb / Transcript / OtpCard"]
    end

    subgraph AudioThread["Dedicated AudioWorklet Rendering Thread"]
        CAPW["pcmCaptureProcessor.js (LPF + Downsample -> 16kHz, 512 samples)"]
        PLAYW["pcmPlaybackProcessor.js (10s Float32 Ring + 5ms Ramp + Sync Fence)"]
    end

    BE["FastAPI WS /api/v1/sessions/{id}/stream (M19-M25)"]

    MIC -.-> CAPW
    SINK --> DEST["AudioDestination"]
    CAPW -- "Transferable standalone Int16Array (1024 B)" --> PROTO
    PROTO -- "Binary 0x01 (gen=0)" --> WS
    WS <--> BE
    WS -- "Binary 0x02 / JSON" --> PROTO
    PROTO -- "JSON control / response.interrupted" --> HOOK
    PROTO -- "Binary 0x02 (gen=G, seq=S)" --> Q
    Q --> CODEC
    CODEC -- "Transferable standalone Float32Array" --> PLAYW
    PLAYW -- "push_ack / first_audio_played / progress / underrun / flushed / drained / overflow" --> PLAY
    PLAY --> HOOK
    HOOK --> UI
    PLAYW --> GAIN["GainNode -> AnalyserNode -> AudioDestination"]
```

### 3.2 Proposed Module Layout (Zero New Packages)
All existing v1 modules remain untouched behind `VITE_STREAMING_VOICE_ENABLED=false`:
- `frontend/src/streaming/protocol.js` — v2.0 binary pack/unpack (`!BBBBIII`), JSON envelope validation/builder, `SequenceTracker`, constants (`PROTOCOL_VERSION=0x02`, codec IDs, flag masks, close codes).
- `frontend/src/streaming/wsVoiceClient.js` — WS connection lifecycle, `ws:`/`wss:` URL derivation, `session.start`/`session.ready` handshake, heartbeat responder + RTT/clock-offset `ping`/`pong`, `connectionEpoch` isolation, bounded abnormal-close reconnect.
- `frontend/src/audio/pcmCodec.js` — strict even-byte PCM16 LE validation, endianness-safe `DataView` decoding/encoding, standalone-buffer helper (`toTransferableBuffer`), and stateful `LinearResampler` (chunk-0 onset initialization from `input[0]`, identity fast path).
- `frontend/src/audio/pcmPlaybackProcessor.js` — self-contained zero-import `AudioWorkletProcessor` wrapping exported `PCMPlaybackEngine` (unit-testable in Node Vitest).
- `frontend/src/audio/pcmCaptureProcessor.js` — self-contained zero-import `AudioWorkletProcessor` wrapping exported `PCMCaptureEngine` (stereo→mono downmix, non-finite sample sanitization, 2-pole biquad low-pass `< 7.5 kHz` anti-aliasing filter, `16 kHz` resampling, exact 512-sample / `1,024 B` framing).
- `frontend/src/audio/playbackQueue.js` — bounded staging `AudioPlaybackQueue` (`maxChunks = 2048`, `maxBytes = 4 MiB`), downlink `SequenceTracker`, M25 double-fenced `minAcceptedGenerationId`, `pushSeq` / `inFlightPushes` credit ledger, FIFO-tail `FLAG_EOS` preservation, non-PII diagnostics snapshot.
- `frontend/src/audio/streamingAudioPlayer.js` — synchronous-gesture `AudioContext` + per-module `WeakMap<AudioContext, Map<string, Promise<void>>>` cache (evicted on rejection), `AudioWorkletNode` + `GainNode` + `AnalyserNode`, bounded `CODEC_MP3` (`0x03`) `decodeAudioData` fallback with post-decode fence check, REST OTP `audio_base64` coordination, `processorerror` single-retry recovery, deterministic `dispose()`.
- `frontend/src/hooks/useStreamingVoice.js` — React lifecycle bridge (StrictMode-safe `disposed` reset on mount/call), rAF-batched `llm.token` UI updates, goodbye-drain retention, typed OTP coordination (`response.cancel(reason="otp_submit")` + REST verify/resend), unmount cleanup.
- Minimal additive branch in `frontend/src/App.jsx` exporting `<StreamingApp />` vs `<LegacyApp />` (never conditional hook calls inside one component; default `VITE_STREAMING_VOICE_ENABLED=false` renders exact v1 `<LegacyApp />` keeping all 24 existing tests and `qaAudit.test.js` static invariants intact).

---

## 4. AudioWorklet Processor Design

### 4.1 `pcmPlaybackProcessor.js` (`PCMPlaybackEngine`)
- **Zero-Allocation Hot Path:** Fixed `new Float32Array(ringCapacitySamples)` (`10 * sampleRate`) allocated **once**. `process(inputs, outputs)` uses only integer index arithmetic and scalar reads/writes (zero allocations, zero string ops).
- **Render Quantum:** Fixed Web Audio `128`-sample render quantum (parameterized for Node unit tests).
- **State Machine:**
  - `IDLE` — ring empty, outputs `0.0`.
  - `BUFFERING` — fills ring for active `generationId` until `bufferedSamples >= prebufferSamples` (`20 ms`) OR `eosReceivedForGen === true`.
  - `PLAYING` — pulls continuously; on sample #1 of `generationId`, sets `firstAudioPosted = true` and emits `first_audio_played` (`connectionEpoch`, `generationId`, `renderedSamples: 0`, `contextTime`, `bufferedSamples`). Increments `currentGenRenderedSamples` per rendered sample.
  - `RAMPING_DOWN` — entered on `flush` **only** when `state === "PLAYING"` AND `Math.abs(this.lastOutputSample) > 1e-6` AND context is running (otherwise emits `flushed` synchronously from `IDLE`). Linear `5 ms` fade-out (`rampSamples = Math.max(1, Math.round(sampleRate * 0.005))`) decays `rampStartSample → 0.0` at the head of `outputs[0]`. If a second non-immediate `flush` arrives mid-ramp, compute `currentRampSample = rampStartSample * (remainingRampSamples / rampSamples)` and restart the ramp smoothly from `currentRampSample` rather than jumping back to the old `rampStartSample` or cutting to `0.0`. If Turn N+1 (`gen >= minAcceptedGenerationId`) arrives during `RAMPING_DOWN`, its samples enter the **already-cleared** ring buffer and start outputting cleanly immediately after the `<= 5 ms` fade tail finishes.
  - `SHUTDOWN` — entered only on explicit `shutdown` message; clears ring buffer and causes `process()` to return `false`. **Underrun never returns `false`.**
- **Synchronous `flush` Semantics (Zero Race Window):** On receipt of `flush`, *immediately and synchronously* inside `onmessage`:
  1. Advance `this.minAcceptedGenerationId = Math.max(this.minAcceptedGenerationId, msg.minAcceptedGenerationId)`.
  2. Clear all ring samples belonging to `< minAcceptedGenerationId` (`head = 0`, `tail = 0`, `bufferedSamples = 0`, `eosReceived = false`).
  3. Snapshot `flushedRenderedSamples = this.currentGenRenderedSamples` and reset `this.currentGenRenderedSamples = 0` so prior-turn counts never leak into ramp tails or Turn N+1.
  4. If `msg.immediate === true` (e.g., `AudioContext.state !== "running"`), transition straight to `IDLE` and emit `flushed { rampCompleted: true }` immediately. Else if `state === "RAMPING_DOWN"`, compute `currentRampSample = rampStartSample * (remainingRampSamples / rampSamples)`: if `Math.abs(currentRampSample) > 1e-6`, set `rampStartSample = currentRampSample`, `remainingRampSamples = rampSamples`, and stay in `RAMPING_DOWN` (emitting `flushed { rampCompleted: true }` when the ramp finishes); otherwise transition to `IDLE` and emit `flushed { rampCompleted: true }`. Else if `state !== "PLAYING"` (i.e., `IDLE`/`BUFFERING`) OR `Math.abs(this.lastOutputSample) <= 1e-6`, transition straight to `IDLE` and emit `flushed { rampCompleted: true }` immediately; else set `rampStartSample = this.lastOutputSample`, `remainingRampSamples = rampSamples`, and enter `RAMPING_DOWN`.
- **Underrun Handling:** If `PLAYING` and `bufferedSamples === 0` before `eosReceived`, output `0.0`, increment `underrunCount`, emit throttled `underrun` (`>= 250 ms`), stay in `PLAYING` so next arriving sample resumes immediately without double pre-buffer stutter.
- **Self-Contained Vite 5 Packaging:** Conditional `if (typeof AudioWorkletProcessor !== "undefined" && typeof registerProcessor === "function") { ... registerProcessor("pcm-playback-processor", ...); }` loaded via `new URL("./pcmPlaybackProcessor.js", import.meta.url)`.

### 4.2 `pcmCaptureProcessor.js` (`PCMCaptureEngine`)
- **Input & Always-Pull Sink:** `getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } })` → `MediaStreamAudioSourceNode` → `AudioWorkletNode(ctx, "pcm-capture-processor", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] })` → **muted sink `GainNode(gain=0)` → `ctx.destination`** (ensures Chrome/Safari/Firefox always pull `process()`).
- **Mono Downmix & Sanitization:** Average all provided channels in `inputs[0]` into mono; replace any non-finite (`NaN` / `±Infinity`) value with `0.0`.
- **Anti-Aliasing + Downsampling:** Apply a lightweight self-contained 2-pole Butterworth biquad low-pass filter (`fc = 7200 Hz`, below 8 kHz Nyquist) whenever `inputSampleRate > 16000` (bypassed when `inputSampleRate === 16000`) before linear downsampling to `16,000 Hz`.
- **Framing & Tail Policy:** Accumulate into pre-allocated `Int16Array(512)` (`32 ms`, `1,024 B`). Every `512` samples, copy into a **standalone** `ArrayBuffer` (`byteOffset === 0 && byteLength === 1024`) and transfer via `[samplesBuffer]`. On `flush { reason: "audio_input_end" }`, zero-pad any non-empty partial `< 512`-sample tail into one final frame; on `mute` / `cancel` / `shutdown`, discard the partial tail.

---

## 5. Main-Thread / Worklet Message Contract

Every message carries `connectionEpoch` so stale async port deliveries across reconnect boundaries are unconditionally dropped.

### 5.1 Main Thread → Playback Worklet

| `type` | Fields | Transfer List | Semantics |
|---|---|---|---|
| `config` | `{ connectionEpoch, prebufferMs, fadeOutMs, progressIntervalMs, throttleMs }` | `[]` | Configure timing (`20 ms`, `5 ms`, `100 ms`, `250 ms`) |
| `push` | `{ connectionEpoch, pushSeq, generationId, samplesBuffer }` | `[samplesBuffer]` | Standalone `Float32Array` PCM decoded & resampled to `AudioContext.sampleRate`. Worklet **always** updates `lastProcessedPushSeq = msg.pushSeq` even when stale-rejecting or dropping overflow. |
| `eos` | `{ connectionEpoch, generationId }` | `[]` | Marks end-of-stream for `generationId`; bypasses remaining pre-buffer wait. If `state === "IDLE"` with `bufferedSamples === 0 && currentGenRenderedSamples === 0`, posts `eos_noop` (no bogus `playback_ended`). |
| `flush` | `{ connectionEpoch, minAcceptedGenerationId, cancelledGenerationId, reason, immediate }` | `[]` | Synchronously raises fence, purges ring, resets `currentGenRenderedSamples`, enters `RAMPING_DOWN` (or immediate `IDLE` when `immediate === true` / not playing), posts `flushed` with `lastProcessedPushSeq`. Idempotent. |
| `reset` | `{ connectionEpoch, initialGenerationId }` | `[]` | New connection epoch: hard-clears ring, counters, `lastProcessedPushSeq = 0`, sets `connectionEpoch` and `minAcceptedGenerationId = initialGenerationId`, replies `reset_ack`. |
| `shutdown` | `{ connectionEpoch }` | `[]` | Immediate silence, clears ring, sets `SHUTDOWN` (`process()` returns `false`). |

### 5.2 Playback Worklet → Main Thread

| `type` | Fields | Semantics |
|---|---|---|
| `first_audio_played` | `{ connectionEpoch, generationId, renderedSamples, contextTime, bufferedSamples, lastProcessedPushSeq }` | Emitted once when sample #1 of `generationId` is written to `outputs[0][0]`. Triggers `metrics.playback_ack(first_audio_played)`. |
| `progress` | `{ connectionEpoch, generationId, renderedSamples, bufferedSamples, totalDroppedSamples, lastProcessedPushSeq }` | Emitted every `~100 ms` while active (`PLAYING`/`BUFFERING`/`RAMPING_DOWN`) to advance credit ledger & `played_ms`. |
| `push_ack` | `{ connectionEpoch, pushSeq, generationId, acceptedSamples, droppedSamples, bufferedSamples, lastProcessedPushSeq, rejectedReason? }` | Emitted **immediately** whenever a `push` is stale-rejected or overflow-dropped (including when `IDLE`), or when buffer crosses below watermark, preventing credit deadlock! |
| `underrun` | `{ connectionEpoch, generationId, underrunCount, bufferedSamples }` | Throttled (`>= 250 ms`) underrun telemetry. |
| `overflow` | `{ connectionEpoch, generationId, droppedSamples, totalDroppedSamples }` | Throttled (`>= 250 ms`) overflow telemetry reporting cumulative dropped samples. |
| `flushed` | `{ connectionEpoch, cancelledGenerationId, minAcceptedGenerationId, renderedSamples, bufferedSamples, rampCompleted, lastProcessedPushSeq }` | Confirms synchronous ring purge (+ ramp status). Triggers `metrics.playback_ack(playback_stopped)`. |
| `drained` | `{ connectionEpoch, generationId, renderedSamples, bufferedSamples: 0, lastProcessedPushSeq }` | Confirms all samples for `generationId` up to `eos` were actually rendered. Triggers `metrics.playback_ack(playback_ended)`. |
| `eos_noop` | `{ connectionEpoch, generationId, bufferedSamples, lastProcessedPushSeq }` | Returned when `eos` arrives for an `IDLE` zero-sample generation (e.g., Case B purge); UI exits to `idle` without emitting bogus `playback_ended`. |
| `reset_ack` | `{ connectionEpoch, minAcceptedGenerationId }` | Confirms epoch reset complete. |
| `error` | `{ connectionEpoch, code, message }` | Structured processor fault. |

### 5.3 Capture Worklet Messages
- Main → Worklet: `config` (`{ connectionEpoch, targetSampleRate: 16000, frameSamples: 512, lowPassHz: 7200, enabled }`), `set_enabled` (`{ connectionEpoch, enabled }`), `flush` (`{ connectionEpoch, reason }`), `shutdown` (`{ connectionEpoch }`).
- Worklet → Main: `frame` (`{ connectionEpoch, samplesBuffer }` standalone `1,024 B` Int16 LE), `level` (`{ connectionEpoch, rms }` throttled), `error`.

---

## 6. PCM Format, Sample Rate, Channel Count, Frame Alignment & Byte Order

| Direction | Wire Codec | Sample Rate | Channels | Sample Format | Byte Order | Validation |
|---|---|---|---|---|---|---|
| Downlink (preferred) | `0x02` (`pcm_s16le_24k`) | `24,000 Hz` | `1` (mono) | Int16 | Little-endian | Even byte length (`% 2 === 0`), `<= 65,536 B`, `gen >= 1` |
| Downlink | `0x01` (`pcm_s16le_16k`) | `16,000 Hz` | `1` (mono) | Int16 | Little-endian | Even byte length, `<= 65,536 B`, `gen >= 1` |
| Downlink | `0x04` (`pcm_s16le_8k`) | `8,000 Hz` | `1` (mono) | Int16 | Little-endian | Even byte length, `<= 65,536 B`, `gen >= 1` |
| Downlink (legacy fallback) | `0x03` (`mp3`) | Stream header | `1–2` | MP3 | Compressed | **Never** passed to PCM worklet; routed to bounded MP3 accumulator + `decodeAudioData` (§13) |
| Uplink | `0x01` (`pcm_s16le_16k`) | `16,000 Hz` | `1` (mono) | Int16 | Little-endian | Exact `512` samples (`1,024 B`, `32 ms`), `gen === 0` |

- **Header vs Payload Endianness & Buffer Ownership:** Binary header integers are **big-endian** (`DataView.getUint32(off, false)` / `setUint32`). PCM16 samples are **little-endian** (`DataView.getInt16(byteOffset, true)` for guaranteed platform independence, or `Int16Array` fast path only when host endianness probe `isLittleEndianHost` is true AND `(view.byteOffset + 16) % 2 === 0`). Before transferring any `TypedArray.buffer` across `MessagePort`, `toTransferableBuffer(view)` verifies `view.byteOffset === 0 && view.byteLength === view.buffer.byteLength`; otherwise it slices/copies into a standalone `ArrayBuffer` so sibling views are never detached.
- **Authoritative Sample Rate Per Chunk:** PCM sample rate is derived from the binary frame header's `codec` byte (`0x01` → `16000`, `0x02` → `24000`, `0x04` → `8000`) — never solely from `tts.audio_start` — so rate changes or out-of-order arrivals before `tts.audio_start` decode accurately.
- **Normalization:** Decode `Math.max(-1, Math.min(1, int16 / 32768))`; encode `Math.round(Math.max(-1, Math.min(1, f32)) * (f32 < 0 ? 32768 : 32767))`.
- **Stateful `LinearResampler`:** Preserves fractional phase `pos` and `prevSample` across chunk boundaries. On the very first chunk of a generation (or after `reset` / `flush` / sample-rate change), initialize `prevSample = input[0]` (starting at phase `0`) to eliminate loud-onset half-amplitude clicks. Zero-overhead identity bypass when `srcRate === dstRate`.

---

## 7. Chunk Buffering & Scheduling Strategy

- **Ring-Buffer Pull vs `AudioBufferSourceNode` Scheduling:** Single persistent `AudioWorkletNode` pulling from a fixed circular `Float32Array` eliminates main-thread GC/render jitter, inter-chunk gaps, scheduling drift, and multi-node cancellation complexity.
- **Pre-Buffer Jitter Threshold:** `prebufferMs = 20` (`480` samples @ 24 kHz, `960` samples @ 48 kHz), matching backend `PCM16AudioFramer`'s `first_chunk_ms = 20`. `FLAG_EOS` releases `BUFFERING → PLAYING` immediately so short responses (`"Okay."`) never stall.
- **Underrun Policy:** Output `0.0` (clean silence), count `underrunCount`, emit throttled `underrun` (`>= 250 ms`), stay in `PLAYING` for instant resume.
- **Mono-to-Stereo Output:** Mirror each rendered mono sample to all channels of `outputs[0]` (centered L+R).

---

## 8. Queue Capacity & Backpressure (Race-Free Credit Ledger)

Two strictly bounded layers guarantee constant memory during 10-minute calls and realistic support replies (~60–90 s speech @ `tts_max_total_chars = 1500`, `config.py:174`):

| Layer | Bound | Memory Footprint | Policy When Full |
|---|---|---|---|
| Main-thread `AudioPlaybackQueue` | `maxChunks = 2048` AND `maxBytes = 4 * 1024 * 1024` (`4 MiB` ≈ `87.4 s` @ 24 kHz PCM16) | `<= 4 MiB` | Drop newest non-EOS incoming chunk, increment `overflowDroppedChunks`/`overflowDroppedBytes`, mark generation `overflowTruncated = true`, surface non-fatal truncation warning on transcript. **Always append `FLAG_EOS` at the strict FIFO tail** (bypassing cap only to append — never overtaking pending audio chunks!). |
| Worklet Ring Buffer (`PCMPlaybackEngine`) | `ringBufferSeconds = 10` (`10 * AudioContext.sampleRate` floats) | Fixed once: `960 KB` @ 24 kHz; `1.92 MB` @ 48 kHz | Drop excess tail samples, increment `totalDroppedSamples`, emit throttled `overflow` (`>= 250 ms`). Never reallocates. |

### 8.1 Race-Free `pushSeq` Credit Accounting (Fixes `M26-R1-C1`)
Main thread never blindly overwrites `workletBufferedSamples` from `progress` alone:
1. On every `push`, main thread increments `nextPushSeq += 1`, records `inFlightPushes.set(pushSeq, sampleCount)`, and transfers the standalone buffer.
2. Worklet tracks `lastProcessedPushSeq = msg.pushSeq` for **every** `push` received (accepted, stale-rejected, OR overflow-dropped).
3. Whenever the main thread receives `progress`, `push_ack`, `flushed`, `drained`, `eos_noop`, or `first_audio_played` carrying `(lastProcessedPushSeq, bufferedSamples)`:
   - Delete every entry in `inFlightPushes` with `seq <= lastProcessedPushSeq`.
   - Compute exact upper bound: `estimatedWorkletSamples = bufferedSamples + sum(inFlightPushes.values())`.
4. Pause dispatching from `AudioPlaybackQueue` whenever `estimatedWorkletSamples >= highWatermarkSamples` (`6 * AudioContext.sampleRate`). Whenever `push_ack` or `progress` lowers it below watermark (or immediately after `flushed`/`reset_ack`), pump queued chunks in strict FIFO order.
5. **Why deadlock is impossible:** Stale-rejected and overflow-dropped pushes emit `push_ack` immediately (even from `IDLE`), `progress` emits every `100 ms` while active, and `flush`/`reset` synchronously clears `inFlightPushes` for the old state!

---

## 9. Generation ID Propagation & Stale-Chunk Rejection

### 9.1 Double Fencing (Main Thread + Audio Thread)
1. **Main Thread (`AudioPlaybackQueue` + `StreamingAudioPlayer` + `useStreamingVoice`):** Rejects **all** stale binary `0x02` frames AND **all** stale JSON response events (`turn.agent_result`, `llm.response_start`, `llm.token`, `llm.response_end`, `tts.audio_start`, `tts.alignment`, `tts.audio_end`) where `generation_id < minAcceptedGenerationId` *before* decoding, resampling, or mutating UI state. (`turn.superseded` matches `payload.discarded_turn_id` strictly against the client's pending turn ID.)
2. **Audio Thread (`PCMPlaybackEngine`):** Independently drops any message where `msg.connectionEpoch !== this.connectionEpoch` or `msg.generationId < this.minAcceptedGenerationId`.

### 9.2 Exact M25 D3 Compatibility Rule
- VAD barge-in (`G → G+1` fence, Turn N+1 on `G+2`) and direct overlapping `new_turn` (`G → G+1` single advance) are both handled by:
  ```js
  minAcceptedGenerationId = Math.max(
    minAcceptedGenerationId,
    active_generation_id ?? 0,
    cancelled_generation_id != null ? cancelled_generation_id + 1 : 0,
  );
  ```
  accepting `generation_id >= minAcceptedGenerationId`.
- **Implicit Forward Advance:** If a binary chunk arrives with `generation_id > currentActiveGenerationId` (and `>= minAcceptedGenerationId`) without an intervening `response.interrupted`, purge older `currentActiveGenerationId` chunks, reset resampler, emit `flush` for the older generation, and switch cleanly to the new `generation_id`.
- **Per-Generation Map Eviction:** On every fence advance or epoch reset, evict entries `< minAcceptedGenerationId` from `ttsMetadataByGen`, `eosSentForGen`, `renderedSamplesByGen`, `pendingAgentResultByGen`, and `mp3BufferByGen`.
- **Complete Reconnect Epoch Reset (`connectionEpoch`):** Backend `GenerationFence` resets to `0` on reconnect (`session_manager.py:169`). On every `connectionEpoch` increment (and again on `session.ready`), clear **all** per-epoch state: `AudioPlaybackQueue`, `downlinkSeq = 1`, `uplinkSeq = 1`, `currentActiveGenerationId = 0`, `minAcceptedGenerationId = sessionReady.active_generation_id`, `resampler`, `ttsMetadataByGen`, `eosSentForGen`, `renderedSamplesByGen`, `inFlightPushes`, `workletBufferedSamples = 0`, `playedMs = 0`, `mp3BufferByGen`, and send `reset` to the worklet.

---

## 10. Cancellation & Barge-In Behavior

### 10.1 M25 Barge-In Sequence Diagram

```mermaid
sequenceDiagram
    participant U as User / Mic (PCMCapture)
    participant WS as wsVoiceClient.js
    participant S as Backend M25 (session_manager)
    participant Q as AudioPlaybackQueue (Main)
    participant W as PCMPlaybackEngine (Worklet)

    Note over S,W: Response Turn 1 playing (generation_id = 1)
    S-->>WS: Binary 0x02 (generation_id=1, seq=19)
    WS->>Q: enqueue(generation_id=1, seq=19)
    Q->>W: postMessage(push, pushSeq=19, generation_id=1)
    U->>WS: Binary 0x01 (512 samples PCM16 16kHz, generation_id=0)
    WS->>S: Uplink speech frames
    S->>S: Silero VAD + BargeInGate -> fence 1 -> 2, purge downlink
    S-->>WS: JSON response.interrupted {cancelled_generation_id: 1, active_generation_id: 2, trigger_source: "vad_barge_in"}
    WS->>Q: fence(minAcceptedGenerationId=2, reason="vad_barge_in") [SYNC]
    Q->>Q: Purge queued gen < 2, reset resampler, cancel in-flight MP3 decode
    Q->>W: postMessage(flush, minAcceptedGenerationId=2, cancelledGenerationId=1, immediate=(ctx.state !== "running"))
    W->>W: SYNC raise fence + clear ring + reset renderedSamples; 5ms ramp -> IDLE
    W-->>WS: postMessage(flushed, cancelledGenerationId=1, renderedSamples, bufferedSamples, lastProcessedPushSeq)
    WS->>S: JSON metrics.playback_ack {event: "playback_stopped", generation_id: 1, played_ms}
    Note over WS,Q: Late Binary 0x02 (generation_id=1, seq=20) arrives -> REJECTED by Q & W
    S-->>WS: JSON llm.response_start + Binary 0x02 (generation_id=3)
    WS->>Q: enqueue(generation_id=3 >= 2) -> plays immediately after <=5ms tail
```

### 10.2 Nine Mandatory M25 Cancellation Guarantees
1. **Authoritative Signal & Double-Stop Guard:** `response.interrupted` immediately fences; explicit Stop / typed OTP submit applies optimistic local `fence(currentGen + 1)` **at most once per `currentGen`**, clears `currentGen = 0` immediately, debounces Stop clicks, and sends `response.cancel(target_generation_id=cancelledGen, reason="user_stop" | "otp_submit")` only when `cancelledGen > 0`.
2. **Immediate Queue Purge:** All queued main-thread chunks with `gen < minAcceptedGenerationId` are discarded synchronously in `onmessage`.
3. **Scheduling Fenced:** Pending credit-window dispatches, `tts.audio_start` metadata, and in-flight MP3 `decodeAudioData()` results for `< minAcceptedGenerationId` are discarded immediately.
4. **Worklet Flush (`running` vs `suspended`):** When `AudioContext.state === "running"`, `flush` purges synchronously and applies a `5 ms` fade-out ramp (`RAMPING_DOWN → IDLE`). When `AudioContext.state !== "running"`, `flush` passes `immediate: true` so the worklet purges and emits `flushed` synchronously without stalling!
5. **Late Chunks Rejected:** Double-checked at both `AudioPlaybackQueue` and `PCMPlaybackEngine`.
6. **Non-Blocking Next Generation:** Turn N+1 (`G+1` or `G+2`) never awaits Turn N's remote cleanup or `flushed` ack.
7. **Honest Rendered-Audio Reporting:** Never claims OS/DAC hardware-buffered audio (`baseLatency + outputLatency`) was retracted; reports exact `renderedSamples` / `played_ms` written by `process()`.
8. **Idempotency:** Repeated `response.interrupted` or `flush` calls for the same or lower `generation_id` are safe no-ops.
9. **No Resumption After Reconnect/Reset:** Reconnect increments `connectionEpoch` and wipes every per-epoch queue/map/ring buffer.

### 10.3 Pre-Initialization Cancellation Race
If `response.interrupted`, `End Call`, or unmount arrives while `audioContext.audioWorklet.addModule()` is resolving: main thread persists `minAcceptedGenerationId` and `disposed` flags beforehand. Once `addModule()` resolves, if `disposed === true`, exit cleanly without creating nodes; otherwise immediately replay `config` + `reset` with the latest `connectionEpoch` and `minAcceptedGenerationId`.

---

## 11. End-of-Response, Fallback & Goodbye-Drain Behavior

- **Four Distinct Delivery Stages (Never Conflated):** (1) Received by WS → (2) Queued in Main Thread → (3) Transferred to Worklet → (4) Rendered by `process()`.
- **Reconciling EOS Signals:**
  - `FLAG_EOS` (binary `0x02`, 0-byte payload) appends strictly at the FIFO tail of `AudioPlaybackQueue` and forwards `{ type: "eos", generationId }` after all audio chunks of that generation.
  - `tts.audio_end`:
    - `finish_reason === "completed"`: wait for worklet `drained` before emitting `metrics.playback_ack(playback_ended)` and setting `idle`.
    - `finish_reason === "truncated"`: set message `fallback: Boolean(payload.tts_fallback)` (do **not** force `fallback: true` on `text_truncated` where `tts_fallback: false`), preserve already-queued audio, send `eos` if binary `FLAG_EOS` has not arrived; if the worklet replies `eos_noop` (Case B where 0 frames reached the client before purge), transition UI to `idle` **without** emitting bogus `playback_ended(played_ms=0)`.
    - `finish_reason === "fallback"` (`chunks_sent === 0`): set message `fallback: true`, cancel any empty pre-buffer state for `generation_id`, transition straight to `idle` without waiting for `drained`.
  - **No-TTS / Suppressed-End Paths:** When `session.ready.tts_streaming === false` (keyless dev), exit `processing → idle` directly on `llm.response_end`. *(Clarification from M26 implementation/audit: backend M24 emits **no wire signal** when `tts_audio_start_rejected` occurs at `coordinator.py:228`, so non-goodbye turns remain in `processing` until the next server event rather than falsely inferring completion client-side; see `streamingSessionController.js:92`.)*
- **Goodbye-Drain Preservation (`M26-R1-H3`):** When `turn.agent_result` carries `session_ended === true`, set `drainingForClose = true`. When server sends `session.ended` / close `1000` (which only waits for TCP queue flush, `tts_goodbye_drain_timeout_seconds = 5.0` at `config.py:167`, *not* browser playback), **close/detach WS and capture mic immediately and suppress reconnect, but keep the playback worklet + `AudioContext` alive** until `drained` fires (or bounded `12,000 ms` fallback timer covering the `10 s` ring + OS margin), then call `dispose()`. Also complete goodbye drain and call `dispose()` immediately on non-worklet goodbye paths — `llm.response_end` (when `!tts_streaming`), `tts.audio_end(finish_reason="fallback")`, `eos_noop`, or MP3 `AudioBufferSourceNode.onended` — so text-only or fallback goodbyes never stall for `12 s`. Skip sending `metrics.playback_ack` if WS is already closed. Manual `End Call` / unmount always calls `dispose()` immediately.

---

## 12. Reconnect & Processor Lifecycle

- **User-Gesture `AudioContext` Creation (`M26-R1-M5`):** Create `AudioContext` and invoke `ctx.resume().catch(() => {})` **synchronously at the top of the `Start Call` click handler before ANY `await`** (`startSession` / `getUserMedia`) to preserve Safari/iOS WebKit transient user activation. Monitor `onstatechange` and show a `"Tap to resume audio"` prompt if still `suspended`; if `onstatechange` transitions to `"suspended"` while a non-immediate `flush` is pending ramp completion, send `flush { immediate: true }` so the ramp/ack cannot stall.
- **Per-Module `addModule` Cache with Error Eviction:** Store `WeakMap<AudioContext, Map<string, Promise<void>>>` keyed by module URL (`pcmPlaybackProcessor.js` and `pcmCaptureProcessor.js` independently). Evict entries inside `.catch()` so transient load failures can retry.
- **WebSocket Reconnect Policy:**
  - Never reconnect on `1000` (normal close), `1008` (unsupported version), `1009` (`WS_CLOSE_MESSAGE_TOO_BIG`), `4003` (origin forbidden), `4004` (session expired/not found), `4029` (concurrency cap), or when `drainingForClose === true`.
  - Browsers may surface pre-accept `4003`/`4004`/`4029` rejections as `1006`; therefore if `!didOpenOnce`, allow at most `1` retry (else surface error cleanly).
  - On abnormal drop after open (`1006`, `1011`) during an active non-draining call: increment `connectionEpoch`, immediately flush/reset all per-epoch state (§9.2), retry with bounded backoff (`500 ms`, `1000 ms`, `2000 ms`, max `3` attempts) against the existing Redis `session_id` (`1,800 s` TTL).
- **React 18 StrictMode & Deterministic `dispose()`:** Reset `disposed = false` on effect mount / new call so StrictMode double-effect mounts never poison the ref. On `End Call` / unmount:
  1. Mark `disposed = true`, increment `connectionEpoch`.
  2. Clear heartbeat `setInterval`, reconnect `setTimeout`, goodbye fallback timer, and rAF handle.
  3. Best-effort `session.end` if open, `ws.close(1000)`, detach WS event handlers.
  4. Stop mic tracks (`track.onended = null`, `track.stop()`), disconnect `mediaStreamSourceNode` and `mutedSink`, send `shutdown` to capture node, clear `port.onmessage = null`, `port.close?.()`, disconnect capture node.
  5. Clear playback queue + MP3 buffers/sources (`.stop()`, `.disconnect()`), send `shutdown` to playback node, clear `port.onmessage = null`, `port.close?.()`, disconnect playback/gain/analyser nodes.
  6. Call `audioContext.close().catch(() => {})` and null all refs.

---

## 13. Error & Browser Compatibility Handling

| Condition | Detection | Behavior |
|---|---|---|
| Insecure HTTP (non-localhost) | `!window.isSecureContext` or missing `audioWorklet`/`mediaDevices` | Surface clear HTTPS message; v1 REST remains default when flag is `false` |
| Autoplay / `AudioContext` suspended | `ctx.state === "suspended"` after synchronous `resume()` | Keep WS + transcript alive; show tap-to-enable audio prompt; `flush` uses `immediate: true` |
| `AudioWorklet` unsupported / `addModule` failure | Missing `AudioWorkletNode` or rejected promise (cache evicted) | Surface explicit error/degradation notice; no crash, no fake playback claim |
| `processorerror` event | `node.onprocessorerror` | Clear `port.onmessage`, send `shutdown`, `port.close?.()`, disconnect old node, clear credit/`inFlightPushes`, recreate node (max `1` retry per call, budget reset on new call), replay `config` + `reset`; on 2nd error fall back to text-only notice |
| `CODEC_MP3` (`0x03`) downlink (`M26-R1-H5`) | Header `codec === 0x03` or `tts.audio_start.codec === "mp3"` | Never feed to PCM worklet. Accumulate bytes in bounded per-generation buffer (`maxMp3Bytes = 2 * 1024 * 1024`); on `FLAG_EOS` / `tts.audio_end`, call `decodeAudioData()` wrapped in `.catch()` (falling back cleanly to text-only display — and completing goodbye drain if `drainingForClose` — if decoding rejects on a corrupt or truncated `> 2 MiB` stream), **re-check `connectionEpoch` and `generationId >= minAcceptedGenerationId` after the `await`**, play via `AudioBufferSourceNode -> GainNode -> AnalyserNode -> destination` (tracked for synchronous `.stop()`/`.disconnect()` on `flush`/`dispose`). Drop & mark truncated if `> 2 MiB`. |
| REST OTP `audio_base64` during streaming (`M26-R1-H5`) | `verifyOtp` / `resendOtp` response (`auth.py:66-85, 119-138`) | Optimistically cancel active WS generation (`response.cancel(reason="otp_submit")`) before REST POST; route returned `audio_base64` through the same `StreamingAudioPlayer` MP3/buffer path fenced on current `connectionEpoch` (and skip REST audio if a newer WS generation has already started playing). |
| Mic permission denied / missing / unplugged | `NotAllowedError`, `NotFoundError`, `track.onended` | Clear user-facing error copy; keep call transcript usable |
| Recoverable `session.error` (`cancel_rate_limited`, config errors) | `payload.recoverable === true` | Surface non-fatal warning toast/status without closing WS |
| Oversized / malformed frame | `protocol.js` strict validator | Drop invalid frame, increment diagnostic counter; close only on fatal version/size codes |
| No PII in Diagnostics | All logs/snapshots | Counters, `generation_id`, `seq`, codec codes, and `ms` timings only — never transcripts, phone numbers, or OTPs |

---

## 14. Testing Strategy (Zero New Dependencies)

Running inside `frontend/vite.config.js` (`vitest run`, `environment: "node"`), strictly split into three honest tiers:

### Tier 1 — Automated Pure Unit Tests (Node Vitest)
- **`protocol.test.js`:** All `15` canonical hex vectors (`V1`–`V3`, `N1`–`N12`) from `STREAMING_PROTOCOL.md`, JSON envelope validation/builder, `SequenceTracker`, WS URL scheme derivation.
- **`pcmCodec.test.js`:** Even-byte validation, odd-byte rejection, endianness-independent `Int16 LE <-> Float32`, `toTransferableBuffer` standalone ownership, `LinearResampler` chunk-0 onset (`prevSample = input[0]`), identity bypass, `24k→48k`/`24k→44.1k` continuity.
- **`pcmPlaybackProcessor.test.js`:** `PCMPlaybackEngine` init, valid push, invalid/misaligned rejection, `20 ms` pre-buffer + EOS bypass, `eos_noop` on zero-sample `IDLE`, mono→stereo copy, 128-sample quantum, underrun silence without returning `false`, synchronous `flush` clearing ring & resetting `renderedSamples`, `5 ms` fade-out ramp + mid-ramp re-flush, `immediate: true` suspended flush, `lastProcessedPushSeq` ack on stale/overflow, throttled `overflow`/`underrun`, `shutdown` returning `false`.
- **`pcmCaptureProcessor.test.js`:** Stereo→mono downmix, non-finite sample sanitization, biquad anti-aliasing LPF + `48k/44.1k→16k` resampling, exact 512-sample standalone `1,024 B` frames, `audio.input.end` zero-padded tail vs mute/cancel discard, `shutdown`.
- **`playbackQueue.test.js`:** FIFO ordering, `2048` chunks / `4 MiB` cap + overflow truncation flag, FIFO-tail `FLAG_EOS` preservation, duplicate/out-of-order seq, `pushSeq`/`inFlightPushes` credit ledger (no under-count & no stall on stale-reject/overflow), implicit forward fence.

### Tier 2 — Automated Simulated Integration Tests (Node Vitest)
Using deterministic `FakeWebSocket`, `FakeAudioContext`, `FakeMessagePort`, fake clock, and real `PCMPlaybackEngine` / `AudioPlaybackQueue` / `StreamingAudioPlayer` / `wsVoiceClient`:
- **Full M25 Barge-In Flow:** Gen `1` plays → `first_audio_played` → `response.interrupted(cancelled_generation_id=1, active_generation_id=2)` → synchronous purge + `5 ms` ramp → `playback_stopped` → late gen `1` rejected → gen `3` (`G+2`) plays cleanly.
- **Pre-Init & Suspended Cancellation Races:** `response.interrupted` while `addModule()` pending AND while `AudioContext.state === "suspended"`.
- **Reconnect Epoch Isolation:** Abnormal close (`1006`) resets all per-epoch state (`currentActiveGenerationId`, resampler, metadata maps, `inFlightPushes`, seq trackers); no reconnect on `1000`/`1008`/`1009`/`4003`/`4004`/`4029`/`drainingForClose`; `!didOpenOnce` retry cap; server `ping` echoed `client_ts_ms` match.
- **Goodbye Drain, Fallback & OTP Coordination:** `session.ended` / close `1000` keeps playback alive during `drainingForClose` until `drained` or `12 s` fallback; Case B `eos_noop`, `tts_streaming=false`, and `text_truncated` (`tts_fallback=false`) behavior; `turn.agent_result` + `llm.response_end` `response_text` merge into `deriveOtpUiState()`; MP3 `decodeAudioData` post-await cancel fence & `2 MiB` cap; REST OTP audio coordination.
- **StrictMode & Lifecycle:** Mount/unmount/remount cleanup (all tracks/sources/sinks/ports/contexts/timers released) + all `24` existing tests (incl. `qaAudit.test.js` `TC-UI16`) green.

### Tier 3 — Manual Browser Verification Checklist *(Explicitly NOT Automated in Node)*
To be executed on real Chrome, Firefox, and Safari over HTTPS or `http://127.0.0.1:5173`: mic permission, `AudioWorklet` loading in Vite dev & prod builds, autoplay unlock, speaker/headphone AEC check, audible `5 ms` barge-in stop, and 5-minute memory check. Automated Node Vitest reports MUST never be misrepresented as hardware audio verification.

---

## 15. Latency Instrumentation Plan (M26 Anchors Feeding M27)

- **`metrics.playback_ack` (`performance.now()` relative ms since connect):**
  - `first_audio_played` (`played_ms = 0`) — true client audible TTFA anchor.
  - `playback_stopped` (`played_ms`) — true effective barge-in stop anchor.
  - `playback_ended` (`played_ms`) — playback completion anchor.
- **Clock-Offset Estimation:** Periodic `ping { client_ts_ms }` (every `15 s`) computes `rttMs` and approximate `serverOffsetMs = server_ts_ms - (tSend + rttMs / 2)`.
- **Read-Only `getDiagnostics()` (Zero PII):** `connectionEpoch`, `minAcceptedGenerationId`, `activeGenerationId`, `queuedChunks`, `queuedBytes`, `inFlightPushCount`, `estimatedWorkletSamples`, `underrunCount`, `staleDroppedChunks`, `overflowDroppedChunks`, `seqDroppedCount`, `seqOutOfOrderCount`, `baseLatencyMs`, `outputLatencyMs`, `rttMs`, `playbackState`.

---

## 16. Risks, Trade-Offs & Deferred Features

| Risk / Trade-Off | Mitigation / Status |
|---|---|
| **Acoustic Echo / Speaker Feedback** | Mic requests `echoCancellation: true, noiseSuppression: true, autoGainControl: true`, plus M25 server `BargeInGate` (`0.65`, `160 ms`, `250 ms`). Headphones recommended on weak OS AEC hardware. |
| **Capture / Playback Resampler Quality** | Capture uses 2-pole Butterworth low-pass (`7.2 kHz`) before linear downsampling; playback linear resampler initializes `prevSample = input[0]`. Polyphase FIR deferred unless listening tests warrant it. |
| **OS/DAC Hardware Buffer Latency** | `AudioContext.baseLatency + outputLatency` is physically unretractable; honestly reported in diagnostics. |
| **Background Tab Throttling** | `rAF` (orb & token batching) slows in hidden tabs; `AudioWorklet` keeps running safely inside bounded buffers. |
| **Nginx WS Proxy Gap** | `frontend/nginx.conf` lacks WS `Upgrade` headers today; local dev connects directly to `ws://127.0.0.1:8000`. Deferred to **M34**. |
| **Backend `played_ms` & `SPEAKING -> LISTENING`** | Deferred to **M27** alongside live waterfall UI dashboard. |
| **Progressive MP3 Streaming (MSE)** | Bounded `2 MiB` `decodeAudioData` fallback covers legacy `0x03`; MSE frame-streaming deferred unless free-tier MP3 latency becomes a priority. |

---

## 17. Open Design Decisions for Gate 1 User Approval

| ID | Decision | Recommended Default | Rationale |
|---|---|---|---|
| **D1** | Streaming feature flag default | `VITE_STREAMING_VOICE_ENABLED=false` (`.env.example` documented) | Preserves 100% of v1 REST behavior and all 24 existing tests until opted in |
| **D2** | M26 audio scope | **Both** Playback AudioWorklet + Capture AudioWorklet + WS v2.0 Client | True end-to-end full-duplex M25 barge-in |
| **D3** | AudioWorklet packaging | Self-contained zero-import ES modules (`new URL(..., import.meta.url)`) with conditional `registerProcessor` | Native Vite 5 dev/prod compatibility + direct Node Vitest unit testing |
| **D4** | Resampling strategy | Capture: 2-pole LPF (`7.2 kHz`) + linear downsample; Playback: stateful `LinearResampler` (chunk-0 onset fix + identity fast path) | Zero deps, anti-aliased VAD/STT uplink, click-free 44.1/48 kHz downlink |
| **D5** | `CODEC_MP3` (`0x03`) downlink handling | Bounded `2 MiB` accumulator + post-decode fenced `AudioBufferSourceNode` fallback | Safe against arbitrary backend MP3 chunk cuts and mid-decode barge-in |
| **D6** | npm dependency policy | **Zero new dependencies** (`frontend/package.json` unchanged) | Lean bundle, unchanged supply chain, deterministic Node Vitest coverage |

---

## 18. Independent Design Review Ledger (Phase 2)

- **Reviewer:** Fresh read-only `research` subagent `07626d95ba2b7db157c1df7ab206973a` (`Role: "Independent M26 Gate 1 Architecture Reviewer"`).
- **Model Disclosure:** Invoked with `Model="pro"` (Claude Opus and Claude Sonnet were unavailable as selectable subagent models in this runtime and were **not** used).
- **Round 1 Verdict:** `ACTION REQUIRED` — **`1 Critical / 5 High / 7 Medium / 4 Low`** (`17` findings). Round 2 verification confirmed **`15 CLOSED / 2 PARTIAL / 0 OPEN`**:

| ID | Severity | Resolution in Rev 2 | Round 2 Status |
|---|---|---|---|
| `M26-R1-C1` | Critical | Replaced blind `progress` overwrite with monotonic `pushSeq` / `inFlightPushes` credit ledger + immediate `push_ack` on stale/overflow + `immediate: true` flush when `AudioContext.state !== "running"` (§5, §8.1, §10.2) | **PARTIAL** → `M26-R2-M1` |
| `M26-R1-H1` | High | Raised staging cap to `2048` chunks / `4 MiB` (~`87 s` @ 24 kHz); added `overflowTruncated` UI warning (§8) | **CLOSED** |
| `M26-R1-H2` | High | Made `flush` synchronously advance fence, clear ring, reset `currentGenRenderedSamples`, ramp only when `PLAYING` & `running`, and restart smoothly on second `flush` (§4.1) | **PARTIAL** → `M26-R2-M2` |
| `M26-R1-H3` | High | Kept playback `AudioContext` + worklet alive after `session.ended` / `1000` while `drainingForClose === true` until `drained` or `12 s` timer; suppressed reconnect & skipped closed-WS ack (§11, §12) | **CLOSED** |
| `M26-R1-H4` | High | Fenced `turn.agent_result`, `llm.response_start`, `llm.response_end`, `llm.token`, `tts.*`; matched `turn.superseded` by `discarded_turn_id`; added `eos_noop`, `!tts_streaming` / `tts_audio_start_rejected` exit, and `Boolean(payload.tts_fallback)` (§2.2, §5.2, §9.1, §11) | **CLOSED** |
| `M26-R1-H5` | High | Replaced per-chunk MP3 decode with bounded `2 MiB` accumulator + post-`decodeAudioData` epoch/gen fence + `AudioBufferSourceNode` tracking; coordinated REST OTP `audio_base64` (§6, §13) | **CLOSED** |
| `M26-R1-M1` | Medium | Echo `payload.server_ts_ms` on server-initiated `ping` so `HeartbeatTracker.record_pong()` gets valid non-negative RTT (§2.2) | **CLOSED** |
| `M26-R1-M2` | Medium | Strict FIFO-tail `FLAG_EOS` append + throttled `overflow` (`>= 250 ms`) (§5.2, §8) | **CLOSED** |
| `M26-R1-M3` | Medium | Full per-epoch state clear on reconnect, added `1009` + `drainingForClose` + `!didOpenOnce` cap, single optimistic Stop fence + debounce (§9.2, §10.2, §12) | **CLOSED** |
| `M26-R1-M4` | Medium | Added `7.2 kHz` 2-pole LPF, muted `GainNode(0)` pull sink, stereo→mono downmix, non-finite guard, explicit tail zero-pad vs discard, `mediaStreamSourceNode.disconnect()`, `port.close?.()`, `track.onended` (§4.2, §12) | **CLOSED** |
| `M26-R1-M5` | Medium | Synchronous `AudioContext` create + `resume()` before any `await`, `WeakMap<AudioContext, Map<url, Promise>>` with `.catch()` eviction, full `processorerror` teardown/replay, `<StreamingApp />` vs `<LegacyApp />` + StrictMode `disposed` reset (§3.2, §12, §13) | **CLOSED** |
| `M26-R1-M6` | Medium | Merge `response_text: full_text` from `llm.response_end` before `deriveOtpUiState()` (§2.2) | **CLOSED** |
| `M26-R1-M7` | Medium | Enforced standalone `ArrayBuffer` transfer via `toTransferableBuffer`, `LinearResampler` chunk-0 onset `prevSample = input[0]`, and header-codec authoritative PCM sample rate (§4.2, §6) | **CLOSED** |
| `M26-R1-L1` | Low | Fixed `coordinator.py:749-765`, `tts.audio_end` fields, `session_manager.py:1115-1118`, and Mermaid wire keys (§2.2, §10.1) | **CLOSED** |
| `M26-R1-L2` | Low | Omit `stt_provider`/`tts_*` in `session.start` unless user-configured; explicit `ws:`/`wss:` + `encodeURIComponent(sessionId)` (§2.2, §2.3) | **CLOSED** |
| `M26-R1-L3` | Low | Per-gen map eviction `< minAcceptedGenerationId`, rAF-batched `llm.token` updates, explicit `devMockOtp` clearing (§2.2, §9.2) | **CLOSED** |
| `M26-R1-L4` | Low | Documented `TC-UI16` comment scan rule and non-fatal recoverable `session.error` handling (§1.3, §2.2, §13) | **CLOSED** |

- **Round 2 Verdict:** `ACTION REQUIRED` — **`0 Critical / 0 High / 2 Medium / 2 Low`** (`4` findings). All 4 remediated in Rev 3 and verified **`CLOSED`** in Round 3:

| ID | Severity | Resolution in Rev 3 | Round 3 Status |
|---|---|---|---|
| `M26-R2-M1` | Medium | Added `bufferedSamples` and `lastProcessedPushSeq` to `push_ack`, and `bufferedSamples` to `flushed` and `eos_noop` in §5.2 (plus Mermaid `flushed` line in §10.1) so §8.1 credit accounting never computes `undefined + sum = NaN` *(closes `M26-R1-C1`)* | **CLOSED** |
| `M26-R2-M2` | Medium | Fixed `rampStartSample` typo to `this.lastOutputSample` and added explicit `state === "RAMPING_DOWN"` smooth restart branch in §4.1 step 4 (no abrupt cut to `0.0` on second non-immediate `flush` mid-ramp) *(closes `M26-R1-H2`)* | **CLOSED** |
| `M26-R2-L1` | Low | Trigger immediate goodbye-drain completion + `dispose()` on non-worklet paths (`!tts_streaming` / `tts_audio_start_rejected` `llm.response_end`, `tts.audio_end(finish_reason="fallback")`, `eos_noop`, MP3 `AudioBufferSourceNode.onended`, and MP3 decode error) (§11, §13) | **CLOSED** |
| `M26-R2-L2` | Low | Enforced single `deriveOtpUiState()` call per turn on `llm.response_end` only (§2.2), switched Mermaid worklet `flush`/`flushed` fields to camelCase `cancelledGenerationId` (§10.1), added `.catch()` text-only fallback on `decodeAudioData()` rejection (§13), and sent `flush { immediate: true }` if `onstatechange` suspends mid-ramp (§12) | **CLOSED** |

- **Round 3 Verdict:** **`PASS`** — **`0 Critical / 0 High / 0 Medium / 0 Low`** (`17 / 17` Round 1 findings and `4 / 4` Round 2 findings **`CLOSED`**; zero new contradictions or regressions found). *Non-blocking Phase 3 implementation note:* when coalescing two mid-ramp `flush` messages, track the latest `cancelledGenerationId` (or emit an immediate `flushed` for the earlier flush).
- **Gate 1 Sign-Off Status (Historical):** **`M26 DESIGN APPROVED`** — subsequently implemented & published at `d4adc135a43012ea75369b72fefe1311e323d71c` (`5` commits, `28` files) and remediated following the fresh acceptance audit (`d1a82d80`), with post-remediation independent audit **`PASS` (`0C/0H/0M/3L`, `Model="pro"` `5eb9498c`)**. See [26-implementation-report.md](26-implementation-report.md), [26-independent-audit-report.md](26-independent-audit-report.md), and [26-remediation-ledger.md](26-remediation-ledger.md).
