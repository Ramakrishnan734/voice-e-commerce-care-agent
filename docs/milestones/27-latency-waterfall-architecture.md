# Milestone 27 — Live Latency Waterfall Instrumentation Architecture (Rev 4 — Approved)

> **Status:** **APPROVED** — Independent Phase 2 Round 4 Verification **`PASS`** (`0 Critical / 0 High / 0 Medium / 0 Low`, `7ee14bb590843c8e0c082c381735182e`)
> **Milestone:** `27 — Live Latency Waterfall Instrumentation`
> **Date:** `2026-12-28`
> **Published M26 Baseline:** `main` @ `b2177d1bf2255685aefac5e122e74ca02283ace5`
> **Pre-M27 Backup:** `m27_pre_impl_backup_20261228T053811Z.tar.gz` (`28` files, `121,011` B, SHA-256 `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357`)
> **Telemetry Mode:** Local-only in-browser diagnostics (zero external transmission, zero new WS messages, zero new npm dependencies)

---

## 1. Executive Summary & Scope Boundaries

VoiceCare v2 Milestone 27 adds **correlated, clock-safe, privacy-preserving Live Latency Waterfall Instrumentation** to the streaming frontend path (`VITE_STREAMING_VOICE_ENABLED=true`).

### 1.1 Hard Boundaries & Protected Files
M27 operates **exclusively in non-protected frontend observability/streaming/UI files**. Zero modifications are made to:
- `backend/` (all Python services, routes, contracts, tests, and config)
- `docs/STREAMING_PROTOCOL.md` (protocol v2.0 remains unchanged)
- `frontend/package.json` & `frontend/package-lock.json` (zero new npm dependencies)
- `frontend/src/hooks/useVoiceRecorder.js` (legacy v1 recorder untouched)
- `frontend/src/styles/tokens.css` (design tokens reused verbatim)
- `frontend/src/App.jsx` (`LegacyApp` behavior untouched)
- `frontend/src/audio/pcmPlaybackProcessor.js` & `frontend/src/audio/pcmCaptureProcessor.js` (zero-import byte-identical AudioWorklets untouched)
- `frontend/src/audio/streamingAudioPlayer.js` (unmodified — see §2.2 for exact callback boundaries and limitations)

### 1.2 Deferred M26 Items (Explicitly Out of Scope)
The three accepted non-blocking Low findings from M26 audit `5eb9498c51fed67775c4eb4b8c9c387e` remain **deferred to M31/M32** and are **NOT** reopened, modified, or claimed resolved by M27:
- `M26-PR-L1` (`pcmPlaybackProcessor.js:315-322`)
- `M26-PR-L2` (`streamingSessionController.js:274-294`)
- `M26-PR-L3` (`streamingSessionController.js:394-435`)

---

## 2. Existing Runtime Lifecycle Mapping

### 2.1 End-to-End Stage & Signal Inventory

Classification:
- **WIRE** — Already emitted on WebSocket v2.0 or REST JSON without backend changes.
- **NEW-FE** — Newly recorded client-side milestone inside `frontend/src/observability/` + controller/WS client hooks.
- **UNOBSERVABLE** — Cannot be measured without backend changes or physical OS/hardware probes; represented explicitly with `measurementStatus: "unavailable"` (never fabricated).

| # | Lifecycle Stage | Actual File / Function | Signal / Wire Event | Classification | Clock Domain | Exact Semantics & Caveats |
|---|---|---|---|---|---|---|
| 1 | Call setup (REST `POST /sessions`) | `streamingSessionController.js:296-352` (`startCall`) | `session.start_requested`, `session.created`, `session.create_failed` | **NEW-FE** | `frontend_monotonic` | Measures REST session creation RTT + synchronous `unlockOnUserGesture()` overhead before WS open. `session.create_failed` skips `AbortError` (`line 327`). |
| 2 | WS connect & protocol readiness | `wsVoiceClient.js:128-305` (`_openSocket`, `_sendSessionStart`, `_handleMessage`) | `ws.connect_started`, `ws.open`, `ws.session_start_sent`, `ws.session_ready` | **NEW-FE** + **WIRE** | `frontend_monotonic` (+ `backend_monotonic` `env.ts_ms` on `session.ready`) | Captures TCP/WS handshake + `session.start → session.ready` time. Recorded strictly in `onSessionReady` (never duplicated in `onControlEvent`). |
| 3 | Heartbeat RTT & clock offset | `wsVoiceClient.js:21,174-178,278-289`; `session_manager.py:1620-1633` | `ping`, `pong` (`client_ts_ms`, `server_ts_ms`) | **WIRE** + **NEW-FE** | `frontend_monotonic` + `backend_monotonic` | Uses `anchorFeMs = receivedAtMs - rttMs / 2` and `anchorServerTsMs = serverTs` (see §4.3). **Caveat:** `HEARTBEAT_INTERVAL_MS = 15000` (`wsVoiceClient.js:21`) creates an initial ~15 s blind window after connect/reconnect during which cross-domain estimates are `unavailable`. |
| 4 | Mic capture start & first uplink frame | `streamingSessionController.js:394-435,1065-1068` (`toggleMic`, `_handleCaptureFrame`) | `capture.start_requested`, `capture.ready`, `capture.first_frame_sent`, `capture.cancelled`, `capture.ended` | **NEW-FE** | `frontend_monotonic` | `capture.ready` covers `getUserMedia` + worklet load. **Gap:** OS/driver mic buffer latency before first 512-sample (32 ms) frame is **UNOBSERVABLE**. Continuous idle/silence frames while mic stays open increment a session counter only (no bogus new turns — see §3.4). |
| 5 | Manual push-to-talk endpoint | `streamingSessionController.js:401-416` (`toggleMic`) | `capture.start_flush`, `capture.flush_completed`, `capture.input_end_sent` | **NEW-FE** | `frontend_monotonic` | Records `flushCaptureAndWait(..., 150)` wait + `acked` boolean. If `line 408` aborts between `flushCaptureAndWait` and `sendAudioInputEnd`, `capture.input_end_sent` is NOT emitted (turn marked `incomplete` or flush left as orphan). |
| 6 | Silero VAD speech onset | `vad/endpointing.py:150,177-178,381`; `session_manager.py:144-152,209,2440-2454`; `streamingSessionController.js:755-758` | `vad.speech_start` (`env.ts_ms`, `payload.vad_onset_ms`, `payload.frame_seq`, `payload.probability`) | **WIRE** + **NEW-FE** | `backend_monotonic` (`env.ts_ms`) / `backend_reported` (`vad_onset_ms` **timestamp**) / `frontend_monotonic` (arrival) | **Critical (`M27-ARCH-H1`):** `payload.vad_onset_ms` is a **cumulative session timestamp** from `EndpointingStateMachine._session_created_ts` (`endpointing.py:150`, created at `session_manager.py:144-152` *before* `connected_at` at `line 209`). It is **NOT** a latency/duration and is **NEVER** rendered as a standalone duration bar, subtracted from `env.ts_ms`, or included in `bottleneck`. |
| 7 | Silero VAD endpoint finalized | `vad/endpointing.py:416`; `session_manager.py:2490-2507`; `streamingSessionController.js:760-764` | `vad.speech_end` (`env.ts_ms`, `payload.speech_duration_ms`, `payload.silence_duration_ms`, `payload.vad_endpoint_ms`) | **WIRE** + **NEW-FE** | `backend_monotonic` (`env.ts_ms`) / `backend_reported` (`speech_duration_ms`, `silence_duration_ms`, `vad_endpoint_ms` **timestamp**) / `frontend_monotonic` (arrival) | **Critical (`M27-ARCH-H1`):** `payload.vad_endpoint_ms` is also a cumulative timestamp on `_session_created_ts`, NOT a latency. Only `vad_utterance_span = vad_endpoint_ms - vad_onset_ms` (same VAD clock; excludes `min_speech_ms` debounce) and informational scalars `speech_duration_ms` / `silence_duration_ms` (hangover wait) are derived — all excluded from response-latency `bottleneck`. `env.ts_ms` is the server TTFA start anchor (`STREAMING_PROTOCOL.md:290`). |
| 8 | Streaming STT first partial | `session_manager.py:2614-2627`; `sarvam.py:234,522`; `streamingSessionController.js:766-769` | `transcript.partial` (`env.ts_ms`, `payload.latency_ms`, `payload.provider`) | **WIRE** (first partial only) | `backend_monotonic` / `backend_reported` / `frontend_monotonic` (arrival) | Tier A streaming STT only. **Anchor note:** `sarvam.py:522` measures `latency_ms` from `self._started_at` (STT WS connect, `sarvam.py:234`), NOT from `vad.speech_end`. Subsequent partials increment `partialCount` only. |
| 9 | STT final transcript | `session_manager.py:2628-2656`; `sarvam.py:569`; `groq_whisper.py:219`; `streamingSessionController.js:771-780` | `transcript.final` (`env.ts_ms`, `payload.stt_ms`, `payload.duration_seconds`, `payload.is_valid`, `payload.failure_reason`) | **WIRE** + **NEW-FE** | `backend_monotonic` / `backend_reported` / `frontend_monotonic` (arrival) | **Anchor note:** `stt_ms` measures post-`finish_input` finalization (`sarvam.py:569`) or post-EOS HTTP duration (`groq_whisper.py:219`). `text` is NEVER copied to telemetry. |
| 10 | Intent routing vs DB/Agent sub-stages | `coordinator.py:719-959` (`handle_transcript_handoff`) | `turn.agent_result` (`env.ts_ms`, `payload.response_mode_effective`, `payload.status`, `payload.session_ended`) | **WIRE** (coarse boundary only) | `backend_monotonic` / `frontend_monotonic` (arrival) | **Exact `llm_route_ms` / `db_agent_ms` split is UNOBSERVABLE** unless backend emits `metrics.turn_waterfall`. Combined `transcript.final (ts_ms) → turn.agent_result (ts_ms)` is derived as `agent_processing` (covers handoff queue + intent classify + Phase 2 lock/DB/agent + grounding). |
| 11 | LLM response start & first token | `coordinator.py:962-970,1039-1047,1152-1213`; `streamingSessionController.js:835-847` | `llm.response_start` (`payload.mode`), first `llm.token` (`payload.index` → metadata `token_index`) | **WIRE** + **NEW-FE** | `backend_monotonic` / `frontend_monotonic` (arrival) | Only **first** `llm.token` creates an event (`llm.first_token`); remaining tokens increment `tokenCount` only. Deterministic mode emits zero `llm.token` events. |
| 12 | LLM response end | `coordinator.py:734,776-789,972-989,1038,1167,1209,1327-1374`; `streamingSessionController.js:849-889` | `llm.response_end` (`env.ts_ms`, `payload.ttft_ms`, `payload.total_ms`, `payload.fallback_used`, `payload.fallback_reason`) | **WIRE** + **NEW-FE** | `backend_monotonic` / `backend_reported` / `frontend_monotonic` (arrival) | **Existing semantic trap:** `coordinator.py:781,975,1330,1359` all compute `payload.total_ms` from `started = time.perf_counter()` at `coordinator.py:734` (start of `handle_transcript_handoff`, **NOT** `llm.response_start`). `payload.ttft_ms` (`1167,1209`) IS measured from `stream_started` (`1038`) to first enqueued token. Existing `state.lastLatency` remains untouched. |
| 13 | Sentence/clause buffering | `coordinator.py` (`SentenceClauseBuffer`) | *(none emitted)* | **UNOBSERVABLE** | — | Reported as `unavailable` unless `metrics.turn_waterfall.stages_ms.sentence_buffer_ms` arrives. |
| 14 | TTS start & first audio chunk received | `coordinator.py:409-443`; `streamingSessionController.js:684-694,891-894` | `tts.audio_start` (`env.ts_ms`, `payload.codec`, `payload.source_mode`), first accepted non-empty binary `0x02` frame (`frame.tsMs`, `frame.flags & FLAG_FIRST_AUDIO_CHUNK`) | **WIRE** + **NEW-FE** | `backend_monotonic` / `frontend_monotonic` (arrival) | **Backpressure note:** `tts.audio_start` (`coordinator.py:409`) precedes `await session.send_audio_chunk_paced()` (`line 443`), so under downlink backpressure `tts.audio_start.ts_ms` can precede the first binary chunk's `frame.tsMs` by up to `tts_backpressure_timeout_seconds` (`3.0 s`). Subsequent chunks increment `audioChunks` / `audioBytes` only. |
| 15 | TTS synthesis end | `coordinator.py:240-263,383,462`; `streamingSessionController.js:896-924` | `tts.audio_end` (`env.ts_ms`, `payload.ttfb_ms`, `payload.total_ms`, `payload.audio_duration_ms`, `payload.finish_reason`, `payload.tts_fallback`, `payload.fallback_reason`, `payload.chunks_sent`) | **WIRE** + **NEW-FE** | `backend_monotonic` / `backend_reported` / `frontend_monotonic` (arrival) | `payload.ttfb_ms` (`line 462`) = `tts_started` (after first clause, `line 383`) → first paced chunk enqueue (includes any `send_audio_chunk_paced` wait!). `payload.total_ms` (`line 246`) = handoff `started_at` → `tts.audio_end`. Suppressed on external cancel or `tts_audio_start_rejected` (no wire signal). |
| 16 | Frontend audio decode/buffer & first render | `streamingSessionController.js:979-983` (`_handleFirstAudioPlayed`); `streamingAudioPlayer.js:867-892` | `playback.first_audio_played` | **NEW-FE** | `frontend_monotonic` | PCM worklet: sample #1 written to `outputs[0][0]`. WS MP3: right after `source.start()` succeeds. **Hardware Gap:** OS audio driver/DAC/speaker propagation beyond browser-reported `baseLatency`/`outputLatency` (`getDiagnostics()`) is **UNOBSERVABLE**. |
| 17 | Playback completion / EOS no-op / MP3 finish | `streamingSessionController.js:1004-1059` | `playback.ended`, `playback.eos_noop`, `playback.mp3_finished` | **NEW-FE** | `frontend_monotonic` | Records `played_ms`/`duration_ms`. `playback.eos_noop` emitted **after** `hasActiveMp3ForGen(msg.generationId)` guard (`line 1025`). |
| 18 | Interruption / Barge-in / Stop | `session_manager.py:840-860`; `streamingSessionController.js:448-485,718-737,985-1002` | `user.stop_requested`, `response.interrupted`, `playback.stopped` | **WIRE** + **NEW-FE** | `backend_monotonic` / `backend_reported` / `frontend_monotonic` | Backend `cancel_propagation_ms` (`840`) is server-only fence+cancel enqueue — NEVER substituted for audible stop. `playback.stopped` records `ramp_completed` (`pcmPlaybackProcessor.js:80`). WS MP3 stop with `playbackNode === null` emits synchronous `playback.stopped` (`note: "mp3_buffer_stopped_sync"`). |
| 19 | Superseded turn / Session errors / Close | `coordinator.py:898-909`; `streamingSessionController.js:739-753,782-799,927-977` | `turn.superseded` (`payload.discarded_turn_id`), `session.error`, `session.ended`, `ws.reconnect_scheduled`, `ws.close` | **WIRE** + **NEW-FE** | `backend_monotonic` / `frontend_monotonic` | Raw `ws.close` `event.reason` and `err.message` free text are **NEVER** stored; only numeric `close_code` and sanitized `error_code` / closed-enum `reason`. |
| 20 | REST OTP turns (hybrid path) | `streamingSessionController.js:527-656` (`_submitOtpAction`), `457-468` (`stopSpeaking`), `684-694` (`_handleBinaryFrame`), `1037-1046` (`_handleMp3Finished`) | `otp.request_started`, `otp.response_received`, `otp.request_failed`, `otp.audio_play_started`, `otp.audio_play_skipped`, `otp.audio_ended`, `otp.audio_stopped` | **NEW-FE** | `frontend_monotonic` (+ optional `backend_reported` `turn.latency_ms.*`) | Isolated `turnKind: "rest_otp"`. Separate `inFlightOtpTurnKey` and `playingOtpTurnKey` eliminate back-to-back OTP races (`M27-ARCH-H4`). `otp.request_failed` records HTTP status / sanitized code only — NEVER `err.message`. |
| 21 | Optional server waterfall event | `docs/STREAMING_PROTOCOL.md:201` (not currently emitted) | `metrics.turn_waterfall` (fenced via `_isStaleGen(genId)`) | **DEFENSIVE-WIRE** | `backend_reported` | Flattens allowlisted `stages_ms.*` numeric keys and `providers.{stt,llm,tts}` enum strings before `sanitizeLatencyMetadata` (`M27-ARCH-M3`). |

### 2.2 `streamingAudioPlayer.js` Unmodified Boundary
Keeping `streamingAudioPlayer.js` unmodified preserves the audited M26 audio core verbatim. Documented honest limitations:
- Exact `decodeAudioData()` duration (`streamingAudioPlayer.js:749,805`) and per-frame `postMessage` transfer latency are aggregated inside **`frontend_audio_startup`** (`tts.first_chunk_received → playback.first_audio_played`).
- `playBase64Audio()` (`779-821`) returns bare `false` without a reason string (note line `820` forwards to `_playDecodedBuffer()` which can also return `false`); when it returns `false` without an earlier `onMp3Finished({ played: false, reason })`, `otp.audio_play_skipped` records `reason: "player_returned_false"`.
- If a WS MP3 turn is interrupted while `playbackNode` IS non-null and `IDLE` without fence advance (`pcmPlaybackProcessor.js:334-341,428-430`), `flushed` will not fire and `client_stop_to_flush` / `interrupt_recv_to_flush` remain `unavailable` (explicitly warned).

---

## 3. Latency Event Model

### 3.1 Canonical `LatencyEvent` Schema (`frontend/src/observability/latencySchema.js`)

```js
{
  eventId: "lat-evt-000142",       // monotonically increasing counter per tracker instance
  traceId: "a1b2c3d4:e1:t-003",    // `${sessionShortTag}:e${connectionEpoch}:${turnKey}` (or `${sessionShortTag}:e${connectionEpoch}:session`)
  sessionId: "<uuid-or-null>",     // opaque session UUID only
  connectionEpoch: 1,              // WsVoiceClient epoch (>= 0; 0 for pre-WS REST calls)
  turnKey: "t-003",                // unique local monotonic key: "t-001", "t-002", ... (or null for session events)
  turnId: "turn-003",              // server turn_id when known, else null
  responseId: "resp-003",          // server response_id when known, else null
  generationId: 1,                 // >= 0 (0 for pre-generation/capture/session events)
  eventName: "vad.speech_end",     // closed allowlist constant from LATENCY_EVENT_NAMES
  wallClockMs: 1735364200123,      // Date.now() — DISPLAY ONLY, NEVER subtracted for durations
  monotonicMs: 14820.42,           // frontend performance.now()
  backendMonotonicMs: 8310,        // envelope.ts_ms or binary frame.tsMs (uint32 mod 2^32), else null
  component: "backend_vad",        // closed enum
  stage: "vad_endpoint",           // closed enum matching stage IDs
  source: "ws_control",            // local_hook | ws_control | ws_binary | rest_api | audio_callback | server_payload
  clockDomain: "frontend_monotonic", // frontend_monotonic | backend_monotonic | backend_reported | cross_domain_estimated
  measurementStatus: "measured",   // measured | derived | estimated | unavailable | invalid
  metadata: { /* strictly allowlisted & typed scalars only */ }
}
```

### 3.2 Hardened `sanitizeLatencyMetadata` Privacy Allowlist (`M27-ARCH-M3`)

All non-primitive values are rejected (nested objects on `metrics.turn_waterfall` are explicitly flattened before sanitization). **Zero free-text strings are accepted.**

1. **Closed Enum String Keys** (exact lowercase/symbol membership check; unknown value dropped):
   - `provider`, `stt_provider`, `llm_provider`, `tts_provider`: `/^(groq|groq_whisper|sarvam|smallest|elevenlabs|mock|deterministic|unknown|none)$/`
   - `mode`, `response_mode_effective`, `source_mode`: `{"llm_stream", "deterministic", "clause_stream", "single_shot", "unknown"}`
   - `codec`: `{"pcm_s16le_16k", "pcm_s16le_24k", "pcm_s16le_8k", "mp3", "none"}`
   - `finish_reason`: `{"completed", "truncated", "fallback", "stop", "length", "cancelled", "unknown"}`
   - `cancelled_at_stage`: `{"llm", "tts", "playback", "idle", "draining", "closed", "unknown"}`
   - `trigger_source`: `{"vad_barge_in", "client_cancel", "new_turn", "otp_submitted", "unknown"}`
   - `status`: `{"success", "not_found", "needs_input", "requires_auth", "otp_required", "business_rule_violation", "error", "ended", "unclear_audio", "stt_error", "unknown"}`
   - `cancel_reason`, `reason`: closed allowlist `{"user_stop", "barge_in", "otp_submit", "otp_submitted", "new_turn", "response_interrupted", "user_hangup", "navigate_away", "goodbye", "manual_stop", "mute", "eos", "cancel", "implicit_advance", "version_conflict_auth_transition", "version_conflict_stale_turn", "session_ended", "cancelled", "preempted_by_ws", "preempted_by_otp", "player_returned_false", "start_failed", "empty", "decode_unavailable", "decode_error", "idle_timeout", "unknown"}`
   - `kind`: `{"speech", "rest_otp", "verify", "resend", "pcm_queue_overflow", "mp3_buffer_overflow", "mp3_buffer_stopped_sync", "unknown"}`
2. **Strict Token-Regex String Keys** (max 64 chars, no whitespace/slashes/query strings):
   - `error_code`, `failure_reason`, `fallback_reason`: `/^[a-zA-Z0-9_.:-]{1,64}$/` *(wire `session.error.payload.code` is mapped to `error_code`; raw `err.message` and raw WS `event.reason` are NEVER passed)*
   - `discarded_turn_id`: `/^[a-zA-Z0-9_-]{1,64}$/` *(covers 36-char UUID v4 per `STREAMING_PROTOCOL.md:215`)*
   - `note`: closed allowlist of internal diagnostic codes (`"mp3_buffer_stopped_sync"`, `"uint32_wrap_adjusted"`, `"no_heartbeat_sync_in_epoch"`, `"implicit_advance"`, `"vad_disabled_passthrough"`, `"orphan_binary_gen"`, `"text_only_fallback"`)
3. **Boolean Keys:** `fallback_used`, `tts_fallback`, `tts_streaming`, `vad_enabled`, `barge_in_enabled`, `is_valid`, `recoverable`, `retryable`, `is_reconnect`, `session_ended`, `overflowed`, `acked`, `is_rest_otp`, `flag_first_audio_chunk`, `ramp_completed`, `grounded`.
4. **Finite Numeric Keys** (finite `number`, never `NaN`/`Infinity`): `sample_rate`, `channels`, `close_code`, `attempt`, `delay_ms`, `chunks_sent`, `total_bytes`, `frame_seq`, `packet_index`, `token_index` *(mapped from wire `llm.token.payload.index`)*, `played_ms`, `duration_ms`, `duration_seconds`, `speech_duration_ms`, `silence_duration_ms`, `vad_onset_ms`, `vad_endpoint_ms`, `stt_ms`, `latency_ms`, `ttft_ms`, `ttfb_ms`, `total_ms`, `audio_duration_ms`, `cancel_propagation_ms`, `purged_downlink_items`, `rtt_ms`, `server_offset_ms`, `base_latency_ms`, `output_latency_ms`, `underrun_count`, `stale_dropped_chunks`, `probability`, `http_status`, `e2e_server_ttfa_ms`, `llm_route_ms`, `db_agent_ms`, `sentence_buffer_ms`, `barge_in_ms`, `stt_first_partial_ms`, `stt_final_ms`, `llm_ttft_ms`, `tts_ttfb_ms`.
5. **Defensive `metrics.turn_waterfall` Flattening:** Accept only if `!_isStaleGen(genId)` and `payload` is a plain object. Extract `payload.stages_ms.{vad_endpoint_ms, stt_first_partial_ms, stt_final_ms, llm_route_ms, db_agent_ms, llm_ttft_ms, sentence_buffer_ms, tts_ttfb_ms, e2e_server_ttfa_ms}` and `payload.providers.{stt, llm, tts}` (mapped to `stt_provider`, `llm_provider`, `tts_provider`), plus `payload.barge_in_ms`, then run through `sanitizeLatencyMetadata`.

**Explicitly excluded (NEVER permitted):** transcript text (`text`, `delta`, `full_text`, `interimTranscript`), audio bytes/base64, OTP codes, phone numbers, `structured_data`, `error.message`, `warning`, cookies, headers, API keys, URLs/query strings.

### 3.3 Canonical Event Catalog

| Category | Event Names | High-Freq Throttling |
|---|---|---|
| Session / WS (session ring) | `session.start_requested`, `session.created`, `session.create_failed`, `ws.connect_started`, `ws.open`, `ws.session_start_sent`, `ws.session_ready`, `ws.pong`, `ws.reconnect_scheduled`, `ws.protocol_error`, `ws.close`, `session.ended`, `session.error` | `ws.pong` updates active-epoch calibration + stores latest sample (ring-capped) |
| Capture / Input | `capture.start_requested`, `capture.ready`, `capture.first_frame_sent`, `capture.start_flush`, `capture.flush_completed`, `capture.input_end_sent`, `capture.cancelled`, `capture.ended` | Only **first** frame of a fresh capture turn emits `capture.first_frame_sent`; continuous frames increment `counters.uplinkFrames` (or session counter while idle) |
| VAD / STT | `vad.speech_start`, `vad.speech_end`, `stt.first_partial`, `stt.final` | First `transcript.partial` only; subsequent increment `counters.partialCount` |
| Agent / LLM | `turn.agent_result`, `llm.response_start`, `llm.first_token`, `llm.response_end` | First `llm.token` only; subsequent increment `counters.tokenCount` |
| TTS / Downlink | `tts.audio_start`, `tts.first_chunk_received`, `tts.audio_end`, `metrics.turn_waterfall` | First accepted non-empty `0x02` frame per generation only; subsequent increment `counters.audioChunks` & `counters.audioBytes` |
| Playback | `playback.first_audio_played`, `playback.stopped`, `playback.eos_noop`, `playback.mp3_finished`, `playback.ended` | Singleton per generation (duplicates flagged, first timestamp kept) |
| Interruption / Control | `user.stop_requested`, `response.interrupted`, `turn.superseded`, `audio.truncated`, `audio.error` | Recorded once per occurrence within per-turn cap |
| REST OTP | `otp.request_started`, `otp.response_received`, `otp.request_failed`, `otp.audio_play_started`, `otp.audio_play_skipped`, `otp.audio_ended`, `otp.audio_stopped` | Isolated `turnKind: "rest_otp"` |

### 3.4 Hardened Turn Correlation Algorithm (`M27-ARCH-H2`, `H4`, `M1`)

Indices inside `LatencyTracker`:
1. **`turnByKey: Map<string, TurnRecord>`** — Primary store keyed by local monotonic `turnKey` (`"t-001"`, `"t-002"`, ...). Preserved across reconnects (cleared on `startCall()` / `dispose()`).
2. **`turnKeyByServerTurnId: Map<string, string>`** — Maps `${connectionEpoch}:${turn_id}` → `turnKey`. Cleared on `onEpochChange`.
3. **`turnKeyByGeneration: Map<string, string>`** — Maps `${connectionEpoch}:${generation_id}` → `turnKey`. Cleared on `onEpochChange`.
4. **`activeCaptureTurnKey: string | null`** — At most one unbound pre-response capture turn while mic is capturing (cleared upon binding to a server turn, `capture.input_end_sent`, `capture.cancelled`, `capture.ended`, or `onEpochChange`).
5. **`pendingInputEndTurnKey: string | null`** — Holds the turn key transferred from `activeCaptureTurnKey` on `capture.input_end_sent` so VAD-disabled batch-STT push-to-talk turns (`session_manager.py:2570-2579`) stay unified when `transcript.final` arrives after EOS (`M27-ARCH-R2-M2`). Consumed by the next `vad.speech_start`, `vad.speech_end`, `transcript.partial`, or `transcript.final`; cleared on new `capture.start_requested`, `capture.cancelled`, `capture.ended`, `onEpochChange`, or eviction.
6. **`lastBoundSpeechTurnKey: string | null`** — Tracks the most recently bound speech turn that has not yet received `turn.agent_result` or `playback.first_audio_played` (cleared once either arrives, on `capture.cancelled`, `capture.ended`, `onEpochChange`, or eviction).
7. **`inFlightOtpTurnKey: string | null`** — Tracks the currently executing REST OTP HTTP request (`turnKind: "rest_otp"`).
8. **`playingOtpTurnKey: string | null`** — Tracks the currently playing REST OTP `AudioBufferSourceNode`, completely independent of `inFlightOtpTurnKey` (`M27-ARCH-H4`).

**Binding Rules:**
- **CRITICAL (`M27-ARCH-H2`):** **`vad.*` and `transcript.*` events MUST NEVER write `turnKeyByGeneration`!** Backend `session_manager.py:2446,2499` omit `generation_id` and default to `active_generation_id` via `send_control_event()` (`1160-1164`), while `2239,2624,2653` explicitly attach pre-handoff `stt_gen` (which can still equal Turn 1's cancelled generation during barge-in). `turnKeyByGeneration` is written **EXCLUSIVELY** by response-scoped events (`turn.agent_result`, `llm.*`, `tts.*`, and `metrics.turn_waterfall`).
- **Capture framing (`M27-ARCH-M1`, `M27-ARCH-R2-M2`):**
  - `capture.start_requested`: clears any stale `pendingInputEndTurnKey`, opens a fresh `activeCaptureTurnKey` (`turnKind: "speech"`).
  - `capture.ready`: reuses the existing unbound `activeCaptureTurnKey` opened by `capture.start_requested` (only opens one if `activeCaptureTurnKey === null`).
  - `capture.first_frame_sent`: attaches to `activeCaptureTurnKey` **only** if one is currently open and unbound (e.g., right after mic turns on). Once `activeCaptureTurnKey` is bound to a server turn (or cleared on `capture.input_end_sent`/`capture.cancelled`/`capture.ended`), continuous silence/echo frames while mic stays active only increment `sessionCounters.uplinkFrames` — they **never** open bogus empty turns.
  - `capture.start_flush` / `capture.flush_completed`: attach to `activeCaptureTurnKey` if open; else `lastBoundSpeechTurnKey` (if it has not yet received `turn.agent_result` or `playback.first_audio_played`); otherwise record in session ring (orphan flush, avoiding negative `clientPerceivedTtfaMs` when user mutes mid-playback).
  - `capture.input_end_sent`: attaches via the same lookup as `capture.start_flush`. If it attached to `activeCaptureTurnKey`, clear `activeCaptureTurnKey = null` and set `pendingInputEndTurnKey` to that turn key so stray frames cannot attach while post-EOS `transcript.final` still binds to the exact same turn!
- **VAD & STT (`M27-ARCH-M1`, `M27-ARCH-R2-M2`):**
  - Helper `consumeUnboundCaptureTurn()` checks `activeCaptureTurnKey`, else `pendingInputEndTurnKey`, clearing whichever pointer it consumes.
  - `vad.speech_start(env.turn_id)`: if `epochKey(turn_id)` exists → duplicate warning. Else if `consumeUnboundCaptureTurn()` returns a key → bind `turn_id` to it and set `lastBoundSpeechTurnKey`. Else → allocate new turn and set `lastBoundSpeechTurnKey` (handles overlapping barge-in Turn 2 while Turn 1 is still flushing!).
  - `vad.speech_end` / `transcript.partial` / `transcript.final`: look up `epochKey(env.turn_id)` first; **else if `consumeUnboundCaptureTurn()` returns a key → bind `turn_id` to it and set `lastBoundSpeechTurnKey`** (prevents split turns in VAD-disabled passthrough `session_manager.py:2570-2580`, suppressing `missing_speech_start` when `!capabilities?.vad_enabled`); else allocate new turn (with `missing_speech_start` warning if `capabilities?.vad_enabled === true`).
- **Response / Binary Downlink:**
  - `turn.agent_result` / `llm.*` / `tts.*` / `metrics.turn_waterfall`: look up by `epochKey(env.turn_id)` first, then `epochGenKey(env.generation_id)`, else allocate new turn; always register `epochGenKey(env.generation_id)` when `generation_id > 0` (unless already bound to a different turn — in which case log warning `gen_rebind_conflict` and keep first binding). Clear `lastBoundSpeechTurnKey` if it matches the turn receiving `turn.agent_result`.
  - Binary `0x02` (`tts.first_chunk_received`): look up `epochGenKey(frame.generationId)`; if missing (orphan binary frame arriving before any control event), allocate a new turn tagged `note: "orphan_binary_gen"` and register `epochGenKey(frame.generationId)`.
- **Interruptions / Superseded & Flush Reason Tracking (`M27-ARCH-R2-L2`, `R2-M1`, `R3-M1`):**
  - Maintain a per-generation map `_flushReasonByGen: Map<number, string>` (FIFO-capped at `32` entries; cleared **only** in `_clearPerEpochMaps()` — **NOT** pruned in `_evictPerGenMaps()`, because `minAccepted >= cancelledGen + 1` would delete the entry synchronously before the async worklet `flushed` callback runs!). Populate it only when `!flushResult.noop && this.player.playbackNode` (and on `result.implicitAdvanceFrom != null && this.player.playbackNode` in `_handleBinaryFrame`), and delete the key when consumed in `_handlePlaybackFlushed`.
  - **Pre-`cancelAndFlush` snapshots (`M27-ARCH-R2-M1`, `R3-L1`):** In `stopSpeaking()`, `_submitOtpAction()`, and `_handleControlEvent("response.interrupted")`, capture `wasPlayingRestOtp = this.player.isRestOtpPlaying` and `preMp3BufferGen = this.player.activeBufferSourceGen` **before** calling `const flushResult = this.player.cancelAndFlush(...)` (because `_stopActiveBufferSource()` zeroes `activeBufferSourceGen` synchronously!).
    - On `response.interrupted`: record `response.interrupted` **before** `flushResult.noop` return (`streamingSessionController.js:730`). Correlate strictly to **`payload.cancelled_generation_id`** (NOT envelope `generation_id`). Only transition turn `outcome` to `"interrupted"` if the turn is still **open** (never overwrite an already-`"completed"` turn on idle `auth.py:68` `otp_submitted` `force_fence`!).
    - If `!flushResult.noop` and `wasPlayingRestOtp && !this.player.isRestOtpPlaying`, close `playingOtpTurnKey` with `otp.audio_stopped` (reason from caller / `"response_interrupted"`).
    - If `!flushResult.noop` and `cancelledGen > 0 && preMp3BufferGen === cancelledGen && !this.player.playbackNode`, record synchronous `playback.stopped` (`source: "local_hook"`, `note: "mp3_buffer_stopped_sync"`).
  - `turn.superseded`: correlate strictly by **`payload.discarded_turn_id`** via `epochKey(discarded_turn_id)`.
- **Playback (`M27-ARCH-H4`, `R2-M1`, `R2-L2`, `R3-L2`):**
  - `playback.first_audio_played`: look up `epochGenKey(genId)` and clear `lastBoundSpeechTurnKey` if matching. Also check `playingOtpTurnKey && !this.player.isRestOtpPlaying` (covers `finalizeMp3Generation()` at `streamingAudioPlayer.js:776` stopping REST OTP outside `_handleBinaryFrame`), closing `playingOtpTurnKey` with `otp.audio_stopped(reason: "preempted_by_ws")`.
  - `playback.ended`, `playback.eos_noop` (after `hasActiveMp3ForGen` guard), `playback.mp3_finished` (`!isRestOtp`): look up `epochGenKey(genId)`. If `!isRestOtp && !played` and `playingOtpTurnKey && !this.player.isRestOtpPlaying` (double-fault where `finalizeMp3Generation()` stopped REST OTP at line `827` and `source.start()` threw at line `867`), close `playingOtpTurnKey` with `otp.audio_stopped(reason: "preempted_by_ws")`.
  - `playback.stopped` (`_handlePlaybackFlushed`): look up `epochGenKey(msg.cancelledGenerationId)`. Consume/delete `reason = _flushReasonByGen.get(msg.cancelledGenerationId)`; always record `metadata.ramp_completed = Boolean(msg.rampCompleted)`.
- **REST OTP (`M27-ARCH-H4`, `R2-M1`, `R3-L1`):**
  - `otp.request_started`: allocates new `turnKind: "rest_otp"` turn, sets `inFlightOtpTurnKey`.
  - `otp.response_received` / `otp.request_failed`: attaches to `inFlightOtpTurnKey`; `otp.request_failed` clears `inFlightOtpTurnKey` and marks `outcome: "failed"`.
  - When `!(turn.audio_base64 && !turn.tts_fallback)` (`streamingSessionController.js:598` `else` branch): finalize `inFlightOtpTurnKey` (`outcome: "fallback_text_only"` if `turn.tts_fallback` with `note: "text_only_fallback"`, else `"completed"`) and clear `inFlightOtpTurnKey`.
  - `playBase64Audio` returns `true` (`otp.audio_play_started`): if `playingOtpTurnKey` is still open/playing, close prior `playingOtpTurnKey` with `otp.audio_stopped` (`reason: "preempted_by_otp"`); then move `inFlightOtpTurnKey` → `playingOtpTurnKey` and clear `inFlightOtpTurnKey`.
  - `playBase64Audio` returns `false` (and `start_failed` didn't already clear `inFlightOtpTurnKey`): emit `otp.audio_play_skipped` (`reason: "player_returned_false"`) on `inFlightOtpTurnKey` and clear `inFlightOtpTurnKey`.
  - `_handleMp3Finished({ isRestOtp: true, played, reason })`: if `!played`, first check if `playingOtpTurnKey` is set and `!this.player.isRestOtpPlaying` (caused by `_stopActiveBufferSource()` at `streamingAudioPlayer.js:827` before `source2.start()` threw at `867`) — if so, close `playingOtpTurnKey` with `otp.audio_stopped(reason: "preempted_by_otp")` and clear it! Then emit `otp.audio_play_skipped` on `inFlightOtpTurnKey` (if set, clearing it) or `playingOtpTurnKey`. If `played`, emit `otp.audio_ended` strictly on `playingOtpTurnKey` and clear `playingOtpTurnKey`.
  - `stopSpeaking()` when `cancelledGen <= 0 && this.player.isRestOtpPlaying`: emit `otp.audio_stopped` (`reason: "user_stop"`) directly on `playingOtpTurnKey` and clear it **before** calling `stopActiveBufferSource()` and **before** `_finishGoodbyeDrain()` (NOT via `_handlePlaybackFlushed`).
  - `_handleBinaryFrame`: snapshot `wasPlayingRestOtp = this.player.isRestOtpPlaying` before `player.handleBinaryFrame(frame)`; if `wasPlayingRestOtp && !this.player.isRestOtpPlaying`, close `playingOtpTurnKey` with `otp.audio_stopped` (`reason: "preempted_by_ws"`).

**Singleton duplicate & stale-fence policy:** Re-emission of singleton milestones preserves the first timestamp, increments `turn.counters.duplicateEventCount`, and adds deduplicated warning `"duplicate_event:<eventName>"`. Events dropped by `_isStaleGen(genId)` increment `sessionCounters.staleEventsIgnored` only.

---

## 4. Clock Correctness & Safe Duration Computation

### 4.1 Four Explicit Clock Domains

| Domain Constant | Source | Subtract Within Same Domain? | Cross-Epoch Safe? |
|---|---|---|---|
| `frontend_monotonic` | `performance.now()` (injected `nowFn`) | Yes | Yes |
| `backend_monotonic` | `envelope.ts_ms` / binary `frame.tsMs` (`relative_ts_ms()`) | Yes (**ONLY** within identical `connectionEpoch`) | **NO** |
| `backend_reported` | Self-measured payload durations (`stt_ms`, `ttft_ms`, `ttfb_ms`, `cancel_propagation_ms`, etc.) | Used directly as scalar | N/A |
| `cross_domain_estimated` | Backend `ts_ms` mapped via current-epoch `pong` anchor | **Estimate only** (`measurementStatus: "estimated"`) | **NO** |

**Wall clock (`Date.now()`):** Display-only (`wallClockMs`); NEVER subtracted for duration math.

### 4.2 `uint32` Modular Arithmetic & `computeClockSafeDuration`

Constants: `UINT32_MOD = 0x100000000`, `UINT32_HALF = 0x80000000`.
Helper `signedMod32Delta(delta) = (((delta + UINT32_HALF) % UINT32_MOD) + UINT32_MOD) % UINT32_MOD - UINT32_HALF`.

`computeClockSafeDuration(startEvent, endEvent, domain)`:
1. Missing `startEvent` or `endEvent` → `{ durationMs: null, status: "unavailable", warning: null }`.
2. Domain mismatch (`startEvent.clockDomain` incompatible or unsupported `domain`) → `{ durationMs: null, status: "invalid", warning: "invalid_clock_domain" }`.
3. For `backend_monotonic`: `startEvent.connectionEpoch !== endEvent.connectionEpoch` → `{ durationMs: null, status: "invalid", warning: "cross_epoch_backend_clock" }`.
4. Non-finite or negative numeric timestamp → `{ durationMs: null, status: "invalid", warning: "invalid_timestamp" }`.
5. Compute `delta = endTs - startTs`.
   - For `backend_monotonic`, if `delta < -UINT32_HALF`, unwrap `delta += UINT32_MOD` and set `wrapped: true` (`note: "uint32_wrap_adjusted"`).
   - If `delta < 0`: **do NOT clamp to `0`** — return `{ durationMs: null, status: "invalid", warning: "negative_duration" }`.
   - Return `{ durationMs: round2(delta), status: "measured", warning: null, wrapped }`.

### 4.3 Heartbeat Offset Calibration (`M27-ARCH-H3`)

Inside `wsVoiceClient.js`:
- Clear `rttMs = null`, `serverOffsetMs = null`, `heartbeatEpoch = epoch`, `lastPongAtMs = null`, `anchorFeMs = null`, `anchorServerTsMs = null` in **all four places**: `_openSocket()`, `ws.onclose` (before scheduling reconnect), `detachForGoodbyeDrain()`, and `close()`.
- On `pong` (matching active `epoch` and `this.ws === ws`):
  - Validate `sentTs` and `serverTs` as finite non-negative integers `<= 0xFFFFFFFF`; if either is invalid, reset `this.rttMs = null`, `this.lastPongAtMs = null`, `this.serverOffsetMs = null`, `this.anchorFeMs = null`, `this.anchorServerTsMs = null` (do NOT retain stale RTT or offset!).
  - Compute `receivedAtMs = this.nowFn()`, `elapsed = Math.floor(receivedAtMs - this.connectPerfMs)`, `nowRelTs = Number.isFinite(elapsed) && elapsed >= 0 ? elapsed % UINT32_MOD : 0` (matches `relativeTsMs()` at `wsVoiceClient.js:82-86`).
  - Unwrap `let rawRtt = nowRelTs - sentTs; if (rawRtt < -UINT32_HALF) rawRtt += UINT32_MOD;`
  - Reject if `rawRtt < 0 || rawRtt > 60000` (outlier/corrupt pong): clear `this.rttMs = null`, `this.lastPongAtMs = null`, `this.serverOffsetMs = null`, `this.anchorFeMs = null`, `this.anchorServerTsMs = null` and return without emitting `onHeartbeatPong`.
  - Compute `anchorFeMs = receivedAtMs - rawRtt / 2`, `anchorServerTsMs = serverTs`, and `serverOffsetMs = signedMod32Delta(serverTs - (sentTs + rawRtt / 2))`.
  - Pass `{ epoch, rttMs: rawRtt, serverOffsetMs, anchorFeMs, anchorServerTsMs, receivedAtMs }` to `onHeartbeatPong`.
- **Mapping backend `ts_ms` (same `epoch`) → frontend clock:**
  `estimatedFeMs = anchorFeMs + signedMod32Delta(backendTsMs - anchorServerTsMs)`.
  Immune to `connectPerfMs` overwrites at `ws.onopen` (`wsVoiceClient.js:171`) AND `uint32` wraparound phase skew! Always tagged `clockDomain: "cross_domain_estimated"`, `measurementStatus: "estimated"`, uncertainty `±${round(rttMs / 2)}ms`. Returns `unavailable` (`no_heartbeat_sync_in_epoch`) when `anchorFeMs === null` or `calibration.epoch !== event.connectionEpoch`.

---

## 5. Waterfall Representation & Semantics

### 5.1 Stage Definitions & Per-Domain Anchors (`M27-ARCH-M4`)

Each clock domain uses its own independent anchor (zero cross-domain offset comparison):
- **`frontend_monotonic` anchor:** Turn start event (`capture.input_end_sent` > `vad.speech_end` arrival > first turn event `monotonicMs`; pre-anchor intervals such as `capture_utterance` receive **signed negative `startOffsetMs`** relative to anchor).
- **`backend_monotonic` anchor:** `vad.speech_end.ts_ms` > `transcript.final.ts_ms` > `turn.agent_result.ts_ms` > first backend event `ts_ms` on the turn's `connectionEpoch`. Compute offsets with `signedMod32Delta(ts - anchorTs)` so `uint32` wraparound never corrupts waterfall positioning (`M27-ARCH-R2-L3`).
- **`backend_reported` scalars:** `startOffsetMs: null`, `endOffsetMs: null` (never plotted on a numeric axis against a different domain, never included in numeric `overlapsWith[]`).
- **Numeric `overlapsWith[]`:** Computed strictly between interval stages sharing the **exact same** `clockDomain` (`frontend_monotonic` or `backend_monotonic`) when `A.startOffsetMs < B.endOffsetMs && B.startOffsetMs < A.endOffsetMs`. Semantic concurrency notes are stored separately in `concurrentWithHint[]` (UI badge only).

| Stage ID | Source | Domain | Status | Bottleneck Candidate? |
|---|---|---|---|---|
| `capture_utterance` | `capture.first_frame_sent → capture.input_end_sent` (or `vad.speech_end` arrival) | `frontend_monotonic` | `measured` / `derived` | No (user speech length) |
| `capture_flush_wait` | `capture.start_flush → capture.flush_completed` | `frontend_monotonic` | `measured` | **Yes** |
| `vad_utterance_span` | Direct diff `vad.speech_end.vad_endpoint_ms - vad.speech_start.vad_onset_ms` (same VAD clock; finite & non-negative check, NOT `computeClockSafeDuration`) | `backend_reported` | `derived` | No (user speech span) |
| `vad_speech_duration` / `vad_silence_hangover` | `vad.speech_end.payload.{speech_duration_ms, silence_duration_ms}` | `backend_reported` | `measured` | No (informational/config hangover) |
| `stt_first_partial` | `transcript.partial.payload.latency_ms` *(from STT WS connect!)* | `backend_reported` | `measured` | No (different anchor) |
| `stt_final` | `transcript.final.payload.stt_ms` | `backend_reported` | `measured` | **Yes** |
| `llm_route` | `metrics.turn_waterfall.stages_ms.llm_route_ms` | `backend_reported` | `unavailable` (unless emitted) | Yes (when present) |
| `db_agent` | `metrics.turn_waterfall.stages_ms.db_agent_ms` | `backend_reported` | `unavailable` (unless emitted) | Yes (when present) |
| `agent_processing` | `transcript.final.ts_ms → turn.agent_result.ts_ms` | `backend_monotonic` | `derived` | **Yes** |
| `llm_ttft` | `llm.response_end.payload.ttft_ms` (`llm_stream` only) | `backend_reported` | `measured` / `unavailable` | **Yes** |
| `llm_generation` | `llm.response_start.ts_ms → llm.response_end.ts_ms` | `backend_monotonic` | `measured` | No (composite streaming tail) |
| `sentence_buffer` | `metrics.turn_waterfall.stages_ms.sentence_buffer_ms` | `backend_reported` | `unavailable` (unless emitted) | Yes (when present) |
| `tts_ttfb` | `tts.audio_end.payload.ttfb_ms` *(includes chunk-0 pace wait)* | `backend_reported` | `measured` | **Yes** |
| `tts_synthesis` | `tts.audio_start.ts_ms → tts.audio_end.ts_ms` *(note: `chunks_sent === 0` tagged `fallback_after_start`)* | `backend_monotonic` | `measured` | No (composite streaming tail) |
| `frontend_audio_startup` | `tts.first_chunk_received → playback.first_audio_played` | `frontend_monotonic` | `measured` | **Yes** |
| `playback_render` | `playback.first_audio_played → playback.{ended,mp3_finished,stopped}` | `frontend_monotonic` | `measured` | No (AI speech length) |
| `barge_in_cancel_server` | `response.interrupted.payload.cancel_propagation_ms` | `backend_reported` | `measured` | No (interrupt metric) |
| `client_stop_to_flush` | `user.stop_requested → playback.stopped` | `frontend_monotonic` | `measured` | No (interrupt metric) |
| `interrupt_recv_to_flush` | `response.interrupted (arrival) → playback.stopped` | `frontend_monotonic` | `measured` | No (interrupt metric) |

**REST OTP stages (`turnKind: "rest_otp"`):** `otp_roundtrip` (**bottleneck candidate**), `otp_audio_startup` (**bottleneck candidate**), `otp_playback` (excluded).

**Bottleneck allowlist:** `BOTTLENECK_CANDIDATE_STAGE_IDS = new Set(["capture_flush_wait", "stt_final", "llm_route", "db_agent", "agent_processing", "llm_ttft", "sentence_buffer", "tts_ttfb", "frontend_audio_startup", "otp_roundtrip", "otp_audio_startup"])`. When both `llm_route`/`db_agent` are `measured`, exclude composite `agent_processing` to avoid double-counting. Always output `{ stageId, label, durationMs, clockDomain, measurementStatus }`.

### 5.2 Headline Turn Milestones

- **`clientPerceivedTtfaMs`**: `playback.first_audio_played` − anchor (`capture.input_end_sent` takes precedence over `vad.speech_end_received`; `anchorEvent` explicitly recorded).
- **`calibratedE2eAudibleTtfaMs`**: `playback.first_audio_played` − `estimatedFeMs(vad.speech_end.ts_ms)` (`cross_domain_estimated`, `±rttMs/2`, `unavailable` without active-epoch `pong`).
- **`serverE2eTtfaMs`**: `tts.audio_start.ts_ms − vad.speech_end.ts_ms` (`backend_monotonic`, `derived`; or `metrics.turn_waterfall.stages_ms.e2e_server_ttfa_ms` `backend_reported`, `measured`).
- **`firstTranscriptMs`**: `transcript.partial.payload.latency_ms` (`anchor: "stt_ws_connect"`) or `transcript.final.payload.stt_ms` (`anchor: "stt_finalize"`), explicitly labeled.
- **`firstTokenMs`**: `llm.response_end.payload.ttft_ms` (`unavailable` in deterministic mode).
- **`firstAudioReceivedMs`**: `tts.first_chunk_received` − anchor (`frontend_monotonic`, `measured`).
- **`frontendAudioStartupMs`**: `playback.first_audio_played − tts.first_chunk_received` (`frontend_monotonic`, `measured`). *(Single canonical name throughout docs & code.)*
- **`bargeInStopMs`**: `client_stop_to_flush` (manual stop) or `playback.stopped − estimatedFeMs(vad.speech_start.ts_ms)` (`cross_domain_estimated`, server barge-in). Distinct from `cancelPropagationMs`.
- **`totalMeasurableTurnMs`**: last turn event `monotonicMs` − first turn event `monotonicMs` (`frontend_monotonic`, `measured`).
- **`backendHandoffToLlmEndMs`** (`llm.response_end.payload.total_ms`) & **`backendHandoffToTtsEndMs`** (`tts.audio_end.payload.total_ms`).

### 5.3 Non-Normal Turn Outcomes (`M27-ARCH-M5`)
- **`interrupted`**: Open turn ended by `response.interrupted` or `user.stop_requested`. Already-`"completed"` turns remain `"completed"` (idle `otp_submitted` `force_fence` never flips them).
- **`superseded`**: Aborted by `turn.superseded(discarded_turn_id)`.
- **`fallback_text_only`**: `finish_reason === "fallback"` OR `chunks_sent === 0` OR `!capabilities?.tts_streaming`. Marks playback milestones `unavailable` (`text_only_fallback`).
- **`completed_truncated`**: Case B (`tts_fallback: true && finish_reason === "truncated" && chunks_sent > 0`) or truncated playback — preserves real partial playback timings! Subsequent `playback.ended` / `playback.mp3_finished` MUST **NOT** overwrite `outcome: "completed_truncated"` back to `"completed"` (`M27-ARCH-R2-L3`).
- **`failed`**: Non-recoverable `session.error`, `audio.error`, `otp.request_failed`, or `session.create_failed` (plus OTP `404` handler at `streamingSessionController.js:635-646`).
- **`incomplete`**: Open turn finalized on `onEpochChange` (reconnect), `endCall()`, `_finishGoodbyeDrain()` (NOT `_handleSessionEnded()`, so goodbye audio up to 12 s completes cleanly!), `_cleanupOnFatalClose()`, or `dispose()`.
- **`session.error` routing (`M27-ARCH-L1`, `M27-ARCH-R2-L1`):** Attach to a turn **ONLY** when `env.turn_id` matches an open turn (never via bare `epochGenKey(env.generation_id)` fallback without `env.turn_id`, because `_emit_error()` at `session_manager.py:1365-1374` stamps `active_generation_id` on unrelated uplink/session errors like `payload_too_large`). Otherwise store in session ring.

---

## 6. Bounded Memory, Privacy & Audio-Path Performance Safety

- **`MAX_TURNS_RETAINED = 20`**: Evict oldest **finalized** turn first (oldest open turn only if all 20 are open); remove evicted `turnKey` from `turnKeyByServerTurnId`, `turnKeyByGeneration`, `activeCaptureTurnKey`, `pendingInputEndTurnKey`, `lastBoundSpeechTurnKey`, `inFlightOtpTurnKey`, and `playingOtpTurnKey` (`M27-ARCH-L1`, `R2-L3`).
- **`MAX_EVENTS_PER_TURN = 64`** (`56` normal + `8` reserved terminal slots): Reserved terminal events = `{"playback.ended", "playback.stopped", "playback.mp3_finished", "playback.eos_noop", "response.interrupted", "turn.superseded", "llm.response_end", "tts.audio_end", "session.error", "audio.error", "capture.cancelled", "capture.ended", "otp.audio_ended", "otp.audio_stopped", "otp.request_failed", "otp.audio_play_skipped"}`.
- **`MAX_SESSION_EVENTS = 64`**: FIFO ring buffer.
- **`MAX_WARNINGS_PER_TURN = 32`**: Deduplicated via `Set` (`turn.warnings`).
- **StrictMode lifecycle (`M27-ARCH-L2`):** `latencyTracker.dispose()` clears buffers/maps; `resetForMount()` in `StreamingSessionController` re-arms `latencyTracker` (never permanently latched `disposed = true`).
- **Call setup ordering:** `startCall()` invokes `latencyTracker.resetForNewCall()` **before** `wsClient.close(...)` and `player.unlockOnUserGesture()` so synchronous `audio.error` events aren't wiped.
- **Hot-path isolation:** Zero React `_patchState()` calls on per-frame audio, per-token LLM, `capture.first_frame_sent`, `tts.first_chunk_received`, `llm.first_token`, or `ws.pong`. Publish `latencySnapshot` only at coarse existing milestone state patches (avoiding redundant `_patchState` on noop `response.interrupted`, non-active `turn.superseded`, or guarded `_handlePlaybackFlushed` where UI state doesn't change).
- **CSS & `TC-UI16`:** `<LatencyWaterfallPanel />` spans full width (`grid-column: 1 / -1` inside `.vc-main` 2-column grid in `App.css:116-126`), collapsed by default, zero chart libraries. Zero forbidden `TC-UI16` substrings anywhere in code **or comments** (`qaAudit.test.js:87`).

---

## 7. Planned Module Map & Compatibility Guarantees

### 7.1 New Files (Non-Protected)
1. `frontend/src/observability/latencySchema.js`
2. `frontend/src/observability/latencyTracker.js`
3. `frontend/src/observability/latencyWaterfall.js`
4. `frontend/src/components/LatencyWaterfallPanel.jsx`
5. `frontend/src/observability/latencyWaterfall.test.js`

### 7.2 Modified Files (Non-Protected Only)
1. `frontend/src/streaming/wsVoiceClient.js` — Reset calibration in `_openSocket()`, `ws.onclose`, `detachForGoodbyeDrain()`, and `close()`; modular `uint32` RTT/offset unwrap & outlier guard; add optional callbacks `onHeartbeatPong`, `onSocketOpen`, `onSessionStartSent`, `onReconnectScheduled`, and `onTransientClose` (`M27-ARCH-M2`, `H3`).
2. `frontend/src/streaming/streamingSessionController.js` — Forward `epoch` and `meta` from `wsVoiceClient` callbacks (`lines 120-124`), integrate `LatencyTracker` cleanly per §3.4/§5.3/§6, keep `lastLatency` unchanged, expose `latencyTracker` via `getDiagnostics()`, publish `latencySnapshot` on coarse milestones only.
3. `frontend/src/hooks/useStreamingVoice.js` — Exposes `latencySnapshot` automatically via `...state`.
4. `frontend/src/components/StreamingApp.jsx` — Render collapsed-by-default `<LatencyWaterfallPanel snapshot={latencySnapshot} />`.
5. `frontend/src/App.css` — Add compact `.vc-waterfall-*` styles with `grid-column: 1 / -1` reusing `tokens.css` variables.

---

## 8. Independent Architecture Review History

- **Reviewer Model Disclosure:** Claude Opus and Claude Sonnet are **unavailable** as selectable subagent models in this environment and were **NOT used**. Independent reviews used fresh, strictly read-only `research` subagents running **`Model="pro"`**.

| Round | Subagent Conversation ID | Role | Model | Verdict | Counts (`C/H/M/L`) | Notes |
|---|---|---|---|---|---|---|
| **Round 1** | `c40ec063902de689fb20fb24299c508d` | Independent M27 Architecture Reviewer | `pro` | `ACTION REQUIRED` | `0 / 4 / 5 / 2` | Caught `vad_onset_ms`/`vad_endpoint_ms` cumulative timestamp bug (`H1`), pre-handoff `stt_gen` barge-in correlation bug (`H2`), `connectPerfMs`/wraparound/stale calibration (`H3`), REST OTP/MP3 callback gaps (`H4`), VAD-disabled split turns (`M1`), missing WS callbacks (`M2`), string allowlist/flattening (`M3`), bottleneck/overlap spec (`M4`), Case B/idle interrupt/goodbye edges (`M5`), eviction/slots (`L1`), minor polish (`L2`). Remediated in Rev 2 (`9/11` closed in Round 2). |
| **Round 2** | `d12d16b28dc6d730d9e7c70778c998c0` | Independent M27 Architecture Re-Reviewer | `pro` | `ACTION REQUIRED` | `0 / 0 / 2 / 3` | Verified `H1`, `H2`, `H3`, `M2`, `M3`, `M4`, `M5`, `L1`, `L2` **`CLOSED`**; reported `M27-ARCH-R2-M1` (OTP `start_failed`/no-audio/pre-`cancelAndFlush` snapshot/goodbye ordering), `M27-ARCH-R2-M2` (`pendingInputEndTurnKey` for VAD-disabled push-to-talk), `R2-L1` (`session.error` turn routing), `R2-L2` (`_flushReasonByGen`), and `R2-L3` (8 citation/edge polish items). All remediated in Rev 3 above. |
| **Round 3** | `7def43822d7c6129a497ebe460bf8a9b` | Independent M27 Architecture Final Verifier | `pro` | `ACTION REQUIRED` | `0 / 0 / 1 / 3` | Verified `M27-ARCH-R2-M1`, `R2-M2`, `R2-L1`, and all 8 `R2-L3` items **`CLOSED`**; caught `M27-ARCH-R3-M1` (`_evictPerGenMaps()` would synchronously delete `_flushReasonByGen` before async worklet `flushed`) plus 3 Low polish items (`R3-L1`–`L3`). All remediated in Rev 4 above. |
| **Round 4** | `7ee14bb590843c8e0c082c381735182e` | Independent M27 Architecture Round 4 Verifier | `pro` | **`PASS`** | **`0 / 0 / 0 / 0`** | Confirmed `M27-ARCH-R3-M1` and `R3-L1`–`L3` **`CLOSED`** with zero new contradictions. Approved for Phase 3–4 implementation. |
