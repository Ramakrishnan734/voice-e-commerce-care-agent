# Milestone 24 — Streaming TTS Architecture, Design, Gate 2 Implementation & Gate 4 Verification Record

**Status:** Gate 4 Remediated & Locally Verified *(7 Local Conventional Commits — Push Not Authorized; Zero Live Provider Calls)*
**Date:** `2026-12-25`
**Published Baseline:** `main` @ `8f9a4a0f272d11b39491a9bb242489c0b2be5db6` (`HEAD == origin/main`)
**VoiceCare v2 Progress:** `7 / 18` implemented (`38.89%`; M24 locally committed pending explicit push approval)

---

## 1. Executive Summary

Milestone 24 adds a **provider-independent, cancellation-safe streaming Text-to-Speech (TTS) pipeline** to VoiceCare v2's existing WebSocket protocol (`WS /api/v1/sessions/{session_id}/stream`). It converts both Tier 1 deterministic responses (`AgentOutput.customer_response`, `unclear_audio`, `goodbye`) and Tier 2 grounded LLM token streams (`GroqResponseStreamer`) into incremental binary audio downlink frames (`AUDIO_DOWNLINK`, `0x02`) without waiting for the entire response to finish generating.

**Key Architectural Recommendations (Post-Review Revision):**
1. **Opt-in fail-safe default & TTS-only support (`M24-H1`):** `STREAMING_TTS_ENABLED=false` (parsed strictly via `parse_strict_bool_switch()`), preserving M20–M23 text-only behavior and v1 REST `/voice` compatibility intact. `StreamingResponseCoordinator` makes `llm_provider: Optional[StreamingLLMProvider] = None` and is instantiated whenever `streaming_llm_enabled or streaming_tts_enabled`, so TTS-only mode works for Tier 1, `unclear_audio`, and `goodbye` turns without falsely advertising `tts_streaming: true` when no coordinator is active.
2. **Primary M24 provider adapter:** `ElevenLabsStreamingTTSProvider` using ElevenLabs' bidirectional WebSocket endpoint (`wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input`, `wss://` scheme enforced, strict `tts_voice_id` allowlist regex `^[A-Za-z0-9_-]{1,64}$` per `M24-H2`) with configurable `pcm_24000` / `pcm_16000` / `mp3_44100_128` output (reusing existing `ELEVENLABS_*` config fields; `pcm_8000` excluded until verified), paired with deterministic zero-network `MockStreamingTTSProvider`. `SarvamBulbulTTSProvider` (`bulbul:v4-flash`) and `SmallestLightningTTSProvider` (`lightning_v3.1_pro`) are deferred to **M28** behind the identical `StreamingTTSProvider` ABC and `TTSProviderRouter`.
3. **Zero protocol-version bump (v2.0 additive):** Reuses existing binary `AUDIO_DOWNLINK` (`0x02`, 16-byte `!BBBBIII` big-endian header, `FLAG_FIRST_AUDIO_CHUNK=0x04`, 0-byte terminal `FLAG_EOS=0x01`) and existing `tts.audio_end` / `response.interrupted` control envelopes. Adds only `tts.audio_start` and optional `tts.alignment`, plus additive fields on `session.ready` and `session.config`. Codec strings are standardized lowercase (`"pcm_s16le_24k"`, `"pcm_s16le_16k"`, `"pcm_s16le_8k"`, `"mp3"`).
4. **Zero new Python or npm runtime dependencies:** `websockets==17.4` and `httpx==0.29.0` are already installed in `backend/.venv`. Frontend files remain completely untouched in M24.
5. **Cooperative downlink pacing with control headroom (`M24-H3`, `M24-M4`):** Closes the M20/M23 drop gap in `BoundedDownlinkQueue.enqueue()` (`lifecycle.py:220-222`) via `wait_for_space()` / `enqueue_paced()` using a reserved control-frame headroom watermark (`audio_high_watermark = max(1, maxsize - 16)`) so unfenced `pong` / `llm.response_end` / `tts.audio_end` / `response.interrupted` frames never evict live chunk 0 (`FLAG_FIRST_AUDIO_CHUNK`).
6. **Child `tts_token` + fast `response.interrupted` (`M24-H4`, `M24-H5`, `M24-H6`, `M24-H7`):** Child `tts_token` linked to parent turn `token` lets Case B mid-stream LLM fallback purge queued hallucinated `0x02` audio without cancelling `llm.response_end` / `tts.audio_end`. `cancel_active_response()` emits `response.interrupted` synchronously *before* awaiting remote WS close cleanups. All detach sites enqueue into `_pending_response_cleanup_tokens`, and `cleanup()` uses bounded `_wait_task_bounded()` rather than `anyio.CancelScope(shield=True)`.
7. **Hard scope separation:**
   - **M24 (this milestone):** Backend `StreamingTTSProvider` ABC, `SentenceClauseBuffer`, `PCM16AudioFramer`, `TTSProviderRouter`, `ElevenLabsStreamingTTSProvider`, `MockStreamingTTSProvider`, coordinator/session wiring, cooperative backpressure, L6/L7/L8/L11-d fixes, and offline mocked tests.
   - **M25:** Full-duplex VAD-triggered barge-in during AI playback and `[interrupted]` Redis history patching.
   - **M26:** Browser `AudioWorklet` capture and Web Audio streaming playback queue (`useStreamingAudioPlayer.js`).
   - **M27:** Live latency waterfall instrumentation UI.
   - **M28:** Multi-provider TTS adapter matrix (`SarvamBulbulTTSProvider`, `SmallestLightningTTSProvider`).

---

## 2. Verified M23 Baseline

Verified read-only on `2026-12-24` before authoring this design:

| Check | Observed Value |
|---|---|
| Repository path | `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` |
| GitHub origin | `https://github.com/Ramakrishnan734/voice-e-commerce-care-agent` |
| Branch | `main` |
| `HEAD == origin/main` | `8f9a4a0f272d11b39491a9bb242489c0b2be5db6` |
| Pre-design working tree | Clean (zero modified or untracked files) |
| M23 commit range | `dadb4cc896767eb0b30dd389906f33d78e40e363..8f9a4a0f272d11b39491a9bb242489c0b2be5db6` (`6` linear commits, `27` unique files, `+4950 / -51`) |
| Installed async HTTP/WS libs | `websockets: 17.4` (`connect()` exposes `additional_headers` and defaults `max_size=1048576`), `httpx: 0.29.0` |
| Backend test baseline (per M23 publication) | `315 passed, 5 skipped` (`ENABLE_LIVE_PROVIDER_TESTS=false`) |
| Frontend test baseline (per M23 publication) | `24 passed (24)` |
| M24 / M25 code present | None (`backend/app/services/streaming/tts/` does not exist; `session_manager.py:1030-1031` reports `tts_provider: "none"`, `tts_streaming: false`) |

### M23 Six-Commit Chain
1. `20f4d010b238c50534d5e13e5f886d1da8759e0a` — `feat(streaming): add grounded LLM streaming contracts and configuration` (`9` files)
2. `2545c27bdfd5253f289546314a99280da22bd843` — `feat(streaming): add grounded response context and safety policies` (`2` files)
3. `a87c39686547b140bde2dce3c818e1c75ec0d75f` — `feat(streaming): implement Groq SSE response streamer` (`3` files)
4. `e76e366f1a52649a9ffa35ee574ac250512be54b` — `feat(streaming): add shielded turn commit and response orchestration` (`4` files)
5. `f022acd41942b69ade6d5bddecd4e7615a7530cc` — `feat(streaming): integrate grounded LLM streaming into WebSocket sessions` (`7` files)
6. `8f9a4a0f272d11b39491a9bb242489c0b2be5db6` — `docs(streaming): document M23 grounded LLM streaming implementation` (`2` files)

---

## 3. Existing Architecture & Source References

Every reference below was verified directly against the repository at `8f9a4a0f272d11b39491a9bb242489c0b2be5db6`:

| File | Key Symbols & Exact Lines | Role & M24 Disposition |
|---|---|---|
| `docs/STREAMING_PROTOCOL.md` | §2.1–2.4 (binary `!BBBBIII` 16-byte BE header), §2.3 (`L89-92` uppercase codec labels), §3.2–3.3 (JSON envelopes), §4.2 (`L231` `SPEAKING -> LISTENING`), §6 (4-layer cancel), §7 (3-phase lock split) | Normative v2.0 contract; **preserve unchanged** in Gate 1; additively update codec casing (`M24-L2`), `tts.audio_start`, `tts.alignment`, and temporary M24 `SPEAKING -> LISTENING` note (`M24-M1`) during M24 Gate 2 |
| `backend/app/services/streaming/protocol.py` | `MAX_BINARY_PAYLOAD_BYTES = 65_536` (`L19`), `MAX_JSON_MESSAGE_BYTES = 32_768` (`L20`), `FRAME_DOWNLINK = 0x02` (`L23`), `CODEC_PCM_S16LE_16K = 0x01`, `CODEC_PCM_S16LE_24K = 0x02`, `CODEC_MP3 = 0x03`, `CODEC_PCM_S16LE_8K = 0x04` (`L26-29`), `FLAG_EOS = 0x01`, `FLAG_FIRST_AUDIO_CHUNK = 0x04` (`L35-37`), `pack_binary_frame()` (`L140-177`), `GenerationFence` (`L269-286`), `build_json_envelope()` (`L339-365`) | **Reuse unchanged**; binary audio downlink framing & validation already implemented |
| `backend/app/services/streaming/lifecycle.py` | `StreamLifecycleState` (`L17-27`), `TurnCancellationToken` (`L30-93`), `DownlinkItem` (`L95-102`, `cancel_token` already exists at `L102`), `BoundedDownlinkQueue` (`L167-260`), `enqueue()` (`L187-226`, control-eviction `L208-215`, drop-on-full `L220-222`), `purge_stale()` (`L238-253`), `ActiveStreamRegistry` (`L319-412`) | **Extend** `BoundedDownlinkQueue` with `_has_space` event, `audio_high_watermark`, and `wait_for_space()` / `enqueue_paced()`; add optional linked child-token support on `TurnCancellationToken` |
| `backend/app/services/streaming/session_manager.py` | `begin_goodbye_drain()` (`L235-238`), `_dispatch_response_handoff()` (`L248-308`, double fence advance `L263,294`), `_run_response_turn()` (`L310-354`, `PROCESSING`-only reset `L353`), `request_close()` (`L388-417`, active_token detach `L405-408`), `cancel_active_response()` (`L419-512`, `run_cleanups()` before `response.interrupted` `L472-496`), `send_control_event()` (`L514-554`, `seq` pre-inc `L537`), `send_audio_chunk()` (`L556-584`, missing `cancel_token` on `DownlinkItem` `L578-581`, clears `_downlink_idle` `L582-583`), `response.cancel` stale check (`L783-786`), `metrics.playback_ack` (`L802-823`), `session.end` (`L838-859`, active_token detach `L844-847`), `_handle_session_start()` (`L939-1055`, hardcoded `tts_provider: "none"`, `tts_streaming: False` `L1030-1031`), `_handle_session_config()` (`L1057-1136`), `_downlink_sender_loop()` (`L1154-1188`, pre-wire checks `L1161-1168`, `downlink_send_error` `L1176`), `idle_timeout` (`L1645`), `drain_downlink()` (`L1655-1662`), `cleanup()` (`L1664-1731`, `active_token` `L1672-1675`, `anyio.CancelScope(shield=True)` `L1693-1697`), `StreamingSessionManager` (`L1734-1879`) | **Extend** with `tts_router`, `tts_provider`/`tts_voice_id`/`tts_codec` config + strict `tts_voice_id` validation, `_tts_session_active` flag, `send_audio_chunk_paced()` (with `cancel_token`), L6 `_pending_response_cleanup_tokens` across ALL detach sites, L7 single-advance fence, fast `response.interrupted` ordering, goodbye lockout split, `SPEAKING -> LISTENING` cleanup |
| `backend/app/services/streaming/llm/coordinator.py` | `StreamingResponseCoordinator` (`L32-439`), `llm_provider` required (`L39`), `is_llm_streaming_ready` (`L52-54`), `model_name` (`L56-58`), `handle_transcript_handoff()` (`L66-439`), `unclear_audio` (`L86-132`), deterministic branch (`L246-281`), Tier 2 stream loop (`L283-439`) | **Extend** with `llm_provider: Optional[StreamingLLMProvider] = None` (`M24-H1`), `tts_router`, `SentenceClauseBuffer`, `PCM16AudioFramer`, child `tts_token`, dual-task feeder/receiver with `tts_stopped_event` + `TTS_BUFFER_MAX_DELAY_MS` timer, Case A/B fallback, `tts.audio_start`/`tts.alignment`/`tts.audio_end` |
| `backend/app/services/streaming/llm/groq_streamer.py` | `_cleanup_tasks` (`L215, 479-488`), `first_token_seen` (`L435-437`), cleanup unwind timeout (`L443`), `_wait_task_bounded()`, `_retrieve_task_exception()`, `_await_or_cancel()`, `GroqResponseStreamer` | **Reuse** shielded bounded unwind & provider-level `_cleanup_tasks` pattern for ElevenLabs WS connect/close; fix **L8** using shared helper from `grounding.py` |
| `backend/app/services/streaming/llm/grounding.py` | `_strip_control_chars`, `_THINK_OPEN_TAG`, `_THINK_CLOSE_TAG`, `_trailing_tag_prefix_len`, `StreamOutputSanitizer` (`L470-572`) | **Reuse** lightweight `<think>` / control-char detector helper for **L8** fix in `groq_streamer.py` |
| `backend/app/services/streaming/stt/providers/sarvam.py` | `SarvamSaarasStreamingSession` (`L93-736`), `SarvamSaarasStreamingProvider` (`L739-813`) | Reference pattern for `websockets` connection, header-only auth, bounded `_event_queue`, sentinel shutdown, and `cancel_token.register_cleanup()` |
| `backend/app/services/tts/base.py` | `_BULLET_PREFIX_RE` (`L16`), `sanitize_text_for_tts()` (`L20-27`), `TTSService` ABC (`L30-37`) | **Preserve untouched** for v1 REST `/voice`; adapt markdown stripping safely for incremental streaming (apply bullet strip only at start-of-turn / after `\n`, per `M24-M8`) |
| `backend/app/services/tts/elevenlabs_tts.py` | `ElevenLabsTTSService` (`L16-153`), `create_tts_service()` (`L156-168`) | **Preserve untouched** for v1 REST `POST /api/v1/sessions/{id}/voice` |
| `backend/app/core/config.py` | `Settings` (`L20-359`), `elevenlabs_*` (`L93-97`), `streaming_llm_enabled` (`L142`), `enable_live_provider_tests` (`L153-158`), `validate_security_config()` (`L192-359`) | **Extend** with `STREAMING_TTS_ENABLED=false` and validated `TTS_*` settings; validate `elevenlabs_voice_id` regex; apply `parse_strict_bool_switch()` to `STREAMING_TTS_ENABLED`, `STREAMING_LLM_ENABLED`, and `TTS_EMIT_ALIGNMENT` |
| `backend/app/core/logging.py` | `_SENSITIVE_KEY_NAMES` (`L17-44`) | **Extend** additively with `"xi-api-key"`, `"xi_api_key"`, `"api-subscription-key"` (`M24-L4`) |
| `backend/app/core/live_provider_gate.py` | `_PLACEHOLDER_API_KEYS` (`L9-18`), `parse_strict_bool_switch()` (`L30-49`), `evaluate_live_provider_gate()` (`L62-103`), `require_live_provider()` (`L106-121`) | **Reuse unchanged** for all TTS live smoke tests |
| `backend/app/services/session_store.py` | `get_session()` (`L120-129`, `model_validate_json` outside `try/except` `L129`), `save_session_cas()` (`L150-194`) | **Preserve unchanged** in M24 (L11-c tracked for M32) |
| `backend/app/main.py` | `create_app()` (`L48-247`), lifespan wiring (`L115-178`), shutdown (`L190-210`) | **Extend** lifespan to instantiate `ElevenLabsStreamingTTSProvider` + `TTSProviderRouter` when `streaming_tts_enabled=True`, instantiate `StreamingResponseCoordinator` when `streaming_llm_enabled or streaming_tts_enabled` (`M24-H1`), and close `tts_provider` in isolated `try/except` |
| `backend/app/api/routes/ws_voice.py` | `voice_stream_websocket()` (`L38-110`) | **Preserve unchanged** |
| `frontend/src/App.jsx` | `playResponse()` (`L215-253`), `startAudioAnalysis()` (`L175-213`), `handleMicClick()` (`L418-476`) | **Preserve untouched** in M24 (**M26** owns streaming playback) |
| `frontend/src/hooks/useVoiceRecorder.js` | `useVoiceRecorder()` (`L13-119`) | **Preserve untouched** in M24 (**M26** owns `AudioWorklet`) |
| `frontend/src/api/voiceApi.js` | `base64ToAudioUrl()` (`L116-121`) | **Preserve untouched** in M24 |
| `frontend/package.json` | React `^18.3.1`, Vite `^5.4.11`, Vitest `^2.1.8` | **Preserve untouched** in M24 |

### Preserved Untouched Components
- All 4 stateless business sub-agents (`AuthAgent`, `OrderAgent`, `ComplaintAgent`, `RefundAgent`) and PostgreSQL repositories.
- Typed-only HMAC OTP endpoints (`POST /auth/otp/verify`, `POST /auth/otp/resend`, dev-only `GET /dev/otp/{id}`).
- Legacy v1 REST voice endpoint `POST /api/v1/sessions/{id}/voice` and `VoiceTurnResponse`.
- M19/M20 binary frame format, M21 STT router/providers, M22 Silero VAD ONNX engine, M23 Tier 1/2 grounding policy and split-lock CAS commit.

---

## 4. M24 Functional & Non-Functional Requirements

### Target End-to-End Flow (`M24-M8`)

```mermaid
flowchart LR
    U["Customer Audio\n(0x01 PCM16)"] --> VAD["M22 Silero VAD\n& Endpointing"]
    VAD --> STT["M21 STT Router\n(Sarvam / Groq)"]
    STT --> ORCH["M23 Split-Lock\nOrchestrator & Agents"]
    ORCH -->|"Tier 1 verbatim\nor Tier 2 SSE"| LLM["M23 Response Stream\n(GroqResponseStreamer)"]
    LLM --> SAN["M23 StreamOutputSanitizer\n(Control/think/mutation guard)"]
    SAN --> BUF["M24 SentenceClauseBuffer\n(Unicode/Tanglish-safe)"]
    BUF --> TTS["M24 TTS Router\n(ElevenLabs WS / Mock)"]
    TTS --> FR["M24 PCM16AudioFramer\n(Even-aligned, <=64 KiB)"]
    FR --> WS["WS Downlink\n(0x02 Binary + tts.audio_start/end)"]
    WS --> BR["M26 Browser Player\n(Future Milestone)"]
```

### Functional Requirements
- **FR-1 (Incremental Synthesis):** Start streaming audio to the WebSocket downlink as soon as the first sanitized clause/sentence is ready from Tier 2 `StreamOutputSanitizer` (or immediately for Tier 1 deterministic `customer_response`) — never wait for the complete LLM response before sending text to TTS.
- **FR-2 (No Fake Streaming):** Emit `tts_streaming: true` in `session.ready` **only** when `response_coordinator is not None`, `STREAMING_TTS_ENABLED=true`, and a genuine streaming TTS adapter (`supports_streaming_output=True`) is configured. Report `tts_provider: "none", tts_streaming: false` otherwise.
- **FR-3 (Tier 1, TTS-Only & Tier 2 Parity):** Works identically when `STREAMING_TTS_ENABLED=true` with **either** `STREAMING_LLM_ENABLED=true` or `STREAMING_LLM_ENABLED=false` (`M24-H1`). Deterministic turns (Auth, OTP, mutations, `unclear_audio`, `goodbye`) send verbatim text directly to TTS (never paraphrased by an LLM).
- **FR-4 (Text/Audio Alignment):** Normalize provider alignment metadata into optional `tts.alignment` events only when `supports_alignment=True` and `TTS_EMIT_ALIGNMENT=true`.
- **FR-5 (Clean Completion vs Turn Cancellation vs Internal Abort):**
  - **Normal completion:** Emit `tts.audio_start` → `0x02` chunks (`FLAG_FIRST_AUDIO_CHUNK` on chunk 0) → 0-byte `FLAG_EOS` → exactly one `tts.audio_end(tts_fallback=false, finish_reason="completed")`.
  - **Turn-internal TTS failure/abort (incl. Case B LLM fallback or backpressure timeout):** Purge queued `0x02` frames via child `tts_token`, do **not** emit `response.interrupted`, and emit exactly one `tts.audio_end(tts_fallback=true, fallback_reason="...", finish_reason="fallback" | "truncated")`.
  - **External turn cancellation / supersession (`response.cancel`, OTP verify, `new_turn`, `session.end`, disconnect):** Emit `response.interrupted` (except on `session.end`/disconnect) and **never** emit `tts.audio_end`.
- **FR-6 (Session Isolation & Fencing):** One upstream TTS session per response turn (linked child `tts_token` under parent `TurnCancellationToken`), isolated buffers/carry bytes, zero cross-session state reuse, monotonic `generation_id` enforcement on every frame.
- **FR-7 (Mockability):** Full offline end-to-end tests via `MockStreamingTTSProvider` and mocked WebSocket transports — zero external calls required.
- **FR-8 (Future M25 Readiness):** Expose clean `cancel()` hook on `StreamingTTSSession`, `_tts_session_active` stage tracking (`"tts"` vs `"playback"`), and fast synchronous `response.interrupted` broadcast so M25 only wires VAD speech-onset during `SPEAKING` without redesigning TTS.

### Non-Functional Requirements
- **NFR-1 (Bounded Memory):** Every buffer/queue is strictly capped (`downlink_queue=128` items with control headroom watermark `112`; provider `_event_queue=64` items with `websockets` `max_size=262_144` / `256 KiB` cap; `clause_queue=16`; `SentenceClauseBuffer<=1,500 chars`; `PCM16AudioFramer` `<= 1 B` carry + chunk buffer up to `TTS_DOWNLINK_CHUNK_MS` = `9,600 B` max @ 24 kHz / 200 ms).
- **NFR-2 (Zero Event-Loop Blocking):** Pure async `websockets` I/O and O(n) small-string regex scanning.
- **NFR-3 (Graceful Degradation):** Any TTS error, timeout, or unconfigured credential falls back cleanly to text-only delivery (`tts.audio_end(tts_fallback=true)`) matching VoiceCare v1 behavior.
- **NFR-4 (Zero New Dependencies):** Uses existing `websockets==17.4` and `httpx==0.29.0`.

---

## 5. Streaming TTS Provider Comparison (Official Docs Verified Dec 2026)

> **Epistemic Hygiene Rule:** All vendor latency and pricing figures below are **officially documented vendor claims** (checked Dec 2026), **NOT** VoiceCare v2 measurements. Zero live provider calls were executed during Gate 1.

### 5.1 Detailed Comparison Matrix (All 18 Evaluation Dimensions)

| Dimension | ElevenLabs (`eleven_flash_v2_5` / `eleven_v4_turbo`) | Sarvam AI Bulbul (`bulbul:v4-flash` / `bulbul:v3`) | Smallest.ai Waves (`lightning_v3.1_pro`) | Secondary Ref: Cartesia / Deepgram |
|---|---|---|---|---|
| **1. Streaming API type** | HTTP chunked `/stream`, Single-context WS `/stream-input`, Multi-context WS `/multi-stream-input` | REST, HTTP streaming `POST /text-to-speech/stream`, WS `/text-to-speech/ws` | Sync HTTP, HTTP SSE `POST /waves/v1/tts/live`, WS `wss://api.smallest.ai/waves/v1/tts/live` | Cartesia Sonic WS; Deepgram Aura-2 WS (primarily EN/ES) |
| **2. True WS text-in / audio-out** | **Yes** (`wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input` and `/multi-stream-input`) | **Yes** (`wss://api.sarvam.ai/text-to-speech/ws?model=bulbul:v4-flash&send_completion_event=true`) | **Yes** (`wss://api.smallest.ai/waves/v1/tts/live` with `context_id` continuations) | Yes (not targeted for v2) |
| **3. Vendor-claimed TTFA (`M24-M9`)** | **`eleven_v4_turbo`:** `~100 ms` claim *(unmeasured locally)*. **`eleven_flash_v2_5` (default):** *exact vendor TTFA figure not re-verified from current snippet — treat as unmeasured pending live check.* | `< 250 ms` doc claim *(unmeasured locally)* | `~200 ms` @ 40 concurrent *(unmeasured locally)* | Unverified |
| **4. Output audio formats** | `mp3_*`, `pcm_16000`, `pcm_22050`, `pcm_24000`, `pcm_44100` (Pro+ tier), `ulaw_*`, `alaw_*` | `mp3`, `wav`, `aac`, `flac`, `linear16` (raw PCM), `mulaw`, `alaw`, `opus` | Raw PCM (`pcm_s16le`), WAV, etc. (confirm exact WS wire container per model card) | Raw PCM / mulaw |
| **5. Supported sample rates** | `16000`, `22050`, `24000`, `44100` (Pro+ required for `pcm_44100`); **`pcm_8000` unverified — excluded from M24 `supported_codecs`** (`M24-M3`) | WS: `8000`, `16000`, `22050` (default), `24000` Hz (`opus` fails at `22050`) | `8000`, `16000`, `24000`, `44100` Hz (`44.1 kHz` native) | Varies |
| **6. Chunking & flush behavior** | Client streams partial text; default server chunk schedule buffers unless tuned via `generation_config.chunk_length_schedule`, `flush: true`, `try_trigger_generation: true`, or `auto_mode=true` (full sentences only); `{"text": ""}` flushes/closes | Server buffers `min_buffer_size` (`30–200`, default `50` chars), splits `max_chunk_length` (`50–500`, default `150`), explicit `{"type": "flush"}` required | With `context_id`: server buffers until sentence boundary / `max_buffer_delay_ms` (`0–5000`, default `3000`); `continue: false` closes | Varies |
| **7. Text/audio alignment** | **Yes:** `alignment` & `normalizedAlignment` (`chars`, `char_start_times_ms`, `char_durations_ms`) when `sync_alignment=true` | **Not documented** on WS reference | **Partial:** `word_timestamps: true` (`status: "word_timestamp"`) on EN + HI base-queue voices only | Cartesia supports timestamps |
| **8. Voice configuration** | `voice_id` (existing `EXAVITQu4vr4xnSDxMaL` Sarah; validated `^[A-Za-z0-9_-]{1,64}$`), `model_id`, `voice_settings` (`stability`, `similarity_boost`, `speed`) | Required `language_code` (`ta-IN`, `en-IN`, etc.) + required `speaker` (`bulbul:v4-flash`: 200+ voices; `bulbul:v3`: 37 speakers; note SDK default `anushka` rejected) | `voice_id` + `model` (`lightning_v3.1_pro`) + `language` (`auto`, `en`, `hi`, `ta`, etc.) + `speed` (`0.5–2.0`) | Model-specific |
| **9. Session lifecycle & idle timeout** | Default `inactivity_timeout=20s` (max `180s`); single-context emits `{"audio": null, "isFinal": true}` & closes; multi-context supports `keepContextAlive` & `close_socket` | `config` must arrive first; `send_completion_event=true` query param emits `event_type: "final"`; **60 s idle close (code 408)**; send `{"type":"ping"}` (no reply) | **60 s default idle close** (`?timeout=1..180`); send `{"type":"ping"}` -> server replies `{"type":"pong"}` | Varies |
| **10. Cancellation support** | Single-context: **close WS** to stop. Multi-context: `close_context: true` per `context_id` | **NO server-side cancel message** — official docs instruct: stop player, **close WS**, open fresh WS for next turn | **Yes (buffered):** `cancel_request: true` clears buffered text without closing context; `context_close: true` tears down context; closing WS aborts all | Varies |
| **11. Retry, timeout & rate limits** | Plan-dependent concurrency limit; 429/401/403/422; no built-in idempotency | Upgrade rejects with HTTP 403/429; in-band JSON `error` (`422`, `400`, `408`, `500`); docs recommend exponential backoff on `1006`/`1011`, no retry on `4xxx` | 401 on bad auth; Standard plan concurrency/limits per dashboard; `complete` emitted per segment (never echoed `context_id`, no reply when closing empty buffer) | Varies |
| **12. Cost model & billing risks** | Per-character: Flash/Turbo/v4-Turbo `~$0.04 / 1K chars` (secondary comparison citing Flash/Turbo; verify on ElevenLabs Billing); Free plan `10K credits/mo`. Risk: paying for discarded post-barge-in audio | Per-character: starts at `₹20 / 10K chars` (`₹2 / 1K chars`, Sarvam Docs Dec 2026). Risk: `min_buffer_size` + no cancel msg wastes in-flight chars on barge-in | PAYG starts with `$1` free credits (exact per-1K-char rate **unverified** from public docs). Risk: unverified unit rate & billing on mid-context abandon | Higher / unverified |
| **13. API credentials** | `ELEVENLABS_API_KEY` (`xi-api-key` header on WS handshake; omit JSON `xi_api_key`; `single_use_token` for client-side only) | `SARVAM_API_KEY` (`Api-Subscription-Key` header or `Authorization: Bearer`; never query param) | `SMALLEST_API_KEY` (`Authorization: Bearer` header or short-lived access token) | Separate keys |
| **14. Mockability / testability** | High — clean JSON-in / JSON-with-base64-audio-out WS protocol (`ws_connect_factory` DI) | High — identical pattern to existing `SarvamSaarasStreamingSession` | Medium — continuation edge cases (`complete` per segment, missing `context_id` echo, silent empty close) require careful mock state machine | Medium |
| **15. Integration complexity** | **Low–Medium** (single-context WS `/stream-input` fits 1-token-per-response cleanly; config already exists) | **Medium** (must reconnect WS on every barge-in; base64 JSON chunks; explicit `speaker` + `language_code` matrix) | **Medium–High** (continuation correlation without echoed `context_id`, `complete` semantics, Tamil voice list unverified) | Medium |
| **16. Suitability for future barge-in** | **Good** (immediate WS close stops generation; multi-context upgrade option in M28/M31 eliminates reconnect latency) | **Moderate** (no server cancel; reconnect handshake adds setup cost on Turn `N+1` unless pre-warmed) | **Good** (`cancel_request: true` + `context_close: true`, though closing WS is still safer if audio is already in flight) | Good |
| **17. Indian-language / Tanglish fit** | Good English + 32 (`flash_v2_5`) / 90+ (`v4_turbo`) langs *(Tamil prosody unverified locally)* | **Strongest documented Indic fit:** 11 Indian langs incl. `ta-IN`, `en-IN`, `enable_preprocessing` | 31 langs (10 Indic; Tamil Pro voice availability unverified without `/get_voices`) | Weak Indic (Deepgram) |
| **18. Data privacy & retention** | `enable_logging=false` (zero retention) is **Enterprise-only**; default logs audio/text | Data retention terms require review in Sarvam Docs / dashboard before prod PII | Zero Data Retention listed under **Enterprise** section of docs | Enterprise-only |

### 5.2 Epistemic Evidence Classification

| Status Category | Items |
|---|---|
| **Officially Documented (Dec 2026)** | ElevenLabs `/stream-input`, `/multi-stream-input`, `/stream`, `sync_alignment`, `pcm_44100` Pro+ gate, `inactivity_timeout` `20s`/`180s`, `enable_logging=false` Enterprise-only; Sarvam `/text-to-speech/ws`, `bulbul:v4-flash`/`v3`, `min_buffer_size`, `flush`, `send_completion_event=true`, 60s code 408, no server-side cancel, `₹20/10K chars`; Smallest `/waves/v1/tts/live`, `lightning_v3.1_pro`, `context_id`, `cancel_request`, `context_close`, no echoed `context_id`, `complete` per segment, `word_timestamps` EN+HI only, 60s/180s ping/pong. |
| **Locally Verified in Repo** | `ElevenLabsTTSService` (`eleven_flash_v2_5`, `mp3_44100_128`, `EXAVITQu4vr4xnSDxMaL`) exists for v1 REST; `websockets==17.4` (`additional_headers` parameter and default `max_size=1048576` verified via `inspect.signature(websockets.connect)`) & `httpx==0.29.0` installed; `ELEVENLABS_API_KEY`, `SARVAM_API_KEY`, `SMALLEST_API_KEY` are **unset** in this VM (`docs/milestones/18-streaming-architecture-analysis.md` §2.3); `ENABLE_LIVE_PROVIDER_TESTS=false`. |
| **Design Assumptions** | ElevenLabs WS `xi-api-key` HTTP header is accepted during handshake (API ref shows `xi-api-key` header alongside optional JSON field); `pcm_16000` / `pcm_24000` emit raw little-endian signed 16-bit mono samples without WAV headers. |
| **Unknowns Requiring Future Live Testing** | (1) Whether ElevenLabs free/Starter tier permits `pcm_16000` and `pcm_24000` or enforces `mp3_44100_128`; (2) exact ElevenLabs `eleven_flash_v2_5` vs `eleven_v4_turbo` WS TTFA & multi-chunk prosody under `SentenceClauseBuffer` + `chunk_length_schedule`; (3) whether `eleven_flash_v2_5` accepts `language_code` + Tamil Unicode vs Tanglish; (4) exact Smallest.ai PAYG per-1K-char rate and Tamil voice IDs; (5) Sarvam Bulbul `ta-IN` code-mixed naturalness and exact reconnect latency on barge-in. |

### 5.3 Provider Selection Recommendation & ElevenLabs Wire Details (`M24-M3`)
- **M24 Primary Real Adapter:** **`ElevenLabsStreamingTTSProvider`** (`wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input`, default model `eleven_flash_v2_5` matching `Settings.elevenlabs_model_id`).
  - **URL derivation & auth:** Convert `https://` base URL to `wss://` (reject non-`wss://` schemes in production / non-mocked construction). Authenticate strictly via `additional_headers={"xi-api-key": api_key}` — **never** include `xi_api_key` in the JSON payload or URL query string.
  - **Query parameters:** `model_id`, `output_format` (`pcm_24000` | `pcm_16000` | `mp3_44100_128`), `inactivity_timeout=max(20, min(180, ceil(tts_stream_timeout_seconds) + 5))`, `sync_alignment="true"` only when `emit_alignment=True`.
  - **BOS & chunk schedule:** Immediately send BOS `{"text": " ", "voice_settings": {...}, "generation_config": {"chunk_length_schedule": [50, 90, 140, 200]}}` (tunable lower first threshold so ElevenLabs does not stall waiting for its default buffer after `SentenceClauseBuffer` emits a 24-char clause). On each clause send `{"text": clause + " ", "try_trigger_generation": true, "flush": is_first_clause_or_explicit_flush}`. On end-of-text send `{"text": ""}` to flush and close. *(Exact `chunk_length_schedule` behavior remains an implementation-stage live check once credentials are configured.)*
  - **Response handling:** Decode `base64.b64decode(msg["audio"], validate=True)` (`binascii.Error -> tts_protocol_error`); handle `{"audio": null, "isFinal": true}` (and camel/snake `is_final`) as clean `TTSSessionEndEvent`; map `websockets.exceptions.InvalidStatus` (`401`/`403 -> tts_auth_error`, `429 -> tts_rate_limited`, `5xx -> tts_upstream_error`); sanitize any in-band error message via `sanitize_log_text()` (log code/status only, never echoed text).
  - **Explicit `supported_codecs`:** `(CODEC_PCM_S16LE_24K, CODEC_PCM_S16LE_16K, CODEC_MP3)` — **`CODEC_PCM_S16LE_8K` is excluded** until officially verified.
- **M24 Test Adapter:** **`MockStreamingTTSProvider`** — deterministic zero-network adapter emitting synthetic PCM16/MP3 chunks, configurable delays, optional alignments, empty-audio mode, mid-stream errors, and cancellation verification.
- **Deferred to M28:** **`SarvamBulbulTTSProvider`** and **`SmallestLightningTTSProvider`**, plus optional ElevenLabs `/multi-stream-input` pooling in **M31**.

---

## 6. Proposed TTS Abstraction (`backend/app/services/streaming/tts/`)

Mirrors the proven M21 `backend/app/services/streaming/stt/` and M23 `backend/app/services/streaming/llm/` conventions:

```text
backend/app/services/streaming/tts/
├── __init__.py               # Public package exports
├── events.py                 # TTSErrorCode, TTSCapabilities, normalized event dataclasses
├── base.py                   # TTSSessionConfig, StreamingTTSSession ABC, StreamingTTSProvider ABC
├── clause_buffer.py          # SentenceClauseBuffer (incremental Unicode/Tanglish chunker)
├── audio_framer.py           # PCM16AudioFramer (even-byte carry + <=64 KiB chunking)
├── router.py                 # TTSProviderRouter, TTSRouteDecision (no silent fallback)
└── providers/
    ├── __init__.py
    ├── elevenlabs.py         # ElevenLabsStreamingTTSProvider & Session (/stream-input WS)
    └── mock.py               # MockStreamingTTSProvider & Session (deterministic offline)
```

### Key Contracts

- **`TTSCapabilities` (frozen dataclass):** `provider_name`, `model_name`, `supports_streaming_input`, `supports_streaming_output`, `supports_alignment`, `supports_server_cancel`, `supported_codecs: tuple[int, ...]`, `supported_sample_rates: tuple[int, ...]`, `max_chars_per_message`, `to_dict()` (emits zero credentials or tokenized URLs).
- **`TTSSessionConfig` (frozen dataclass):** `session_id`, `turn_id`, `response_id`, `generation_id`, `voice_id`, `language`, `codec` (default `CODEC_PCM_S16LE_24K`, overridden by `TTS_OUTPUT_CODEC`), `sample_rate`, `emit_alignment: bool = False`.
- **Normalized Event Union (`TTSStreamEvent`):**
  - `TTSSessionStartedEvent(provider, model, codec, sample_rate, voice_id)`
  - `TTSAudioChunkEvent(audio_bytes, codec, sample_rate, chunk_index, is_final_chunk=False)`
  - `TTSAlignmentEvent(chars, start_times_ms, durations_ms, offset_chars=0)`
  - `TTSSessionEndEvent(total_bytes, provider_chunks, finish_reason="completed")`
  - `TTSErrorEvent(code: TTSErrorCode, message, retryable, status_code=None)`
- **`StreamingTTSSession` (ABC):** `capabilities`, `is_closed`, `start()`, `send_text(text, *, flush=False)`, `finish_input()`, `events() -> AsyncIterator[TTSStreamEvent]`, `cancel()`, `close()`.
- **`StreamingTTSProvider` (ABC):** `capabilities`, `is_configured`, `create_session(config, *, cancel_token)`, `close()` (provider owns `_cleanup_tasks: set[asyncio.Task[Any]]` per `M24-M7`, drained boundedly in `close()`).
- **`TTSProviderRouter`:**
  - `resolve(*, requested_provider=None, requested_codec=None, requested_voice_id=None) -> TTSRouteDecision`
  - **Voice ID validation (`M24-H2`):** Strict regex `^[A-Za-z0-9_-]{1,64}$` (plus optional server allowlist if configured) enforced on both `Settings.elevenlabs_voice_id` and every client `session.start` / `session.config` override. Rejects invalid values atomically with `session.error(code="invalid_tts_voice_id", recoverable=True, retryable=False)`.
  - **No silent substitution:** Explicit unknown/unconfigured provider or unsupported codec emits `session.error` (recoverable, non-retryable) without mutating active config. Keyless startup (`requested_provider=None`) degrades cleanly to `tts_provider="none"`, `tts_streaming=False`.
  - **Turn-start snapshotting (`M24-L8`):** `StreamingResponseCoordinator` captures the session's resolved `TTSRouteDecision` at turn start so mid-turn `session.config` updates apply cleanly to Turn `N+1`.

---

## 7. Proposed Event & Protocol Contracts (v2.0 Additive — Zero Breaking Changes)

### Design Choice: Reuse Binary `0x02` & Existing `tts.audio_end`
- **No Base64 JSON `tts.audio_chunk`:** Raw audio MUST use v2.0 binary `AUDIO_DOWNLINK` (`0x02`, 16-byte `!BBBBIII` big-endian header) to avoid `~33%` Base64 overhead and JSON parse churn on every 40 ms frame (`docs/STREAMING_PROTOCOL.md` §2).
- **No redundant `tts.response_end` / `tts.cancelled`:** Reuses existing `tts.audio_end` and `response.interrupted`.
- **Standardized lowercase codec strings (`M24-L2`):** `"pcm_s16le_24k"`, `"pcm_s16le_16k"`, `"pcm_s16le_8k"`, `"mp3"` (matching `session.start.audio.encoding: "pcm_s16le"`; `STREAMING_PROTOCOL.md` §2.3 labels updated during M24 Gate 2).

### 7.1 Updated Client → Server & Handshake Fields (Additive)
- **`session.start` & `session.config`:** Optional `tts_provider`, `tts_voice_id` (regex-validated per `M24-H2`), `tts_codec` (`"pcm_s16le_24k" | "pcm_s16le_16k" | "pcm_s16le_8k" | "mp3"`). Validated atomically inside `_handle_session_config()` Steps A–D (`session_manager.py:1057-1136`).
- **`session.ready` (additive fields):** Retain `tts_provider` and `tts_streaming` (true iff `response_coordinator is not None` and streaming route active per `M24-H1`); add `tts_codec: str | null`, `tts_sample_rate: int | null`, `tts_voice_id: str | null`, `tts_alignment_supported: bool`.

### 7.2 Downlink TTS Events (Standard v2.0 envelope: `v=2, type, session_id, turn_id, response_id, generation_id, seq, ts_ms, payload`)

| Event / Frame | Wire Type | Priority / Fencing | Required `payload` Fields | Optional `payload` Fields | Semantics |
|---|---|---|---|---|---|
| **`tts.audio_start`** *(new)* | JSON Text | `fenced=False, cancel_token=tts_token` | `provider`, `model`, `codec`, `sample_rate`, `channels` (`1`), `voice_id` (`str \| null`), `alignment_enabled` (`bool`) | `source_mode` (`"llm_stream" \| "deterministic"`) | Emitted **once** immediately before chunk 0. **Check `start_ok` before emitting any `0x02`, `FLAG_EOS`, or `tts.audio_end`.** Omitted if provider emits 0 bytes or fails pre-audio. |
| **`AUDIO_DOWNLINK`** *(existing `0x02`)* | Binary (16-B header + raw bytes) | `generation_id=G` + `cancel_token=tts_token` | Header: `version=0x02, frame_type=0x02, codec, flags, generation_id=G, seq>=1, ts_ms`; raw payload `<= 65536 B` | `FLAG_FIRST_AUDIO_CHUNK` (`0x04`) on chunk 0; `FLAG_EOS` (`0x01`) on final 0-byte frame | `pcm_s16le_*` strictly even byte length. `seq` increments **only after space is confirmed**. Terminal 0-byte `FLAG_EOS` sent **only when `chunks_sent > 0`**. |
| **`tts.alignment`** *(new, optional)* | JSON Text | `fenced=True, cancel_token=tts_token` | `chars`, `start_times_ms`, `durations_ms`, `chunk_index` | `normalized` (`bool`), `offset_chars` (`int`) | Emitted **only** when `supports_alignment=True` & `TTS_EMIT_ALIGNMENT=true`. Equal-length non-negative int check; oversized frames (`> 32 KiB`) gracefully dropped (`M24-L3`). Note: pre-existing JSON `seq` pre-increment (`session_manager.py:537`) may leave harmless JSON `seq` gaps if dropped (`M24-L5`). |
| **`tts.audio_end`** *(existing)* | JSON Text | `fenced=False, cancel_token=parent_token` | `provider`, `codec` (`str \| null`), `total_bytes`, `chunks_sent`, `ttfb_ms` (`float \| null`), `total_ms`, `tts_fallback` (`bool`) | `fallback_reason`, `audio_duration_ms` (`float \| null`), `finish_reason` (`"completed" \| "fallback" \| "truncated"`) | Authoritative terminal marker for non-cancelled TTS attempt (including turn-internal abort / Case B fallback using parent `token` per `M24-H4`). `ttfb_ms` recorded **only after** chunk 0 enqueue succeeds. **Never emitted on external turn cancel/supersession.** |
| **`response.interrupted`** *(existing)* | JSON Text | `fenced=False` (unfenced authority) | `cancelled_generation_id`, `active_generation_id`, `reason`, `cancelled_at_stage` (`"llm" \| "tts" \| "playback" \| "idle"`), `purged_downlink_items`, `cancel_propagation_ms` | — | Broadcast **synchronously before** awaiting remote WS close cleanups (`M24-H5`). Precedence: `SPEAKING -> "playback"`, else `_tts_session_active -> "tts"`, else `PROCESSING -> "llm"`, else `"idle"` (`M24-M1`). |

### 7.3 Error Semantics
- **Configuration / routing errors** (`invalid_tts_provider`, `invalid_tts_voice_id`, `invalid_tts_codec`, `unsupported_tts_codec`) → `session.error(recoverable=true, retryable=false)`.
- **Per-turn runtime TTS errors** (connect timeout, 401/429/5xx, empty audio, mid-stream abort, backpressure timeout) → `tts.audio_end(tts_fallback=true, fallback_reason="<code>", finish_reason="fallback" | "truncated")`. If `chunks_sent == 0`, omit `tts.audio_start` and omit `FLAG_EOS` (`M24-M4`, `M24-M10`).

---

## 8. Text Chunking Strategy (`SentenceClauseBuffer`)

### 8.1 Incremental Normalization (`M24-M8`, `M24-L7`)
- Immediately enforce `TTS_MAX_TOTAL_CHARS` cap on incoming `feed(delta)` strings so one huge delta cannot transiently spike buffer memory (`M24-L7`).
- Strip ASCII control characters (`\x00-\x08`, `\x0b-\x1f`, `\x7f`) matching M23 `StreamOutputSanitizer`, and strip markdown tokens (`[*_\`#]+`).
- **Incremental bullet stripping fix (`M24-M8`):** Apply `^\s*[-•]\s+` **only** at start-of-turn (`_at_line_start=True`) or immediately after `\n` — never on mid-sentence chunks split before `"- "`.
- Collapse redundant spaces while preserving a trailing single space across token joins.
- Preserve Tamil Unicode block (`\u0B80–\u0BFF`, combining marks/pulli), `₹`, and order/ticket IDs (`ORD-1001`, `CMP-1002`, `REF-5001`).

### 8.2 Boundary Detection & Guards (`M24-M8`)
- **Sentence terminators (emit when `len >= min_sentence_chars`):** `.`, `?`, `!`, `।` (Devanagari danda), `…`, `\n`.
- **Non-splitting guards on `.`:** Decimal numbers (`\d+\.\d+`), abbreviations (`Mr.`, `Mrs.`, `Ms.`, `Dr.`, `Rs.`, `No.`, `St.`, `Ltd.`, `approx.`, `e.g.`, `i.e.`), and ellipsis (`...`). Wait for 1 lookahead character (whitespace/EOS) after `.` before splitting so `"12."` + `"50"` or `"Mr."` + `" Smith"` never splits mid-token.
- **Clause delimiters (emit when `len >= min_clause_chars`):** `,`, `;`, `:`, `—`, `–`, guarding numeric thousands separators (`1,299`).
- **Forced `max_clause_chars` split:** Split at the last whitespace boundary; if a single unbroken token (long URL/SKU/Tamil compound) has no whitespace, scan backward past any Unicode `Mn`/`Mc` combining mark (`unicodedata.category(ch) in ("Mn", "Mc")`) so a grapheme cluster is never severed.

### 8.3 Configurable Defaults (Initial Tuning Values — Unbenchmarked)
See the complete unified settings table in **§14.4** (`TTS_FIRST_CLAUSE_MIN_CHARS=24`, `TTS_SUBSEQUENT_CLAUSE_MIN_CHARS=48`, `TTS_MIN_SENTENCE_CHARS=12`, `TTS_MAX_CLAUSE_CHARS=180`, `TTS_BUFFER_MAX_DELAY_MS=400`, `TTS_MAX_TOTAL_CHARS=1500`).

### 8.4 No-Duplicate / No-Drop & Final Flush Invariant
- `feed(delta) -> list[str]` appends unseen normalized characters, advances the internal cursor strictly over emitted slices, and tracks `total_emitted_chars`.
- `flush_final() -> list[str]` emits any remaining non-whitespace text exactly once and clears the buffer; subsequent calls return `[]`.
- Truncation at `TTS_MAX_TOTAL_CHARS` cuts at the last word boundary and sets `finish_reason="truncated"` on `tts.audio_end`.

### 8.5 Two-Case Mid-Stream LLM Fallback Policy (`M24-H4`, `M24-M8`)
When `StreamOutputSanitizer` trips or Groq SSE errors mid-stream:
- **Known limitation noted (`M24-M8`):** Because `SentenceClauseBuffer` emits incremental clauses as sanitized tokens pass through, a timer flush can briefly speak an incomplete prefix (e.g., `"Your order ORD-1001 has been cancel"`) before the token completing `"cancelled"` trips the mutation guard. Case B stops audio immediately and purges queued chunks once tripped.
- **State flag:** `tts_audio_started` flips `True` as soon as `tts.audio_start` is enqueued (not just after chunk 0).
- **Case A — Pre-TTS-Start (`tts_audio_started == False`):** Clear `SentenceClauseBuffer` and `clause_queue`. **Any TTS session that already received `>= 1` `send_text()` call is irreversibly poisoned** (ElevenLabs `/stream-input` cannot retract sent text): cancel/close it immediately via its `tts_token` and open a fresh session for authoritative `result.response_text`.
- **Case B — Post-TTS-Start (`tts_audio_started == True`):** **NEVER splice `result.response_text` onto partial LLM audio.** Synchronously call `tts_token.cancel("llm_fallback_after_audio_start")`, call `downlink_queue.purge_stale(self.generation_fence)` (immediately drops all queued hallucinated `0x02` frames + `tts.alignment`!), close the upstream TTS WS, and emit `llm.response_end(full_text=result.response_text, fallback_used=True, fallback_reason=...)` + `tts.audio_end(tts_fallback=True, fallback_reason="llm_fallback_after_audio_start", finish_reason="truncated" if chunks_sent > 0 else "fallback")` on the parent `token`. Do **not** emit `response.interrupted`.

---

## 9. Audio Streaming & Buffering Design (`PCM16AudioFramer`)

- **PCM16 codecs (`0x01` 16 kHz, `0x02` 24 kHz, `0x04` 8 kHz):**
  - 1-byte odd-length carry buffer (`_carry: bytes`, `len in {0, 1}`). Odd trailing bytes prepend to the next chunk so `misaligned_pcm_payload` (`protocol.py:227-231`) never fires.
  - **First-chunk fast flush:** Emit chunk 0 (`FLAG_FIRST_AUDIO_CHUNK=0x04`) as soon as `>= 20 ms` is buffered (`960 B` @ 24 kHz, `640 B` @ 16 kHz, `320 B` @ 8 kHz) — or immediately on provider EOS if `< 20 ms` even bytes arrived.
  - **Steady-state framing:** `TTS_DOWNLINK_CHUNK_MS=40` (validated `[20, 200]`): `1,920 B` @ 24 kHz (`9,600 B` max at `200 ms`), `1,280 B` @ 16 kHz, `640 B` @ 8 kHz. All payloads strictly `<= max_binary_payload_bytes` (`65,536 B`).
  - **Exact duration:** `audio_duration_ms = round((total_pcm_bytes / (sample_rate * 2)) * 1000.0, 2)`.
- **MP3 (`0x03`) passthrough:** Slice chunks `> max_binary_payload_bytes`; emit immediately; report `audio_duration_ms=None`.
- **Finalization:** Flush remaining even carry bytes (drop any orphan 1-byte odd tail with warning), emit 0-byte `FLAG_EOS=0x01` **only if `chunks_sent > 0`**, then emit `tts.audio_end`.
- **State transitions (`M24-M1`):** `PROCESSING -> SPEAKING` strictly when chunk 0 (`FLAG_FIRST_AUDIO_CHUNK`) is accepted onto `downlink_queue`. `_run_response_turn()` `finally` resets `if self.state in (StreamLifecycleState.PROCESSING, StreamLifecycleState.SPEAKING) and not token.is_cancelled and not self._draining_for_close: self.state = StreamLifecycleState.LISTENING`. `handle_transcript_handoff()` **must `await` TTS receiver completion** before returning so `finally` never detaches mid-audio. *(Temporary M24 divergence noted: `STREAMING_PROTOCOL.md:231` resets `SPEAKING -> LISTENING` on `tts.audio_end + playback_ended`, which resumes once M26 sends `metrics.playback_ack`.)*

---

## 10. Backpressure Strategy (`M24-H3`, `M24-M2`, `M24-M4`)

### Concrete Gaps Found in Existing Code
1. `BoundedDownlinkQueue.enqueue()` (`lifecycle.py:220-222`) immediately drops fenced items when full — overflowing fast TTS (`2×–5×` realtime) and corrupting speech.
2. Control-frame priority eviction (`lifecycle.py:208-215`) evicts the **oldest fenced item** when full — which under paused TTS pacing would evict **live audio chunk 0 (`FLAG_FIRST_AUDIO_CHUNK`)** whenever a 15 s `ping`/`pong`, `llm.response_end`, or `tts.audio_end` arrives!

### Cooperative Watermark Pacing Design
1. **Reserved control-frame headroom (`M24-H3`):** Add `audio_high_watermark = max(1, maxsize - 16)` (i.e., `112` for default `maxsize=128`) on `BoundedDownlinkQueue`. `wait_for_space()` waits while `len(self._deque) >= audio_high_watermark`, reserving `16` dedicated slots for unfenced control frames (`ping`/`pong`, `llm.response_end`, `tts.audio_end`, `response.interrupted`, `session.error`) so normal pacing **never** evicts live audio chunk 0.
2. **Maintain `_has_space` everywhere (`M24-M4`):** Add `self._has_space = asyncio.Event()` (initially set). Clear `_has_space` inside synchronous `enqueue()` as well as paced enqueue when `len(self._deque) >= audio_high_watermark`; set `_has_space` inside `pop()`, `purge_stale()`, and `clear()` when `< audio_high_watermark`.
3. **Atomic `item_factory` / `wait_for_space()` (`M24-M4`):** Validate payload size/alignment **before** entering the wait loop. Race `_has_space.wait()` against `tts_token.cancel_event.wait()`, `close_event.wait()` (catches `request_close(emit_ended=False)` from `downlink_send_error` at `L1176` and `idle_timeout` at `L1645`), and remaining deadline (`TTS_BACKPRESSURE_TIMEOUT_SECONDS=3.0`). Cancel and await all losing `asyncio.wait` tasks in `finally`. Loop with `while` on wakeup, re-checking `tts_token.is_cancelled`, `fence.allows(generation_id)`, and `session.state`. Only once space is confirmed synchronously allocate `_next_audio_seq()`, call `pack_binary_frame()`, call `enqueue()`, and call `self._downlink_idle.clear()`. Result: **zero phantom audio `seq` gaps** on cancel/timeout.
4. **Slow-client abort semantics:** On `backpressure_timeout`, cancel child `tts_token` and upstream TTS WS immediately, purge queued audio only if appropriate (`chunks_sent == 0` → `finish_reason="fallback"`, `tts_fallback=True`; `chunks_sent > 0` → `finish_reason="truncated"`, `tts_fallback=True`, omit `FLAG_EOS` if unable to enqueue within bounded control path), keep WS open so `llm.response_end` renders.
5. **Provider `_event_queue` (`M24-M2`):** Never drop PCM16 audio chunks — use `await self._event_queue.put(...)` (backpressures the upstream WS TCP window). Only non-audio `TTSAlignmentEvent` may be dropped if saturated. Pass explicit `max_size=262_144` (`256 KiB`) to `websockets.connect()` instead of the `1 MiB` default (`websockets 17.4`) and track cumulative queued bytes.
6. **Per-session bounded memory (worst case):**
   - `downlink_queue`: `128 × ~1.92 KB ≈ 246 KB` typical @ 40 ms PCM24k (hard cap `128 × (65,536 + 16) = 8,390,656 B`, ~`8.002 MiB` per `M24-L1`).
   - Provider `_event_queue`: `64` items (bounded by `max_size=256 KiB` / cumulative byte cap).
   - `clause_queue`: `asyncio.Queue(maxsize=16)`.
   - `SentenceClauseBuffer`: `<= 1,500 chars` (`~6 KB` UTF-8).
   - `PCM16AudioFramer`: `<= 1 B` carry + `<= 9,600 B` @ `200 ms` 24 kHz (plus transient slice of incoming chunk before emitting).

---

## 11. Cancellation & Cleanup Model (`M24-H4`–`H8`, `M24-M7`)

```mermaid
sequenceDiagram
    participant SM as StreamingSession
    participant CO as ResponseCoordinator
    participant LLM as LLM Feeder Task (parent G)
    participant TTS as TTS Receiver Task (child tts_token G)
    participant EL as ElevenLabs WS

    SM->>CO: _run_response_turn(parent_token=G)
    CO->>TTS: Create child tts_token linked to G; start TTS WS
    par Concurrent inside response turn
        CO->>LLM: Stream Groq SSE -> Sanitizer -> ClauseBuffer -> clause_queue(16)
        Note over LLM,TTS: Timer races __anext__() & clause_queue.put() against tts_stopped_event + cancel_event
        LLM->>TTS: clause_queue
        TTS->>EL: send_text(clause) / finish_input()
        EL-->>TTS: base64 audio chunks (await put)
        TTS->>SM: send_audio_chunk_paced(gen=G, cancel_token=tts_token)
    end

    Note over SM,EL: External cancel arrives (response.cancel / OTP verify / new_turn / session.end / disconnect)
    SM->>SM: parent_token.cancel(reason) -> child tts_token.cancel()
    SM->>SM: Single generation_fence.advance() + purge_stale() + queue pending cleanup
    SM->>SM: Emit response.interrupted SYNCHRONOUSLY (<25 ms, BEFORE remote WS close!)
    SM->>SM: await _run_pending_response_cleanups() (bounded _wait_task_bounded)
    par Immediate shielded teardown
        LLM-->>LLM: cancel_event breaks loop, shielded aclose()
        TTS-->>EL: cancel() shielded WS close (_cleanup_tasks on provider)
    end
```

### Dual-Task Deadlock Prevention & Stall Timer Ownership (`M24-H8`)
- Create `tts_stopped_event = asyncio.Event()` (separate from parent `token`) set by the TTS receiver's `finally` on any early failure/abort.
- The LLM feeder races `clause_queue.put(clause)` against `tts_stopped_event.wait()` and `parent_token.cancel_event.wait()`. If TTS dies early, the feeder stops pushing to TTS and continues draining `llm.token` + `llm.response_end` with zero deadlock.
- The `TTS_BUFFER_MAX_DELAY_MS` (`400 ms`) non-resetting stall timer runs **inside the LLM feeder loop**: track `buffer_deadline` from the first buffered character (never reset on subsequent tokens; clear when buffer empties), and race `provider_gen.__anext__()` against `max(0, buffer_deadline - perf_counter())`. When the deadline expires, flush the current partial clause immediately into `clause_queue`.

### Nine Cancellation Timing Points
1. **Pre-TTS-connect:** `parent_token.is_cancelled` checked before `tts_session.start()`; zero socket opened.
2. **During WS handshake (`M24-M6`, `M24-M7`):** Handshake timeout is `TTS_CONNECT_TIMEOUT_SECONDS` (default `2.0 s`); cleanup-unwind timeout is `min(max(connect_timeout_seconds, 0.2), 2.0)` (matching `groq_streamer.py:443`). Strong references to timed-out connect/close tasks live on **`ElevenLabsStreamingTTSProvider._cleanup_tasks`** (`groq_streamer.py:215, 479-488`) — never on the ephemeral session — and are drained boundedly in `provider.close()`.
3. **Pre-first-audio (connecting/buffering):** `cancel()` closes upstream WS; `cancelled_at_stage="tts"` (`_tts_session_active=True`); no `tts.audio_start` or `tts.audio_end`.
4. **Mid-clause synthesis:** `cancel()` closes upstream WS, clears `clause_queue` / `SentenceClauseBuffer` / `PCM16AudioFramer` carry.
5. **Mid-backpressure-wait:** `enqueue_paced()` wakes on `tts_token.cancel_event` (or `close_event`), returns `(False, "cancelled")`, never increments `_downlink_audio_seq`.
6. **Post-partial-playback (`SPEAKING`):** `cancelled_at_stage="playback"`, purges queued `0x02` frames, broadcasts `response.interrupted` **immediately before** `await token.run_cleanups()` (`M24-H5`), resets `INTERRUPTING -> LISTENING`.
7. **Unexpected WS disconnect (`M24-H6`):** `cleanup()` runs synchronously first (cancels `active_token` / `_goodbye_token`, queues into `_pending_response_cleanup_tokens`, purges queues, unregisters handle), then runs pending cleanups through a **bounded `_wait_task_bounded()` gather (`timeout=1.0 s`)** — replacing `anyio.CancelScope(shield=True)` (`session_manager.py:1693`).
8. **`session.end` / `DELETE /api/v1/sessions/{id}` (`M24-H6`):** `request_close()` (`L405-408`) and `session.end` (`L844-847`) append cancelled tokens to `_pending_response_cleanup_tokens` before setting `active_token = None`.
9. **`goodbye` turn drain (`M24-H7`):** Split `_draining_for_close = True` lockout from token detachment — keep `token` attached (or tracked in `_goodbye_token` checked by `request_close`, `session.end`, `cancel_active_response`, and `cleanup()`) while goodbye TTS synthesizes. Share **one** `goodbye_deadline = perf_counter() + TTS_GOODBYE_DRAIN_TIMEOUT_SECONDS` (`5.0 s`) across goodbye synthesis + `drain_downlink()` so total close wait is strictly bounded at `5.0 s`.

### Elevated Fix: L6 — Complete Cleanup Queue Across ALL Detach Sites (`M24-H6`)
Add `_pending_response_cleanup_tokens: list[TurnCancellationToken]` + `_run_pending_response_cleanups()` (mirroring `_pending_stt_cleanup_tokens`). Append cancelled tokens at **every** detach site: `_dispatch_response_handoff()`, `cancel_active_response()`, `request_close()`, `session.end`, and `cleanup()`. `TurnCancellationToken.run_cleanups()` is idempotent (`lifecycle.py:80-81`), guaranteeing every ElevenLabs WS closes even under rapid triple-turn supersession or concurrent `DELETE`.

---

## 12. Session & Generation Fencing

- **Four orthogonal IDs** (`STREAMING_PROTOCOL.md` §4.1) carried on every TTS event, log record (`set_stream_context()`), and audio chunk header: `session_id`, `turn_id`, `response_id`, `generation_id`.
- **Parent turn token + linked child `tts_token` (`M24-H4`):** `parent_token.cancel()` synchronously cascades to `tts_token.cancel()`. Binary `0x02` frames and `tts.alignment` carry `cancel_token=tts_token` (`session_manager.py:578-581` currently omits `cancel_token`). `llm.response_end` and `tts.audio_end` carry `cancel_token=parent_token`. `_downlink_sender_loop()` (`L1161-1168`) double-checks both `cancel_token.is_cancelled` and `generation_fence.allows(generation_id)` immediately before wire write.
- **Late provider callbacks:** Provider `_recv_loop` checks `self._cancelled` before pushing to `_event_queue`; coordinator checks `self._is_active(session, token)` on every event and never emits `tts.audio_end` after external cancel.
- **Elevated Fix: L7 — Single Generation-Fence Advance on Overlap (`session_manager.py:263,294`):** Call `generation_fence.advance()` **once** (`G -> G+1`) when superseding an active turn, emit `response.interrupted(cancelled_generation_id=G, active_generation_id=G+1)`, and construct the new response's `TurnCancellationToken(generation_id=G+1)` using that exact value. Verified compatible with `response.cancel` stale check (`session_manager.py:783-786`, which ignores only `target_gen < active_generation_id`).

---

## 13. Browser Integration Boundaries (M24 vs M25 vs M26)

**Strict rule:** **ZERO frontend code edits in M24.** Existing `App.jsx`, `useVoiceRecorder.js`, and `voiceApi.js` remain untouched.

| Layer | Responsibility | Milestone |
|---|---|---|
| **M24 (Backend TTS)** | Synthesize streaming audio, frame binary `0x02` PCM16/MP3 chunks with `generation_id` + `FLAG_FIRST_AUDIO_CHUNK` + `FLAG_EOS`, emit `tts.audio_start`, optional `tts.alignment`, `tts.audio_end`, and `response.interrupted`. | **M24** |
| **M25 (VAD Barge-In)** | Trigger `cancel_active_response(reason="barge_in")` when Silero VAD confirms speech onset during `SPEAKING` / `PROCESSING`; acoustic echo false-positive tuning; patch Redis assistant history with spoken prefix + `"[interrupted]"`. | **M25** |
| **M26 (Browser Audio)** | `useStreamingAudioPlayer.js` consuming binary `0x02` frames: zero-copy `new Int16Array(arrayBuffer, 16)` → `Float32Array` (`/ 32768.0`), `AudioBufferSourceNode` scheduled chain (or `AudioWorkletNode` ring buffer) with `AudioContext` hardware resampling (`24 kHz`/`16 kHz` → `48 kHz`), `20–60 ms` jitter pre-buffer / underrun silence recovery, `5 ms` `GainNode` exponential ramp stop on `response.interrupted`, `activeGenerationId` fence discarding stale late frames, `AudioContext.resume()` user-gesture unlock, MP3 fallback via `decodeAudioData`, `metrics.playback_ack` (`first_audio_played`, `playback_stopped`, `playback_ended`, already accepted by backend `session_manager.py:802-823`), `prefers-reduced-motion` orb fallback, and `aria-live` accessible transcript updates. | **M26** |

> **MP3 Codec Caveat for M26:** `AudioContext.decodeAudioData()` is unreliable on arbitrary mid-frame MP3 chunks across browsers unless aligned on MPEG frame boundaries or buffered. Raw PCM16 (`pcm_s16le_24k` or `pcm_s16le_16k`) is strongly preferred for streaming downlink; `mp3` is a legacy/free-tier compatibility fallback.

---

## 14. Security, Kill-Switch & Complete Configuration Table

### 14.1 Centralized Kill-Switch Integration (`live_provider_gate.py`)
- `ENABLE_LIVE_PROVIDER_TESTS=false` mandatory default; strict `'true'`/`'false'` parsing; `APP_ENV=production` prohibits `true` (`config.py:323-327`).
- Credentials alone NEVER trigger external calls; disabled gate means **zero** provider client instantiation and **zero** HTTP/WS calls.
- Extend `backend/tests/test_live_provider_gate.py` from `5` to **`6`** live smoke entry points by adding `test_elevenlabs_streaming_tts_live_smoke`, which calls `require_live_provider(provider_name="elevenlabs", api_key_env_var="ELEVENLABS_API_KEY")` **before** importing/instantiating `ElevenLabsStreamingTTSProvider` and asserts zero `websockets.connect` calls (`M24-L8`).

### 14.2 Strict Feature-Flag Parsing (Fix L11-d + `M24-L6`)
Apply `parse_strict_bool_switch()` via Pydantic `@field_validator(..., mode="before")` to `STREAMING_TTS_ENABLED`, `STREAMING_LLM_ENABLED`, and `TTS_EMIT_ALIGNMENT`. *(Implementation-stage check: confirm zero existing tests pass `1`/`0`/`"yes"` to `streaming_llm_enabled`.)*

### 14.3 Credential, PII & Audio Privacy Controls (`M24-H2`, `M24-L4`)
- **Header-only auth:** Send `xi-api-key` strictly in WS handshake HTTP `additional_headers` (never URL query string, never JSON body, never logs; strip whitespace).
- **`tts_voice_id` URL-injection protection:** Validate against `^[A-Za-z0-9_-]{1,64}$` in `config.py`, `TTSProviderRouter`, and `_handle_session_config()`. Enforce `wss://` scheme derivation from `elevenlabs_base_url` outside explicit mocked transport injection.
- **Log redaction:** Add `"xi-api-key"`, `"xi_api_key"`, `"api-subscription-key"` to `_SENSITIVE_KEY_NAMES` in `backend/app/core/logging.py:17-44`. Sanitize upstream WS error text via `sanitize_log_text()` (prefer logging code/status only).
- **Zero raw OTP / unauth leakage:** TTS receives only post-policy text (`result.response_text` for Tier 1, `StreamOutputSanitizer` output for Tier 2). `raw_text` (`repr=False`) never enters TTS. Unauthenticated `order.track` remains redacted. Note pre-existing M23 limit: `StreamOutputSanitizer` does not run phone/OTP regex redaction on hallucinated Tier 2 text (`M24-L8`, tracked for M32).
- **Zero audio/text logging or disk writes:** Stream strictly in memory; log byte counts, chunk indices, durations, and error codes only.
- **Vendor retention caveat:** ElevenLabs zero-retention (`enable_logging=false`) and Smallest.ai ZDR are **Enterprise-only**; document before production PII rollout.

### 14.4 Complete M24 Configuration Settings Table (`M24-M6`, `M24-L6`)

| Env Variable | Type | Default | Validation / Cross-Field Bounds |
|---|---|---|---|
| `STREAMING_TTS_ENABLED` | `bool` | `false` | Strict `'true'`/`'false'` (`parse_strict_bool_switch`) |
| `TTS_PROVIDER` | `str` | `"elevenlabs"` | Allowed: `("elevenlabs", "mock")` in M24 (`sarvam`, `smallest` added in M28) |
| `TTS_OUTPUT_CODEC` | `str` | `"pcm_s16le_24k"` | Allowed: `("pcm_s16le_24k", "pcm_s16le_16k", "pcm_s16le_8k", "mp3")` (router rejects codecs unsupported by selected provider) |
| `TTS_CONNECT_TIMEOUT_SECONDS` | `float` | `2.0` | Finite, `> 0`, `<= TTS_STREAM_TIMEOUT_SECONDS` *(cleanup unwind separately bounded `min(max(val, 0.2), 2.0)`)* |
| `TTS_FIRST_AUDIO_TIMEOUT_SECONDS` | `float` | `3.0` | Finite, `> 0`, `<= TTS_STREAM_TIMEOUT_SECONDS` |
| `TTS_STREAM_TIMEOUT_SECONDS` | `float` | `15.0` | Finite in `(0, 60]` *(ElevenLabs `inactivity_timeout` query param clamped `[20, 180]`)* |
| `TTS_BACKPRESSURE_TIMEOUT_SECONDS` | `float` | `3.0` | Finite in `(0, 30]` |
| `TTS_GOODBYE_DRAIN_TIMEOUT_SECONDS` | `float` | `5.0` | Finite in `(0, 15]` *(shared deadline across goodbye synthesis + downlink drain)* |
| `TTS_DOWNLINK_CHUNK_MS` | `int` | `40` | Integer in `[20, 200]`; derived frame bytes must be `<= ws_max_binary_payload_bytes` |
| `TTS_FIRST_CLAUSE_MIN_CHARS` | `int` | `24` | Integer in `[8, 120]`; `TTS_MIN_SENTENCE_CHARS <= first <= subsequent` |
| `TTS_SUBSEQUENT_CLAUSE_MIN_CHARS` | `int` | `48` | Integer in `[16, 240]`; `first <= subsequent <= max_clause` |
| `TTS_MIN_SENTENCE_CHARS` | `int` | `12` | Integer in `[4, 80]` |
| `TTS_MAX_CLAUSE_CHARS` | `int` | `180` | Integer in `[60, 500]`; `<= TTS_MAX_TOTAL_CHARS` |
| `TTS_BUFFER_MAX_DELAY_MS` | `int` | `400` | Integer in `[100, 2000]` |
| `TTS_MAX_TOTAL_CHARS` | `int` | `1500` | Integer in `[128, 4000]` |
| `TTS_EMIT_ALIGNMENT` | `bool` | `false` | Strict `'true'`/`'false'` (`parse_strict_bool_switch`) |
| `ELEVENLABS_VOICE_ID` *(existing)* | `str` | `"EXAVITQu4vr4xnSDxMaL"` | Must match `^[A-Za-z0-9_-]{1,64}$` in `validate_security_config()` |

*(Note per `M24-L6`: `TTS_PRECONNECT_ON_RESPONSE_START` is intentionally deferred to **M31** rather than shipping an unused dead config flag in M24.)*

---

## 15. Error Handling & Retries

### Normalized `TTSErrorCode` Taxonomy
`tts_not_configured`, `tts_connect_timeout`, `tts_first_audio_timeout`, `tts_stream_timeout`, `tts_auth_error`, `tts_rate_limited`, `tts_upstream_error`, `tts_invalid_codec`, `tts_protocol_error`, `tts_empty_audio`, `tts_downlink_backpressure`, `tts_cancelled`.

### Retry Policy
- **Recommended M24 Policy: `0` automatic retries.**
  - **After chunk 0 is emitted:** Retrying is strictly **forbidden** (would replay duplicated/stuttered speech).
  - **Before chunk 0 is emitted:** Fail fast directly to `tts.audio_end(tts_fallback=true, fallback_reason=..., finish_reason="fallback")` so latency stays bounded and credits are not wasted on 429s/outages (matches v1 contract).

---

## 16. Latency & Performance Targets

> **No Fabricated Results:** All figures below are **aspirational design targets or offline overhead budgets** — NOT measured provider latencies. Real-world TTS TTFB and E2E audible TTFA will only be reported after opt-in live runs in M27–M30.

| Stage / Metric | Target / Budget | How Verified |
|---|---|---|
| `SentenceClauseBuffer` per-token CPU overhead | `< 1 ms` avg (`< 5 ms` turn total) | Offline unit benchmark in M24 |
| `PCM16AudioFramer` per-chunk overhead | `< 0.5 ms` | Offline unit benchmark in M24 |
| Server cancel-to-WS-close propagation (`cancel_propagation_ms`) | `< 25 ms` (local mock) | Offline integration test in M24 |
| Provider TTS TTFB (`eleven_flash_v2_5` default) | **Unmeasured** *(note: ElevenLabs' `~100 ms` claim cited in §5.1 applies to `eleven_v4_turbo`, not separately re-verified for `eleven_flash_v2_5` per `M24-M9`)* | Deferred to approved live M27/M30 runs |
| E2E Audible TTFA (`first_audio_played - vad.speech_end`) | `700–800 ms` aspirational (project goal) | Deferred to M26 (`metrics.playback_ack`) + M27/M30 |

---

## 17. Cost & Provider Risk Analysis

| Provider | Documented Unit Pricing (Dec 2026 — Unverified on Live Invoice) | Typical 150-char Turn Cost | Risk Notes |
|---|---|---|---|
| **ElevenLabs** (`flash_v2_5` / `v4_turbo`) | `~$0.04 / 1K chars` (secondary comparison citing Flash/Turbo); Free tier `10K credits/mo` | `~$0.006 / turn` *(est.)* | Free tier may restrict raw `pcm_16000`/`pcm_24000`; concurrency cap by tier; verify exact active billing rate on ElevenLabs Console before M30 |
| **Sarvam AI Bulbul** (`v4-flash`) | Starts at `₹20 / 10K chars` (`₹2 / 1K chars`, Sarvam Docs) | `₹0.30 / turn` *(est.)* | No server-side cancel means in-flight buffered chars after barge-in still bill |
| **Smallest.ai Lightning** (`v3.1_pro`) | PAYG starts with `$1` free credits; **exact per-1K-char rate unverified** | Unknown (TBD in M28/M30) | Must confirm invoice rate & Tamil voice list before live benchmarks |

**Built-in M24 Cost Guardrails:** `STREAMING_TTS_ENABLED=false` default, `ENABLE_LIVE_PROVIDER_TESTS=false` default, `TTS_MAX_TOTAL_CHARS=1500` cap, lazy connect after Phase 2 commit (no wasted pre-connect slots), and immediate WS close on cancel.

---

## 18. Testing Strategy (100% Offline Deterministic in M24)

| Test File (Planned) | Coverage (Incl. All `M24-M10` Edge Cases) |
|---|---|
| `backend/tests/test_streaming_tts_config_contracts.py` | Default `STREAMING_TTS_ENABLED=false`, strict bool parsing (L11-d + `M24-L6` for `STREAMING_TTS_ENABLED`, `STREAMING_LLM_ENABLED`, `TTS_EMIT_ALIGNMENT`), all 17 settings bounds/cross-field checks, `elevenlabs_voice_id` regex rejection, immutable events, `TTSCapabilities.to_dict()` secret omission, `TTSProviderRouter` explicit errors / no silent fallback / `pcm_8000` rejected for ElevenLabs |
| `backend/tests/test_sentence_clause_buffer.py` | Incremental token feeding, sentence/clause boundaries, split `"12."+"50"`, split `"Mr."+" Smith"`, ellipsis `"..."`, mid-sentence `"- "` preserved while start-of-turn/post-`\n` bullet stripped, Tamil Unicode (`\u0B80–\u0BFF`) + combining marks never split even on unbroken `max_clause_chars` cut, Tanglish mixed text, `ORD-1001` preservation, `feed(delta)` oversized cap, control/markdown stripping, `flush_final()` idempotence, `max_total_tts_chars` truncation |
| `backend/tests/test_pcm16_audio_framer.py` | Odd-byte carry across chunk 0 boundary and mid-stream splits, 20 ms first-chunk fast flush + `FLAG_FIRST_AUDIO_CHUNK`, tiny `< 20 ms` single chunk + 0-byte `FLAG_EOS`, 40 ms steady-state sizing (`24k`/`16k`/`8k`), `<= 65,536 B` slicing, orphan odd byte dropped on EOS, exact `audio_duration_ms`, MP3 passthrough |
| `backend/tests/test_elevenlabs_streaming_tts.py` | Mocked WS server (`ws_connect_factory`): `wss://` enforcement, `additional_headers` auth (no key in URL or JSON), `max_size=262_144`, `chunk_length_schedule` / `inactivity_timeout` / `flush`, base64 audio + malformed base64, `{"audio": null, "isFinal": true}`, `sync_alignment` + oversized/mismatched alignment dropped safely, `InvalidStatus` `401`/`403`/`429`/`5xx`, cancel during pending handshake (provider `_cleanup_tasks` + bounded unwind + `provider.close()` drain), `1` kill-switch-gated `test_elevenlabs_streaming_tts_live_smoke` |
| `backend/tests/test_downlink_backpressure.py` | `BoundedDownlinkQueue.wait_for_space()` / `enqueue_paced()` pauses at `audio_high_watermark`, resumes on pop/purge/clear, control frames (`pong`, `llm.response_end`, `tts.audio_end`) never evict chunk 0, exits immediately on `cancel_token` or `close_event`, times out cleanly, zero phantom `seq` gaps, `_downlink_idle` cleared on success |
| `backend/tests/test_ws_streaming_tts_integration.py` | Default-disabled M23 parity; `STREAMING_TTS_ENABLED=true` with `STREAMING_LLM_ENABLED=false` (Tier 1, `unclear_audio`, `goodbye`); Tier 2 incremental clause-by-clause TTS; timer firing while `clause_queue` is full / TTS early abort deadlock test; Case A poisoned session (`>= 1` clause sent before `tts.audio_start` closed & replaced); Case B child `tts_token` purges queued hallucinated `0x02` frames; `tts.audio_start` enqueue failure (zero orphaned `0x02`/`FLAG_EOS`/`tts.audio_end`); empty provider audio (omits `tts.audio_start` & `FLAG_EOS`, emits `tts_fallback=true`); stalled `tts_session.cancel()` still emits `response.interrupted` `< 25 ms`; `session.end`/`DELETE`/`request_close()` mid-synthesis (L6 all detach sites); L7 single `generation_fence` advance; L8 split `<think>` tags do not clear `first_token_seen`; `goodbye` shared 5 s deadline; `session.config` atomic switch + malicious `tts_voice_id` rejected + mid-turn route snapshot; REST OTP verify cancelling active TTS; `SPEAKING -> LISTENING` recovery on post-chunk-0 error; zero leaked tasks |
| `backend/tests/test_live_provider_gate.py` *(extended)* | Assert all **`6`** live smoke entry points skip with zero client instantiation & zero HTTP/WS calls (including `websockets.connect` count `== 0`) when `ENABLE_LIVE_PROVIDER_TESTS=false` |

---

## 19. Required File & Function Changes for M24 Implementation

### New Files (Planned)
- `backend/app/services/streaming/tts/{__init__,events,base,clause_buffer,audio_framer,router}.py`
- `backend/app/services/streaming/tts/providers/{__init__,elevenlabs,mock}.py`
- `backend/tests/{test_streaming_tts_config_contracts,test_sentence_clause_buffer,test_pcm16_audio_framer,test_elevenlabs_streaming_tts,test_downlink_backpressure,test_ws_streaming_tts_integration}.py`

### Modified Files (Minimal Additive Edits)
- `backend/app/core/config.py` — add all settings in §14.4, `elevenlabs_voice_id` regex validation, and strict bool validators on `streaming_tts_enabled`, `streaming_llm_enabled`, and `tts_emit_alignment`.
- `backend/app/core/logging.py` — add `"xi-api-key"`, `"xi_api_key"`, `"api-subscription-key"` to `_SENSITIVE_KEY_NAMES` (`L17-44`).
- `.env.example` — mirror the new `STREAMING_TTS_ENABLED=false` and `TTS_*` defaults.
- `backend/app/services/streaming/lifecycle.py` — add `_has_space` event, `audio_high_watermark`, and `wait_for_space()` on `BoundedDownlinkQueue` (clearing `_has_space` in synchronous `enqueue()` too), plus optional linked child-token cascade on `TurnCancellationToken`.
- `backend/app/services/streaming/session_manager.py` — add `tts_router`, `tts_provider`/`tts_voice_id`/`tts_codec` in `session.start`/`session.config`/`session.ready` (strict `tts_voice_id` regex + coordinator-gated `tts_streaming`), `_tts_session_active` flag, `send_audio_chunk_paced()` (passing `cancel_token` on `DownlinkItem`, clearing `_downlink_idle`, allocating `_next_audio_seq()` after wait), `SPEAKING -> LISTENING` in `_run_response_turn()` `finally`, `_pending_response_cleanup_tokens` across ALL detach sites (L6), bounded `_wait_task_bounded()` in `cleanup()`, single-advance fence (L7), emit `response.interrupted` *before* `await run_cleanups()` (`M24-H5`), and `_goodbye_token` lockout split with shared deadline (`M24-H7`).
- `backend/app/services/streaming/llm/coordinator.py` — make `llm_provider: Optional[StreamingLLMProvider] = None` (`M24-H1`), wire `SentenceClauseBuffer` + `TTSProviderRouter` + `PCM16AudioFramer` + child `tts_token` + dual-task feeder/receiver (`tts_stopped_event` + `TTS_BUFFER_MAX_DELAY_MS` timer) + Case A/B fallback + `tts.audio_start`/`tts.alignment`/`tts.audio_end` (preserving `tts_router=None` parity).
- `backend/app/services/streaming/llm/grounding.py` — expose lightweight shared `<think>`/control-char visible-character detector helper reused by `groq_streamer.py` (`M24-M5`).
- `backend/app/services/streaming/llm/groq_streamer.py` — fix **L8** using shared helper from `grounding.py`.
- `backend/app/main.py` — instantiate `ElevenLabsStreamingTTSProvider` & `TTSProviderRouter` only when `streaming_tts_enabled=True`, instantiate `StreamingResponseCoordinator` when `streaming_llm_enabled or streaming_tts_enabled` (`M24-H1`), close `tts_provider` in isolated `try/except` on shutdown.
- `backend/tests/test_live_provider_gate.py` — extend zero-instantiation/no-network test to cover the 6th smoke test (`test_elevenlabs_streaming_tts_live_smoke`) asserting `websockets.connect` count `== 0`.
- `docs/STREAMING_PROTOCOL.md` — add lowercase codec labels, `tts.audio_start`, `tts.alignment`, `tts_codec`, and temporary M24 `SPEAKING -> LISTENING` note during M24 Gate 2.

*(Zero changes to `frontend/`, `backend/app/services/tts/`, `backend/app/agents/`, `backend/app/repositories/`, `backend/app/api/routes/voice.py`, or `backend/app/services/session_store.py`.)*

---

## 20. Exact Implementation Phase Plan (Post-Gate-1 Approval Only)

1. **Phase 0 — Safety Checkpoint:** Verify clean `main` @ `8f9a4a0`, create timestamped pre-impl exact backup archive, reconfirm offline baseline (`315 passed, 5 skipped` BE; `24 passed` FE).
2. **Phase 1 — Pre-Requisites, Config & Contracts:** Apply L6 (all detach sites + bounded `cleanup()`), L7, L8 (shared helper), L11-d + `M24-L4` + `M24-L6`, `config.py` + `.env.example` settings (§14.4), `tts/{events,base,router}.py` (with `tts_voice_id` regex), and unit tests.
3. **Phase 2 — Pure Streaming Primitives:** Implement `clause_buffer.py` and `audio_framer.py` with full Tanglish/Unicode/carry/timer/edge-case tests.
4. **Phase 3 — Provider Adapters:** Implement `providers/mock.py` and `providers/elevenlabs.py` (`wss://` check, `additional_headers`, `max_size=262_144`, `chunk_length_schedule`, `inactivity_timeout`, provider-level `_cleanup_tasks`, shielded unwind, kill-switch smoke test) + mocked WS tests.
5. **Phase 4 — Backpressure & Session Integration:** Implement `BoundedDownlinkQueue` watermark + `wait_for_space()`, `StreamingSession` TTS hooks (fast `response.interrupted`, `_tts_session_active`, `_goodbye_token`, `SPEAKING -> LISTENING`), `StreamingResponseCoordinator` (`llm_provider=None` support, dual-task feeder/receiver, `tts_stopped_event`, Case A/B with child `tts_token`), and `main.py` lifespan wiring.
6. **Phase 5 — Offline Integration & Kill-Switch Tests:** Run full offline matrix covering all §18 cases (`M24-M10`), plus 6-entry `test_live_provider_gate.py`.
7. **Phase 6 — Independent Code & Security Review:** Run independent read-only review covering cancellation races, L6/L7/L8, `tts_voice_id`, backpressure watermark, PII/auth, kill-switch; remediate all Critical/High findings.
8. **Phase 7 — Final Offline Regression & Gate Handoff:** Re-run full backend + frontend offline suites, secret scan, update `docs/STREAMING_PROTOCOL.md`, `docs/milestones/24-streaming-tts-architecture-design.md`, and `docs/PROJECT_STATUS.md`, stop for explicit publication approval.

---

## 21. Deferred M23 Findings Assessment (L6–L11)

Inspected directly from `docs/milestones/23-grounded-llm-token-streaming-design.md:216-222`. **Zero findings silently marked resolved.**

| ID | Summary (M23 Doc) | Classification | Rationale |
|---|---|---|---|
| **L6** | Latent `prev_token.run_cleanups()` skip if `new_token` is cancelled before Turn 2 enters `_run_response_turn` (`session_manager.py:304,320-321`) | **Must fix within M24 (Phase 1)** *(Elevated — expanded per `M24-H6`)* | Must cover ALL detach sites (`_dispatch_response_handoff`, `cancel_active_response`, `request_close`, `session.end`, `cleanup`) + bounded `_wait_task_bounded()` cleanup so zero ElevenLabs WebSockets leak. |
| **L7** | Double `generation_fence.advance()` on overlapping `new_turn` (`session_manager.py:263,294`) | **Must fix within M24 (Phase 1)** *(Elevated)* | Single advance guarantees `response.interrupted.active_generation_id == next_response_generation_id` for M24/M26 audio fencing. |
| **L8** | Whitespace-only or `<think>` delta clears `first_token_seen` early in `GroqResponseStreamer` | **Must fix within M24 (Phase 1)** *(Elevated — shared helper per `M24-M5`)* | Uses shared `<think>`/control-char visible detector from `grounding.py` so split `<think>` chunks never defeat `llm_stream_first_token_timeout_seconds` and starve TTS. |
| **L9** | Minor `total_turns` count nuance on `audio.input.end` vs `FLAG_EOS` for `unclear_audio` | **Safe to defer with justification** | Telemetry-only counter; zero impact on TTS audio, fencing, cancellation, or billing. Address in M27. |
| **L10** | Pre-existing v1 behavior forwarding spoken input to `GroqIntentClassifier` during `otp_pending` and storing `pending_user_utterance` in Redis | **Must fix in M32 Security Hardening** | Preserved for v1 parity / mobile-switch flow; TTS never reads `pending_user_utterance` or raw spoken OTP digits. |
| **L11-a** | `out_of_scope` includes sanitized `<untrusted_customer_utterance>` | **Must fix in M32 Security Hardening** | Already sanitized & prompt-fenced; output goes through `StreamOutputSanitizer` before TTS. |
| **L11-b** | Mid-stream SSE error JSON does not distinguish HTTP 429 | **Safe to defer with justification** | Both paths cleanly trigger M23 fallback and Case A/B TTS handling. Refine in M27/M31. |
| **L11-c** | `session_store.py:129` `model_validate_json` sits outside `try/except` | **Must fix in M32 Security Hardening** | Pre-existing Redis corruption handling; unrelated to TTS framing/cancellation. |
| **L11-d** | `streaming_llm_enabled` uses Pydantic bool parsing rather than `parse_strict_bool_switch` | **Must fix within M24 (Phase 1)** *(Elevated)* | Uniform strict `'true'`/`'false'` parsing applied across `STREAMING_TTS_ENABLED`, `STREAMING_LLM_ENABLED`, and `TTS_EMIT_ALIGNMENT` (verify existing test inputs in Gate 2). |

---

## 22. Open Questions for User Approval Before M24 Gate 2

1. **Default downlink codec:** Confirm `TTS_OUTPUT_CODEC=pcm_s16le_24k` (best clarity) vs `pcm_s16le_16k` (matches uplink rate), with `mp3` available for free-tier fallback.
2. **Feature-flag default:** Confirm `STREAMING_TTS_ENABLED=false` as fail-safe opt-in default.
3. **Retries:** Confirm `0` automatic retries in M24 (instant graceful text fallback matching v1).
4. **Alignment events:** Confirm `TTS_EMIT_ALIGNMENT=false` default (opt-in when UI caption sync needs it).
5. **Pre-connect deferral:** Confirm deferring `TTS_PRECONNECT_ON_RESPONSE_START` to M31 (recommended — avoids dead code and idle billed/rate-limited slots).
6. **Elevated M23 fixes:** Confirm bundling **L6** (all detach sites + bounded cleanup), **L7**, **L8** (shared detector), and **L11-d** in M24 Phase 1.

---

## 23. Stop Conditions

### Gate 1 Stop Conditions (This Phase)
- Stop immediately if `HEAD != 8f9a4a0f272d11b39491a9bb242489c0b2be5db6`, remote diverges, or unexpected local files appear.
- Stop if any design choice breaks M23 contracts, weakens `ENABLE_LIVE_PROVIDER_TESTS`, or introduces unverified provider claims.
- Zero implementation code, dependency installs, config edits, commits, pushes, or live API calls permitted.

### Gate 2 Stop Conditions (Future Implementation Phase)
- Do not start Gate 2 without explicit user approval of this Gate 1 design and §22 open questions.
- Stop before pushing or running any live TTS smoke test without explicit user authorization and valid credentials.
- Stop if independent Phase 6 review finds unresolved Critical/High defects.

---

## 24. Independent Review Findings & Gate 1 Verdict

**Reviewer:** Read-only `research` subagent (`352b3847800848a44f28ccb4c9d1cc04`, `Role: "Independent M24 Design & Security Reviewer"`).
*(Model disclosure: invoked with `Model="inherit"` because this environment's `invoke_subagent` tool schema does not expose a separate `"Gemini Carbon Medium"` selector.)*
**Initial Review Result:** `0` Critical, **`8` High**, **`10` Medium**, **`8` Low**.

### Remediation Ledger (All Design-Level Findings Addressed in This Revision)

| ID | Severity | Status | Resolution in This Document |
|---|---|---|---|
| `M24-H1` | High | **Resolved (Design)** | §1, §4 FR-3, §7.1, §19: `llm_provider: Optional[StreamingLLMProvider] = None`; instantiate coordinator when `streaming_llm_enabled or streaming_tts_enabled`; gate `tts_streaming` on coordinator presence. |
| `M24-H2` | High | **Resolved (Design)** | §1, §5.3, §6, §14.3–14.4: Strict `^[A-Za-z0-9_-]{1,64}$` validation on `tts_voice_id` & `Settings.elevenlabs_voice_id`; enforce `wss://` derivation. |
| `M24-H3` | High | **Resolved (Design)** | §1, §10: Reserved `16`-slot control headroom (`audio_high_watermark = max(1, maxsize - 16)`) so unfenced control frames never evict live chunk 0. |
| `M24-H4` | High | **Resolved (Design)** | §4 FR-5, §7.2, §8.5, §12: Linked child `tts_token` on `0x02`/`tts.alignment` purges queued audio on Case B without suppressing parent-token `tts.audio_end(tts_fallback=true)`. |
| `M24-H5` | High | **Resolved (Design)** | §7.2, §11, §19: Emit `response.interrupted` synchronously *before* awaiting remote WS close cleanups in `cancel_active_response()`. |
| `M24-H6` | High | **Resolved (Design)** | §11, §19, §21: `_pending_response_cleanup_tokens` across ALL detach sites (`_dispatch_response_handoff`, `cancel_active_response`, `request_close`, `session.end`, `cleanup`) + bounded `_wait_task_bounded()` replacing `anyio.CancelScope(shield=True)`. |
| `M24-H7` | High | **Resolved (Design)** | §11, §19: Split `_draining_for_close` lockout from token detachment (`_goodbye_token`) + single shared `goodbye_deadline`. |
| `M24-H8` | High | **Resolved (Design)** | §11: `tts_stopped_event` prevents LLM feeder deadlock on early TTS failure; `TTS_BUFFER_MAX_DELAY_MS` timer driven inside feeder loop racing `__anext__()`. |
| `M24-M1`–`M10` | Medium | **Resolved (Design)** | `SPEAKING -> LISTENING` reset + `_tts_session_active` + protocol divergence note (`M1`), await-put `_event_queue` + `max_size=262_144` (`M2`), ElevenLabs `chunk_length_schedule`/`inactivity_timeout`/`isFinal`/`InvalidStatus`/exclude `pcm_8000` (`M3`), atomic `item_factory`/`close_event`/`_has_space` in `enqueue()`/`_downlink_idle`/empty `FLAG_EOS` (`M4`), shared `<think>` helper for L8 (`M5`), full 17-setting table + separate unwind timeout (`M6`), provider-level `_cleanup_tasks` (`M7`), Case A poisoned-session rule + incremental bullet fix + Unicode cut + diagram (`M8`), `flash_v2_5` vs `v4_turbo` latency separation (`M9`), all 13 edge-case tests added (`M10`). |
| `M24-L1`–`L8` | Low | **Resolved (Design)** | Fixed exact source line citations (`sarvam.py:93-736`, `session_store.py:150-194`, `config.py:20-359`, `send_audio_chunk()` in `session_manager.py:556-584`, `9,600 B` max chunk, `8,390,656 B` queue bound, `websockets 17.4` `additional_headers` moved to Locally Verified) (`L1`), lowercase codec strings (`L2`), `tts.alignment` size/length validation (`L3`), `logging.py` header redaction keys (`L4`), JSON `seq` gap note (`L5`), strict bool on `TTS_EMIT_ALIGNMENT` + deferred pre-connect flag (`L6`), `feed(delta)` cap (`L7`), Tier 2 PII caveat + kill-switch import order + turn-start route snapshot (`L8`). |

### Implementation-Stage Verification Items (Require Gate 2 Code / Future Live Test)
- Runtime proof of all §18 offline tests (esp. `H3` watermark, `H4` Case B purge, `H5` `< 25 ms` `response.interrupted`, `H6` rapid cancel/delete cleanup, `H8` feeder stall timer, and existing test compatibility with strict `streaming_llm_enabled` parsing).
- Live provider checks (strictly deferred until user approves `ENABLE_LIVE_PROVIDER_TESTS=true` with valid keys): ElevenLabs free-tier `pcm_24000`/`pcm_16000` access, `eleven_flash_v2_5` WS TTFA & `chunk_length_schedule` behavior, `xi-api-key` header acceptance, Tamil/Tanglish prosody, and invoice unit rate.

### Gate 1 Verdict
**`M24 GATE 1 APPROVED — READY FOR IMPLEMENTATION REVIEW`** *(Design complete with `0` unresolved Critical/High design findings; awaiting explicit user approval of §22 open questions before any Gate 2 implementation begins.)*

---

## 25. Gate 2 Implementation Record, Independent Code Review & Verification

**Date Completed:** `2026-12-25`
**Status:** Implemented & Locally Verified *(Uncommitted — Pending Publication Approval)*
**Published Baseline:** `main` @ `8f9a4a0f272d11b39491a9bb242489c0b2be5db6` (`HEAD == origin/main`)
**Hard Constraints Observed:** Zero Git writes (`commit`, `push`, `reset`, `clean`, `stash`, `checkout --`); zero live provider calls; zero `frontend/` edits; zero new Python or npm runtime dependencies (`websockets==17.4` and `httpx==0.29.0` already installed in `backend/.venv`).

### 25.1 Phase 0 Pre-Implementation Backup
- **Archive Path:** `/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch/m24_pre_impl_backup_20261224T205448Z.tar.gz`
- **File Count:** `13` files *(includes the 2 uncommitted Gate 1 docs present at Phase 0: `docs/PROJECT_STATUS.md` and `docs/milestones/24-streaming-tts-architecture-design.md`)*
- **Archive Size:** `90,888` bytes
- **SHA-256:** `dfcfee9140687ef329f0686c093dc4a1d4e16f8dd5819abaa3daa129588ea4ce`
- **Manifest (13 files):** `docs/PROJECT_STATUS.md`, `docs/milestones/24-streaming-tts-architecture-design.md`, `docs/STREAMING_PROTOCOL.md`, `.env.example`, `backend/app/core/config.py`, `backend/app/core/logging.py`, `backend/app/services/streaming/lifecycle.py`, `backend/app/services/streaming/session_manager.py`, `backend/app/services/streaming/llm/coordinator.py`, `backend/app/services/streaming/llm/grounding.py`, `backend/app/services/streaming/llm/groq_streamer.py`, `backend/app/main.py`, `backend/tests/test_live_provider_gate.py`.

### 25.2 Exact Modified & Untracked File Inventory (`12` Modified + `16` Untracked = `28` Total)

**Modified (`12`):**
- `.env.example` — commented M24 TTS settings with `STREAMING_TTS_ENABLED=false` and `TTS_EMIT_ALIGNMENT=false` defaults.
- `backend/app/core/config.py` — 16 M24 settings, `elevenlabs_voice_id` regex guard, strict `'true'`/`'false'` parsing (`L11-d` + `M24-L6`), cross-field bounds, and production ban on `TTS_PROVIDER=mock` when `STREAMING_TTS_ENABLED=true` (`L3`).
- `backend/app/core/logging.py` — added `"xi-api-key"`, `"xi_api_key"`, `"api-subscription-key"` redaction keys (`M24-L4`).
- `backend/app/main.py` — TTS provider/router construction, `M24-H1` coordinator gate, and isolated shutdown cleanup.
- `backend/app/services/streaming/lifecycle.py` — linked child tokens on `TurnCancellationToken`; `audio_high_watermark = max(1, maxsize - 16)`, `_has_space` event sync across `enqueue`/`pop`/`purge_stale`/`clear`, and `wait_for_space()` on `BoundedDownlinkQueue` (`M24-H3`, `M24-M4`).
- `backend/app/services/streaming/llm/grounding.py` — shared `VisibleTextDetector` (`M24-M5` / `L8`).
- `backend/app/services/streaming/llm/groq_streamer.py` — wired `L8` first-visible-token timeout check to `VisibleTextDetector`.
- `backend/app/services/streaming/llm/coordinator.py` — `llm_provider: Optional[...] = None`, lazy WS connect on first non-empty clause, dual-task feeder/receiver with `tts_stopped_event` + non-resetting `TTS_BUFFER_MAX_DELAY_MS` timer, Case A/B fallback, `purge_stale_downlink()`, goodbye shared deadline, terminal `FLAG_EOS` error handling (`M3`), owner-scoped `_tts_session_active` (`M4`), Case A health guard (`L1`), `_clause_sender()` exception guard (`L2`), and `handoff.language` propagation (`L5`).
- `backend/app/services/streaming/session_manager.py` — `_pending_response_cleanup_tokens` across all 5 detach sites (`L6`), single fence advance (`L7`), fast `response.interrupted` before cleanups (`M24-H5`), atomic `session.config` TTS validation, `session.ready` TTS fields, `send_audio_chunk_paced()`, `_goodbye_token` lockout split (`M24-H7`), interim `SPEAKING -> LISTENING` reset, `_tts_active_owner` guard (`M4`), and consistent `tts_disabled` handling without `"none"` carve-out (`L5`).
- `backend/tests/test_live_provider_gate.py` — extended zero-instantiation/no-network gate assertions from `5` to `6` live smoke entry points.
- `docs/STREAMING_PROTOCOL.md` — lowercase JSON codec names (§2.3), optional `tts_voice_id`/`tts_codec` (§3.2), `tts.audio_start`, optional `tts.alignment`, additive `session.ready`/`tts.audio_end` fields (§3.3), and interim M24–M25 `SPEAKING -> LISTENING` note (§4.2).
- `docs/PROJECT_STATUS.md` — updated overall progress to `7 / 18` (`38.89%`), M24 status, test counts, and 6 live smoke tests.

**Untracked (`16`):**
- `backend/app/services/streaming/tts/__init__.py`
- `backend/app/services/streaming/tts/events.py`
- `backend/app/services/streaming/tts/base.py`
- `backend/app/services/streaming/tts/clause_buffer.py`
- `backend/app/services/streaming/tts/audio_framer.py`
- `backend/app/services/streaming/tts/router.py`
- `backend/app/services/streaming/tts/providers/__init__.py`
- `backend/app/services/streaming/tts/providers/mock.py`
- `backend/app/services/streaming/tts/providers/elevenlabs.py`
- `backend/tests/test_streaming_tts_config_contracts.py`
- `backend/tests/test_sentence_clause_buffer.py`
- `backend/tests/test_pcm16_audio_framer.py`
- `backend/tests/test_elevenlabs_streaming_tts.py`
- `backend/tests/test_downlink_backpressure.py`
- `backend/tests/test_ws_streaming_tts_integration.py`
- `docs/milestones/24-streaming-tts-architecture-design.md`

### 25.3 Independent Code & Security Review (`07c7f71298e476b3f35973dc552964a6`)
- **Reviewer:** Read-only `research` subagent (`07c7f71298e476b3f35973dc552964a6`, `Role: "Independent M24 Code & Security Reviewer"`).
- *(Model disclosure: invoked with `Model="inherit"` because this environment's `invoke_subagent` tool schema does not expose a separate `"Gemini Carbon Medium"` selector.)*
- **Initial Verdict:** `ACTION REQUIRED` — `0` Critical / **`1` High** / **`4` Medium** / **`6` Low**.

| ID | Severity | Status | Resolution Applied |
|---|---|---|---|
| `H1` | High | **Fixed** | Replaced `_wait_task_bounded()` import in `elevenlabs.py` (leaving `groq_streamer.py` untouched) with local `asyncio.wait`-based `_await_task_bounded_cancelable()` sharing one `<= 1.0 s` deadline across `recv_task` and `_close_ws_bounded()` in `cancel()`/`close()`, tracking unfinished tasks and detaching/cancelling WS close on external `CancelledError`. Regression test: `test_elevenlabs_h1_cancel_respects_outer_timeout_with_hanging_recv_and_close`. |
| `M1` | Medium | **Fixed** | Kept `ws_cm` local in `ElevenLabsStreamingTTSSession.start()` until `__aenter__()` succeeds, captured local `ws_cm` in `_close_late_connect`, and moved `enter_task.done()` handling outside `if not enter_task.done():` for both `CancelledError` and `TimeoutError`. Regression test: `test_elevenlabs_m1_cm_late_exit_and_same_tick_timeout_close`. |
| `M2` | Medium | **Fixed** | Added `saw_is_final` flag in `ElevenLabsStreamingTTSSession._recv_loop()`; unexpected `ConnectionClosed` before `isFinal`/`is_final` (while not cancelled/closed) now emits `TTSErrorEvent("tts_upstream_error", retryable=True)` instead of `TTSSessionEndEvent("completed")`. Regression test: `test_elevenlabs_m2_unexpected_connection_closed_emits_error_not_completed`. |
| `M3` | Medium | **Fixed** | Checked `eos_timeout <= 0` and `(eos_ok, eos_reason)` return from terminal 0-byte `FLAG_EOS` send in `coordinator.py`, recording `tts_stream_timeout` or `tts_downlink_backpressure` (or `eos_reason`) so `tts.audio_end` accurately reports `tts_fallback=true, finish_reason="truncated"`. Regression test: `test_m3_terminal_eos_backpressure_marks_tts_audio_end_truncated`. |
| `M4` | Medium | **Fixed** | Added `_tts_active_owner` guard on `StreamingSession.set_tts_session_active(active, *, owner=None)` (and reset in `cleanup()`) and passed `owner=tts_token` in `coordinator.py`, preventing delayed Turn 1 cleanup from wiping Turn 2's active TTS flag. Regression test: `test_m4_delayed_turn1_cleanup_does_not_clobber_turn2_tts_active_owner`. |
| `L1` | Low | **Fixed** | Guarded Case A retry in `coordinator.py` with `not tts_start_failed and tts_fallback_reason is None`; preserved any prior `tts_fallback_reason` in Case B. |
| `L2` | Low | **Fixed** | Wrapped `_clause_sender()` body in `try ... except asyncio.CancelledError: raise; except Exception:` to log `tts.sender_fallback`, record `tts_upstream_error`, and cancel `tts_token`. |
| `L3` | Low | **Fixed** | Rejected `self.streaming_tts_enabled and tts_provider == "mock"` when `self.is_production` in `config.py`. Regression test: `test_production_forbids_mock_streaming_tts_when_enabled`. |
| `L4` | Low | **Accepted** | `elevenlabs.py` uses `max_size=262_144` (256 KiB) + bounded `_event_queue(maxsize=64)` so memory stays hard-bounded without dropping PCM16 audio chunks. |
| `L5` | Low | **Fixed** | Propagated `handoff.language` (defaulting to `"en"`) through `_synthesize_deterministic_tts`, `_run_tts_consumer`, and `TTSSessionConfig` across all 5 call sites in `coordinator.py`; removed `"none"` carve-out in `session_manager.py:_validate_tts_route` so `tts_provider: "none"` returns `tts_disabled` consistently when the router is disabled. |
| `L6` | Low | **Fixed** | Synced `docs/STREAMING_PROTOCOL.md`, `docs/milestones/24-streaming-tts-architecture-design.md`, and `docs/PROJECT_STATUS.md` to exact implemented behavior and test counts. |

### 25.4 Post-Remediation Offline Verification Evidence

| Check | Exact Command | Result |
|---|---|---|
| Focused M24 suite (6 files) | `backend/.venv/bin/pytest backend/tests/test_streaming_tts_config_contracts.py backend/tests/test_sentence_clause_buffer.py backend/tests/test_pcm16_audio_framer.py backend/tests/test_elevenlabs_streaming_tts.py backend/tests/test_downlink_backpressure.py backend/tests/test_ws_streaming_tts_integration.py -q -rs` | **`72 passed, 1 skipped in 3.62s`** |
| Kill-switch suite | `backend/.venv/bin/pytest backend/tests/test_live_provider_gate.py -q` | **`17 passed in 0.18s`** |
| Live smoke gate check | `backend/.venv/bin/pytest backend/tests -k "live_smoke" -rs` | **`6 skipped, 387 deselected in 0.39s`** |
| Full backend suite (sequential) | `backend/.venv/bin/pytest backend/tests -q -rs` | **`387 passed, 6 skipped in 30.33s`** |
| Frontend suite | `npm --prefix frontend test -- --run` | **`24 passed (24) in 612ms`** |

### 25.5 Residual Risks & Out-of-Scope Items
- **Unverified live provider behavior:** Zero live ElevenLabs API calls were executed; live `eleven_flash_v2_5` TTFA, free-tier `pcm_24000`/`pcm_16000` entitlements, `xi-api-key` WS header acceptance, Tamil/Tanglish prosody, and invoice unit cost remain unmeasured until explicit live verification approval.
- **Accepted Low finding (`L4`):** Bounded WS backpressure (`max_size=262_144`, `_event_queue(maxsize=64)`) trades temporary TCP backpressure against never dropping PCM16 audio samples.
- **Pre-existing uncommitted Gate 1 docs:** `docs/PROJECT_STATUS.md` and `docs/milestones/24-streaming-tts-architecture-design.md` were already uncommitted at Phase 0 (Gate 1 prohibited committing) and are preserved inside the Phase 0 backup archive.
- **Deferred milestones:** M25 (VAD barge-in & `[interrupted]` history patch), M26 (frontend `AudioWorklet`, Web Audio queue, `metrics.playback_ack`), M28 (`SarvamBulbulTTSProvider`, `SmallestLightningTTSProvider`), M31 (`TTS_PRECONNECT_ON_RESPONSE_START`, retries, latency tuning), and M32 (`L10`, `L11-a`, `L11-c`).

### 25.6 Gate 2 Verdict
**`M24 GATE 2 IMPLEMENTATION COMPLETE — READY FOR PUBLICATION REVIEW`** *(All `0C/1H/4M/6L` findings resolved or explicitly accepted; `387 passed, 6 skipped` BE, `24 passed` FE; zero live provider calls, zero `frontend/` edits, zero commits/pushes.)*

---

## 26. Gate 3 Audit, Gate 4 Remediation, Independent Sign-Off & Local Publication Record

**Date Completed:** `2026-12-25`
**Status:** Gate 4 Remediated & Locally Verified *(7 Local Conventional Commits — Push Not Authorized; Zero Live Provider Calls)*
**Published Baseline:** `main` @ `8f9a4a0f272d11b39491a9bb242489c0b2be5db6` (`HEAD == origin/main` prior to Commit 1)
**Hard Constraints Observed:** Zero `git push` operations; zero live provider calls (`ENABLE_LIVE_PROVIDER_TESTS` unset/`false`); zero `frontend/` edits; zero new Python or npm dependencies; original backup archive (`m24_pre_impl_backup_20261224T205448Z.tar.gz`, `13` files, `90,888` bytes, SHA-256 `dfcfee9140687ef329f0686c093dc4a1d4e16f8dd5819abaa3daa129588ea4ce`) preserved untouched.

### 26.1 Gate 3 Audit & Gate 4 Remediation Ledger
- **Gate 3 Auditor:** Read-only `research` subagent (`6f1e10f3d8bb77b01e522b4f3c3a7757`, `Role: "Independent M24 Gate 3 Release & Security Auditor"`).
- *(Model disclosure: invoked with `Model="inherit"` because this environment's `invoke_subagent` tool schema does not expose a separate `"Gemini Carbon Medium"` selector.)*
- **Gate 3 Audit Findings:** `0` Critical, **`2` High**, **`2` Medium**, **`3` Low** — all remediated in Gate 4:

| ID | Severity | Status | Resolution & Regression Evidence |
|---|---|---|---|
| `G3-H1` | High | **Fixed** | `backend/app/services/streaming/tts/providers/elevenlabs.py`: added `_run_ws_close_bounded()` (clamped `0.05s..1.0s`), `_detach_and_spawn_close_task()` (registers on `_cleanup_tasks` without synchronously cancelling unstarted tasks), and updated `_close_ws_bounded()`, `cancel()`, `close()`, and `_close_late_connect()`. Before: `close_entered=False closed=False`. Verified by `test_elevenlabs_h1_cancel_respects_outer_timeout_with_hanging_recv_and_close` and `test_elevenlabs_g3_h1_instant_close_zero_budget_and_idempotent_calls`. |
| `G3-H2` | High | **Fixed** | `backend/app/services/streaming/tts/providers/elevenlabs.py`: added `_first_text_sent_event` set in `send_text()` after `await self._ws.send(...)`; refactored `_recv_loop()` to keep one persistent `pending_recv_task` raced against `first_text_wait_task` under `overall_remaining`, then `min(overall_remaining, ft_remaining)` with `using_first_audio_deadline` distinguishing `tts_first_audio_timeout` vs `tts_stream_timeout`, plus bounded `finally:` orphan cleanup. Before: `elapsed=0.501s code=tts_first_audio_timeout`. Verified by 5 `G3-H2` unit tests in `test_elevenlabs_streaming_tts.py`. |
| `G3-M1` | Medium | **Fixed** | `backend/app/services/streaming/tts/providers/elevenlabs.py`: added `_finalize_cancelled_start()`, handled already-done `enter_task` on nested `CancelledError` inside both `except asyncio.CancelledError:` and `except (TimeoutError, asyncio.TimeoutError):` (incl. `G4-M1`), updated BOS `CancelledError` handler, and re-checked `self._cancelled or self._closed` post-BOS. Before: `closed=False attached=True`. Verified by 2 `G3-M1` tests + `test_elevenlabs_g4_m1_timeout_then_external_cancel_closes_late_ws`. |
| `G3-M2` | Medium | **Fixed** | `backend/app/services/streaming/session_manager.py` & `llm/coordinator.py`: added `StreamingSession.spawn_tracked_task()`, spawned `sender_task` (`_run_tts_consumer`) and Tier 2 `tts_consumer_task` (`handle_transcript_handoff`) via `spawn_tracked_task()`, tracked `handoff_cancelled` and cancelled + boundedly awaited `tts_consumer_task` (`anyio.move_on_after(0.8, shield=True)`) in `finally:` and post-`llm.response_end` `CancelledError` handler, and replaced `self._tasks.clear()` + `wait_for(gather)` in `cleanup()` with hard-bounded `await asyncio.wait(to_cancel, timeout=1.0)` (discarding only finished tasks). Before: `live_task_count == 0` while `tts-recv`/`tts-send` survived. Verified by `G3-M2` and `G4-M2` tests in `test_ws_streaming_tts_integration.py`. |
| `G3-L1` | Low | **Fixed** | `docs/STREAMING_PROTOCOL.md:187`: corrected `session.ready` field `tts_alignment_enabled?` → `tts_alignment_supported`. |
| `G3-L2` | Low | **Fixed** | `backend/app/services/streaming/tts/clause_buffer.py`: added `if next_ch.isalnum(): return True`, dotted acronym guard (`U.S.`/`U.S.A.`), and `_is_combining_mark(text[start - 1])` in backward token scan (incl. `G4-L1` Tamil fix). Before: `['Your order e.', 'g. headphones is ready.']` and `['Please visit amazon.', 'in for details.']`. Verified in `test_sentence_clause_buffer.py`. |
| `G3-L3` | Low | **Fixed** | **(a)** `coordinator.py`: moved `deadline` / `rem <= 0` check before `tts_session.start()`. **(b)** `backend/tests/test_live_provider_gate.py`: monkeypatched both `test_el_stream_tts_mod.ElevenLabsStreamingTTSProvider` and `el_stream_tts_mod.ElevenLabsStreamingTTSProvider`. **(c)** `session_manager.py`: replaced all 6 direct `self._tts_session_active = False` writes with `self.set_tts_session_active(False)`. **(d)** This §26 symbol reconciliation and test-count update (plus `docs/PROJECT_STATUS.md`). |

### 26.2 Gate 4 Independent Review Ledger
- **Reviewer:** Read-only `research` subagent (`abe819ef59e599d61447eb6e0e3ec431`, `Role: "Independent M24 Gate 4 Remediation Reviewer"`).
- *(Model disclosure: invoked with `Model="inherit"` because this environment's `invoke_subagent` tool schema does not expose a separate `"Gemini Carbon Medium"` selector.)*
- **Round 1 (`ACTION REQUIRED` — `0C / 0H / 2M / 2L`):**
  - `G4-M1` (Medium, Fixed): `elevenlabs.py` `except (TimeoutError, asyncio.TimeoutError):` lacked nested `try/except asyncio.CancelledError:` around `_await_task_bounded_cancelable()`. Added matching handler + `test_elevenlabs_g4_m1_timeout_then_external_cancel_closes_late_ws`.
  - `G4-M2` (Medium, Fixed): `session_manager.py:cleanup()` used `asyncio.wait_for(asyncio.gather(*to_cancel), timeout=1.0)` which could hang on tasks suppressing `CancelledError`. Replaced with hard-bounded `done, _ = await asyncio.wait(to_cancel, timeout=1.0)` + exception retrieval + `test_g4_m2_cleanup_hard_bounded_on_stubborn_task`.
  - `G4-L1` (Low, Fixed): `clause_buffer.py` backward scan stopped at Tamil combining marks (`Mn`/`Mc`). Added `or _is_combining_mark(text[start - 1])` + Tamil test assertion.
  - `G4-L2` (Low, Fixed): `elevenlabs.py:send_text()` non-`ConnectionClosed` exception did not cancel `self._recv_task`. Added immediate cancellation of active `self._recv_task`.
- **Round 2 (`ACTION REQUIRED` — `0C / 0H / 1M / 0L`):**
  - `G4-R2-M1` (Medium, Fixed): `ElevenLabsStreamingTTSProvider.close()` still used `asyncio.wait_for(asyncio.gather(*pending), timeout=remaining)`. Refactored into a shared `2.0 s` deadline loop using `done, not_done = await asyncio.wait(pending, timeout=remaining)` (retrieving exceptions, cancelling `not_done` with `0.2 s` drain, and yielding `await asyncio.sleep(0)` so chained `_close_late_connect` callbacks drain cleanly) + `test_elevenlabs_provider_close_hard_bounded_on_stubborn_task`.
- **Round 3 (Final Sign-Off):** **`PASS` (`0 Critical / 0 High / 0 Medium / 0 Low`)** — confirmed all Gate 3 (`G3-H1`, `G3-H2`, `G3-M1`, `G3-M2`, `G3-L1`, `G3-L2`, `G3-L3a/b/c`) and Gate 4 (`G4-M1`, `G4-M2`, `G4-L1`, `G4-L2`, `G4-R2-M1`) items closed.

### 26.3 Gate 1 Design Sketch → Final Implementation Symbol Reconciliation (`G3-L3d`)
| Gate 1 Design Sketch | Final Implemented Symbol(s) & Location |
|---|---|
| `BoundedDownlinkQueue.enqueue_paced()` | `BoundedDownlinkQueue.wait_for_space()` (`backend/app/services/streaming/lifecycle.py`) + `StreamingSession.send_audio_chunk_paced()` (`backend/app/services/streaming/session_manager.py:704`) |
| `_wait_task_bounded()` in `session_manager.py:cleanup()` | `anyio.move_on_after(1.5, shield=True)` + hard-bounded `await asyncio.wait(to_cancel, timeout=1.0)` (`backend/app/services/streaming/session_manager.py:2048-2052`), tracking Tier 1/2 TTS tasks via `StreamingSession.spawn_tracked_task()` (`session_manager.py:1488`) |
| `_wait_task_bounded()` in `elevenlabs.py` | `_await_task_bounded_cancelable()` (`elevenlabs.py:80`), `_run_ws_close_bounded()`, and hard-bounded `asyncio.wait` loop in `ElevenLabsStreamingTTSProvider.close()` (`elevenlabs.py:982-997`) |

### 26.4 Final Pre-Commit Offline Verification Evidence (Phase 9)
| Check | Exact Command | Result |
|---|---|---|
| Focused M24 suite (6 files) | `backend/.venv/bin/pytest backend/tests/test_streaming_tts_config_contracts.py backend/tests/test_sentence_clause_buffer.py backend/tests/test_pcm16_audio_framer.py backend/tests/test_elevenlabs_streaming_tts.py backend/tests/test_downlink_backpressure.py backend/tests/test_ws_streaming_tts_integration.py -q -rs` | **`82 passed, 1 skipped in 7.58s`** |
| Kill-switch suite | `backend/.venv/bin/pytest backend/tests/test_live_provider_gate.py -q` | **`17 passed in 0.18s`** |
| Live smoke gate check | `backend/.venv/bin/pytest backend/tests -k "live_smoke" -rs` | **`6 skipped, 397 deselected in 0.40s`** |
| Full backend suite (sequential) | `backend/.venv/bin/pytest backend/tests -q -rs` | **`397 passed, 6 skipped in 33.85s`** |
| Frontend suite | `npm --prefix frontend test -- --run` | **`24 passed (24) in 630ms`** |
| Protocol spec suite | `backend/.venv/bin/pytest backend/tests/test_streaming_protocol_spec.py -q` | **`43 passed in 0.10s`** |

- **Live provider calls:** `0` (`ENABLE_LIVE_PROVIDER_TESTS` unset/`false`; all 6 live smoke tests skipped).
- **Accepted Low finding (`L4`):** Bounded WS backpressure (`max_size=262_144`, `_event_queue(maxsize=64)`) remains intentionally accepted as documented in §25.3.
- **Unverified live-provider checks:** ElevenLabs free-tier `pcm_24000`/`pcm_16000` access, live `eleven_flash_v2_5` TTFA and `chunk_length_schedule` behavior, `xi-api-key` WS header acceptance, Tamil/Tanglish prosody, and invoice unit rate remain unverified until explicit user-authorized live verification.

### 26.5 Gate 4 Verdict
**`M24 REMEDIATION COMPLETE — INDEPENDENT REVIEW PASSED — 7 LOCAL COMMITS VERIFIED — PUSH NOT AUTHORIZED`**
