# VoiceCare Streaming Protocol Specification — v2.0

> **Status:** Normative Design Approved (Milestone 19 — Pre-Implementation Contract)
> **Effective Version:** `0x02` (Binary) / `"v": 2` (JSON)
> **Reference Tests:** [backend/tests/test_streaming_protocol_spec.py](../backend/tests/test_streaming_protocol_spec.py)
> **Baseline Commit:** `f3723c9` (`main`)

---

## 1. Scope & Coexistence with VoiceCare v1 REST

This document specifies the normative **VoiceCare v2.0 Hybrid Binary + JSON WebSocket Protocol** for full-duplex streaming audio, real-time barge-in cancellation, dual-mode grounded LLM streaming, and live latency instrumentation.

- **WebSocket endpoint:** `WS /api/v1/sessions/{session_id}/stream` (or `WSS` behind TLS termination in production).
- **Backward compatibility:** All v1 REST endpoints remain completely intact and operational:
  - `GET /health`
  - `POST /api/v1/sessions`
  - `DELETE /api/v1/sessions/{session_id}`
  - `POST /api/v1/sessions/{session_id}/voice`
  - `POST /api/v1/sessions/{session_id}/auth/otp/verify`
  - `POST /api/v1/sessions/{session_id}/auth/otp/resend`
  - `GET /api/v1/dev/otp/{session_id}` *(development/test + mock OTP only)*

### 1.1 Pre-Accept Security Handshake

Before calling `websocket.accept()` (or immediately closing if the ASGI server requires accept-then-close for custom codes):

1. **Origin Allowlist Check:** Compare `Origin` header against `Settings.cors_origins_list` (allow omitted `Origin` only for non-browser CLI/pytest clients if explicitly permitted by config). Reject mismatch with close code **`4003` (`Origin Forbidden`)**.
2. **Session Existence Check:** Confirm `session:{session_id}` exists in Redis and `status == "active"`. Missing or expired session closes with **`4004` (`Session Not Found`)**.
3. **Concurrency Cap Check:** Check global and per-session active WS limits (1 active voice stream per `session_id`; configurable server cap). Exceeding the limit closes with **`4029` (`Concurrency Limit Exceeded`)**.
4. **No Query-String Secrets:** Provider API keys (`GROQ_API_KEY`, `SARVAM_API_KEY`, `SMALLEST_API_KEY`, `ELEVENLABS_API_KEY`) are never accepted from clients or passed in URLs.

---

## 2. Binary Audio Framing Specification (16-Byte Header)

Audio payloads travel exclusively as **raw WebSocket Binary frames** (no Base64 encoding on the wire), eliminating the `~33%` Base64 size expansion and JSON parse/stringify overhead on every 32 ms frame.

> **Compatibility exception:** Base64 audio is allowed *only* inside the legacy REST `VoiceTurnResponse` endpoint (`POST /api/v1/sessions/{session_id}/voice`).

### 2.1 Header Layout (`struct` format: `!BBBBIII`, 16 bytes, zero padding)

| Offset | Size | Type | Field | Constraints & Semantics |
|---|---|---|---|---|
| `0` | `1 B` | `uint8` | `version` | MUST equal `0x02`. Any other value is rejected (`unsupported_version`). |
| `1` | `1 B` | `uint8` | `frame_type` | `0x01` = `AUDIO_UPLINK` (Client→Server); `0x02` = `AUDIO_DOWNLINK` (Server→Client). |
| `2` | `1 B` | `uint8` | `codec` | `0x01` = `PCM_S16LE_16K`, `0x02` = `PCM_S16LE_24K`, `0x03` = `MP3`, `0x04` = `PCM_S16LE_8K`. |
| `3` | `1 B` | `uint8` | `flags` | Bitmask (see Section 2.2). Bits `4–7` (`0xF0`) are reserved and MUST be `0`. |
| `4` | `4 B` | `uint32 BE` | `generation_id` | 4-byte aligned. MUST be `0` on `AUDIO_UPLINK`; strictly monotonic `>= 1` on `AUDIO_DOWNLINK`. |
| `8` | `4 B` | `uint32 BE` | `seq` | 4-byte aligned. Per-direction strictly monotonic starting at `1` (`0` is invalid). Never resets across turns. |
| `12` | `4 B` | `uint32 BE` | `ts_ms` | 4-byte aligned. Sender relative monotonic milliseconds since WS connect (wraps modulo `2^32`, ~49.7 days). |
| `16+` | `var` | `bytes` | `payload` | **16-byte / SIMD aligned** raw audio bytes (e.g., `1024 B` for 32 ms @ 16 kHz mono Int16 PCM). |

**Endianness & Zero-Copy Alignment Rationale:**
- Header integer fields use **big-endian network byte order** (`!`) for unambiguous wire decoding across languages.
- Raw PCM16 audio samples (`PCM_S16LE_*`) remain **little-endian signed 16-bit integer** (`<i2`) because x86/ARM CPUs, Web Audio API `AudioBuffer`, `numpy`, and Silero VAD ONNX all natively operate in little-endian.
- Because `16` is divisible by `2`, `4`, `8`, and `16`, both browser `new Int16Array(arrayBuffer, 16)` and Python `np.frombuffer(frame, dtype="<i2", offset=16)` execute **zero-copy** without alignment faults.

```text
 0                   1                   2                   3
 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
| version (0x02)|  frame_type   |     codec     |     flags     |  bytes 0..3
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                         generation_id                         |  bytes 4..7
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                              seq                              |  bytes 8..11
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                             ts_ms                             |  bytes 12..15
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                   raw audio payload (var) ...                 |  bytes 16+
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
```

### 2.2 Header Flag Bits

| Mask | Name | Direction | Semantics |
|---|---|---|---|
| `0x01` | `FLAG_EOS` | Both | End-of-stream marker for current utterance/response audio. Only flag permitting a 0-byte payload. |
| `0x02` | `FLAG_CLIENT_VAD_SPEECH` | Uplink | Advisory hint from optional client-side energy check (never authoritative over backend Silero VAD). |
| `0x04` | `FLAG_FIRST_AUDIO_CHUNK` | Downlink | Marks the first emitted TTS audio chunk for a given `generation_id` (TTFA server-side anchor). |
| `0x08` | `FLAG_EXT_HEADER` | Reserved v2.x | Future TLV extension right after byte 15 (`[ext_type:u16 BE][ext_len:u16 BE][ext_value]`). **Rejected in v2.0** unless explicitly negotiated in `session.ready`. |
| `0xF0` | `RESERVED` | — | MUST be `0x00`; non-zero rejected (`reserved_flags_set`). |

### 2.3 Codec Table & Uplink/Downlink Policy

| Code | Name (JSON identifier) | Sample Rate / Format | Allowed Direction | Canonical Use |
|---|---|---|---|---|
| `0x01` | `PCM_S16LE_16K` (`pcm_s16le_16k`) | 16 kHz, mono, Int16 LE (`32 B/ms`) | Uplink & Downlink | Browser AudioWorklet uplink (512 samples = 32 ms = 1024 B) & Sarvam/ElevenLabs 16 kHz PCM |
| `0x02` | `PCM_S16LE_24K` (`pcm_s16le_24k`) | 24 kHz, mono, Int16 LE (`48 B/ms`) | Downlink (preferred TTS) | High-clarity streaming TTS output |
| `0x03` | `MP3` (`mp3`) | MPEG Layer-3 compressed stream | **Downlink ONLY** | Legacy/free-tier TTS fallback (e.g., ElevenLabs tier lacking raw PCM) |
| `0x04` | `PCM_S16LE_8K` (`pcm_s16le_8k`) | 8 kHz, mono, Int16 LE (`16 B/ms`) | Uplink & Downlink | Telephony / narrowband benchmark compatibility |

### 2.4 Binary Frame Validation Rules

| Check | Error Code | Handling |
|---|---|---|
| `len(frame) < 16` | `truncated_frame` | Drop frame, emit `session.error(recoverable=true)` |
| `version != 0x02` | `unsupported_version` | Emit `session.error(fatal=true)`, close WS `1008` |
| `frame_type not in {0x01, 0x02}` | `invalid_frame_type` | Drop frame, emit `session.error` |
| `codec not in {0x01, 0x02, 0x03, 0x04}` | `invalid_codec` | Drop frame, emit `session.error` |
| `flags & 0xF0 != 0` | `reserved_flags_set` | Drop frame, emit `session.error` |
| `flags & 0x08 != 0` (v2.0 unnegotiated) | `unsupported_extension` | Drop frame, emit `session.error` |
| `frame_type == 0x01 and codec == 0x03` | `unsupported_uplink_codec` | Reject MP3 on uplink, emit `session.error` |
| `frame_type == 0x01 and generation_id != 0` | `invalid_uplink_generation` | Drop frame, emit `session.error` |
| `frame_type == 0x02 and generation_id == 0` | `invalid_downlink_generation` | Drop frame, emit `session.error` |
| `seq == 0` | `invalid_sequence` | Drop frame, emit `session.error` |
| `len(payload) > 65536` (`64 KiB`) | `payload_too_large` | Reject frame, close WS **`1009`** |
| `len(payload) == 0 and not (flags & 0x01)` | `empty_audio_payload` | Drop frame, emit `session.error` |
| PCM16 codec and `len(payload) % 2 != 0` | `misaligned_pcm_payload` | Drop frame, emit `session.error` |

### 2.5 Sequence Number Semantics (`SequenceTracker`)

Per-direction (`uplink` and `downlink` independently), starting at `expected_seq = 1`:
- **`seq == expected_seq`:** Normal in-order frame → advance `expected_seq = seq + 1`, accept.
- **`seq > expected_seq`:** Packet loss / gap detected → record `dropped_count += (seq - expected_seq)`, advance `expected_seq = seq + 1`, accept (real-time audio prefers continuing over head-of-line stalling).
- **`seq < expected_seq`:** Duplicate or late out-of-order frame → increment `out_of_order_count += 1`, **drop** without feeding to VAD/player.

### 2.6 Canonical Binary Test Vectors

All hex values below are verified programmatically in [backend/tests/test_streaming_protocol_spec.py](../backend/tests/test_streaming_protocol_spec.py).

**Valid Vectors:**

| ID | Description | Hex Frame |
|---|---|---|
| `V1` | Uplink 16 kHz PCM16, 4 samples `[0, 1000, -1000, 32767]`, `gen=0`, `seq=1`, `ts_ms=32` | `020101000000000000000001000000200000e80318fcff7f` |
| `V2` | Downlink 24 kHz PCM16, `FLAG_FIRST_AUDIO_CHUNK` (`0x04`), 2 samples `[512, -512]`, `gen=3`, `seq=7`, `ts_ms=412` | `0202020400000003000000070000019c000200fe` |
| `V3` | Uplink empty EOS frame (`FLAG_EOS=0x01`), `gen=0`, `seq=42`, `ts_ms=1344` | `02010101000000000000002a00000540` |

**Negative Validation Vectors:**

| ID | Fault | Hex Frame | Expected Error Code |
|---|---|---|---|
| `N1` | Truncated (8 bytes) | `0201010000000000` | `truncated_frame` |
| `N2` | Wrong version (`0x01`) | `01010101000000000000000100000000` | `unsupported_version` |
| `N3` | Unknown frame type (`0x09`) | `02090101000000000000000100000000` | `invalid_frame_type` |
| `N4` | Unknown codec (`0x0F`) | `02010f01000000000000000100000000` | `invalid_codec` |
| `N5` | Reserved flag bit set (`0x10`) | `02010110000000000000000100000000` | `reserved_flags_set` |
| `N6` | Unnegotiated extension (`0x08`) | `02010108000000000000000100000000` | `unsupported_extension` |
| `N7` | Uplink `generation_id != 0` | `02010101000000010000000100000000` | `invalid_uplink_generation` |
| `N8` | Downlink `generation_id == 0` | `02020101000000000000000100000000` | `invalid_downlink_generation` |
| `N9` | `seq == 0` | `02010101000000000000000000000000` | `invalid_sequence` |
| `N10` | Empty payload without `FLAG_EOS` | `02010100000000000000000100000000` | `empty_audio_payload` |
| `N11` | Odd PCM16 payload (`3 B`) | `02010100000000000000000100000000010203` | `misaligned_pcm_payload` |
| `N12` | MP3 codec on uplink | `02010300000000000000000100000000fffb` | `unsupported_uplink_codec` |

---

## 3. JSON Control & Telemetry Events

All non-audio messages use UTF-8 JSON Text frames (**maximum size: `32,768` bytes / `32 KiB`**).

### 3.1 Common Envelope

```json
{
  "v": 2,
  "type": "event.name",
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "turn_id": "turn-001",
  "response_id": "resp-001",
  "generation_id": 3,
  "seq": 14,
  "ts_ms": 1734972000123,
  "payload": {}
}
```
Required top-level fields: `v` (`== 2`), `type` (non-empty string), `session_id` (non-empty string), `generation_id` (`int >= 0`), `seq` (`int >= 1`), `ts_ms` (`int >= 0`), `payload` (`object`). `turn_id` and `response_id` are `string | null`.

### 3.2 Client → Server Events

| Event `type` | `payload` Schema | Purpose |
|---|---|---|
| `session.start` | `{client_version, stt_provider?, tts_provider?, tts_voice_id?, tts_codec?, response_mode: "llm_stream" \| "deterministic", audio: {sample_rate: 16000, channels: 1, encoding: "pcm_s16le", frame_ms: 32}}` | Negotiate stream settings immediately after connect |
| `session.config` | `{stt_provider?, tts_provider?, tts_voice_id?, tts_codec?, response_mode?, vad?: {speech_threshold, min_speech_ms, min_silence_ms, barge_in_enabled}}` | Live provider / mode / VAD tuning between turns (applies atomically; TTS changes affect Turn N+1) |
| `audio.input.end` | `{reason: "manual_stop" \| "mute" \| "eos"}` | Explicit utterance endpoint fallback (push-to-talk or VAD bypass) |
| `response.cancel` | `{target_generation_id, reason: "user_stop" \| "barge_in" \| "otp_submit" \| "new_turn"}` | Client-initiated immediate cancellation request (rate-limited) |
| `metrics.playback_ack` | `{event: "first_audio_played" \| "playback_stopped" \| "playback_ended", generation_id, client_ts_ms, played_ms?}` | Client-side clock anchors for true audible **TTFA** & effective **barge-in stop** |
| `ping` | `{client_ts_ms}` | Application-layer RTT keepalive (15 s interval) |
| `session.end` | `{reason: "user_hangup" \| "navigate_away"}` | Graceful stream termination |

### 3.3 Server → Client Events

| Event `type` | `payload` Schema | Purpose |
|---|---|---|
| `session.ready` | `{active_generation_id, state_version, stt_provider, stt_streaming, stt_mode, stt_fallback_used, llm_streaming, llm_model, tts_provider, tts_streaming, tts_codec?, tts_sample_rate?, tts_voice_id?, tts_alignment_supported, response_mode, vad_enabled, barge_in_enabled, max_binary_bytes: 65536, max_json_bytes: 32768, extensions: []}` | Handshake confirmation with real provider and barge-in capabilities |
| `vad.speech_start` | `{probability, frame_seq, vad_onset_ms}` | Silero VAD confirmed speech onset |
| `vad.speech_end` | `{speech_duration_ms, silence_duration_ms, vad_endpoint_ms}` | Utterance endpoint finalized (`TTFA` start anchor) |
| `transcript.partial` | `{text, provider, latency_ms, is_sanitized: true}` | Interim streaming STT result (only emitted by true streaming STT) |
| `transcript.final` | `{text, language, duration_seconds, is_valid, failure_reason?, stt_ms, is_sanitized: true}` | Final PII-sanitized transcript |
| `turn.agent_result` | `{intent, sub_action, agent, status, response_mode_effective, session_ended, structured_data, error?}` | Structured business output driving `SupportContextStrip` & `OtpVerificationCard` |
| `llm.response_start` | `{mode: "llm_stream" \| "deterministic", model?}` | Signals start of response generation |
| `llm.token` | `{delta, index}` | Genuine incremental SSE token from `GroqResponseStreamer` (never emitted for templated text) |
| `llm.response_end` | `{full_text, ttft_ms, total_ms, grounded: true, fallback_used: false}` | Complete text record matching audio |
| `tts.audio_start` | `{provider, model, codec, sample_rate, channels, voice_id, alignment_enabled, source_mode}` | Precedes first binary `0x02` TTS chunk for `generation_id` (emitted lazily on first audio chunk) |
| `tts.alignment` | `{chars, start_times_ms, durations_ms, chunk_index, normalized, offset_chars}` | Optional character-level alignment metadata (only when `TTS_EMIT_ALIGNMENT=true` and supported by provider; fenced on child `tts_token`, oversized frames dropped) |
| `tts.audio_end` | `{provider, codec, total_bytes, chunks_sent, ttfb_ms, total_ms, tts_fallback, audio_duration_ms?, finish_reason: "completed" \| "truncated" \| "fallback", fallback_reason?}` | Authoritative end marker for `generation_id` emitted on parent token (suppressed only on external cancel or `tts_audio_start_rejected`) |
| `response.interrupted` | `{cancelled_generation_id, active_generation_id, reason, trigger_source?: "vad_barge_in" \| "client_cancel" \| "new_turn" \| "otp_submitted", cancelled_at_stage: "llm" \| "tts" \| "playback" \| "idle" \| "draining" \| "closed", purged_downlink_items, history_patch_scheduled?: bool, cancel_propagation_ms}` | Authoritative cancellation fence broadcast to flush browser queue |
| `turn.superseded` | `{discarded_turn_id, reason: "version_conflict_auth_transition" \| "version_conflict_stale_turn" \| "session_ended" \| "cancelled"}` | Explains why an in-flight turn aborted during optimistic commit |
| `metrics.turn_waterfall` | `{turn_id, response_id, generation_id, mode, providers, stages_ms: {vad_endpoint_ms, stt_first_partial_ms, stt_final_ms, llm_route_ms, db_agent_ms, llm_ttft_ms, sentence_buffer_ms, tts_ttfb_ms, e2e_server_ttfa_ms}, barge_in_ms?}` | Per-turn raw measurements for live waterfall UI |
| `pong` | `{client_ts_ms, server_ts_ms}` | Keepalive RTT response |
| `session.error` | `{code, message, recoverable, retryable}` | Structured error notification (`barge_in_disabled`, `vad_disabled`, `invalid_vad_config`, etc.) |
| `session.ended` | `{reason, total_turns}` | Final server acknowledgment before close `1000` |

---

## 4. Session, Turn, Response & Generation Lifecycles

### 4.1 Four Orthogonal Identifiers

| Identifier | Scope | Format | Mutability |
|---|---|---|---|
| `session_id` | Entire call (shared across WS + REST OTP endpoints) | UUID v4 string (Redis key `session:{id}`) | Immutable for call lifetime |
| `turn_id` | One user utterance attempt (VAD start → final commit/abort) | UUID / `turn-NNN` | New ID per utterance; persists across barge-in abort logs |
| `response_id` | One AI reply attempt (intent → agent → LLM/TTS) | UUID / `resp-NNN` | New ID per reply; never reused |
| `generation_id` | **Monotonic cancellation fence** for all audio/control downlink | `uint32` (`1, 2, 3, ...`) | Strictly incremented on every new response **or** cancellation; stale packets (`< active_generation_id`) are unconditionally dropped |

### 4.2 Session & Turn State Machine

```mermaid
stateDiagram-v2
    [*] --> CONNECTING: WS upgrade
    CONNECTING --> READY: Origin + Redis session + cap OK
    CONNECTING --> CLOSED: 4003 / 4004 / 4029

    READY --> LISTENING: session.start
    LISTENING --> PROCESSING: vad.speech_end / audio.input.end
    PROCESSING --> SPEAKING: first TTS chunk (gen=G)
    PROCESSING --> INTERRUPTING: vad.speech_start (barge-in) / response.cancel / OTP submit
    PROCESSING --> LISTENING: unclear_audio / turn.superseded
    SPEAKING --> INTERRUPTING: vad.speech_start (barge-in) / response.cancel / OTP submit
    SPEAKING --> LISTENING: tts.audio_end + playback_ended
    INTERRUPTING --> LISTENING: cancel_token set, gen=G+1, browser flushed

    READY --> ENDED: session.end / goodbye / disconnect
    LISTENING --> ENDED: session.end / idle timeout / disconnect
    PROCESSING --> ENDED: session.end / goodbye
    SPEAKING --> ENDED: session.end / goodbye (after drain)
    ENDED --> CLOSED: tasks cancelled, Redis cleaned if hangup
```

> **Interim M24–M25 transition note:** Until M26 wires browser `metrics.playback_ack(playback_ended)`, the backend transitions `SPEAKING -> LISTENING` in `_run_response_turn()`'s `finally` block once `tts.audio_end` has been enqueued for the turn. M26 will refine this transition to wait on client playback acknowledgment where enabled.

---

## 5. Dual-Mode Grounded Streaming LLM Policy (Decision 1)

`GroqResponseStreamer` uses Groq Chat Completions SSE (`stream=True`) strictly as a **post-tool verbalization layer**. It has **zero tool-calling access** and **zero ability to alter DB state, auth state, or transaction outcomes**.

| Tier | Trigger Conditions | Effective Mode (Even if `response_mode="llm_stream"` Requested) | Rationale |
|---|---|---|---|
| **Tier 1 — Strictly Deterministic (Verbatim)** | `intent == "auth"`, `agent_name in {"auth_agent", "stt_service"}`, `status in {"requires_auth", "otp_required", "business_rule_violation", "error", "ended", "unclear_audio", "stt_error"}`, `sub_action in {"cancel", "return", "raise_ticket", "escalate", "request_otp", "verify_otp", "resend_otp"}`, `route in {"otp_pending_guard", "auth_required", "goodbye"}` | **`"deterministic"`** (verbatim `AgentOutput.customer_response` sent directly to streaming TTS; `llm.token` is **NOT** emitted) | Preserves anti-enumeration decoy uniformity, prevents hallucinated refund amounts/ticket IDs/order statuses, and guarantees transactional confirmation accuracy |
| **Tier 2 — Grounded Streaming LLM** | Read-only queries (`order.track`, `order.list`, `complaint.ticket_status`, `refund.check_status`) with `status in {"success", "not_found", "needs_input"}`, and `fallback` (`clarify`, `out_of_scope`) | **`"llm_stream"`** (when requested) or **`"deterministic"`** (when requested) | Real SSE token streaming (`llm_ttft_ms` measured separately from `e2e_ttfa_ms`); prompt strictly grounded in post-DB `AgentOutput.structured_data` + `customer_response`; automatic fallback to verbatim `customer_response` on timeout/error |

**Critical Security Invariant:** Unauthenticated `order.track` continues to receive redacted `structured_data` (no `tracking_number`, no `payment_status`) from `OrderAgent` *before* `GroqResponseStreamer` ever sees it, so the LLM cannot leak fields it never receives.

---

## 6. 4-Layer Cancellation Propagation & `< 150 ms` Barge-In Protocol

```mermaid
sequenceDiagram
    participant U as User / Browser AudioWorklet
    participant S as StreamingSessionManager
    participant V as Silero VAD (ONNX)
    participant L as LLM + TTS Tasks (gen=G)
    participant P as Browser AudioBufferSourceNode

    Note over L,P: Active AI response (generation_id = G)
    L->>S: Audio chunk (gen=G, seq=19)
    S->>P: Binary 0x02 (gen=G, seq=19)
    U->>S: Binary 0x01 (PCM16 32 ms frame)
    S->>V: Score 512 samples
    V-->>S: Speech onset confirmed (Layer 1)

    S->>S: generation_id: G -> G+1 (Layer 2)
    S->>L: cancel_token.set() + task.cancel() + close HTTP/WS
    S->>S: Drop queued downlink frames where gen < G+1 (Layer 3)
    S->>P: JSON response.interrupted {cancelled_gen: G, active_gen: G+1}

    P->>P: activeGenerationId = G+1 (Layer 4)
    P->>P: 5 ms gain ramp -> stop() all scheduled nodes + clear queue
    P-->>S: JSON metrics.playback_ack {event: "playback_stopped", gen: G}
    Note over U,S: Late frame (gen=G) arriving after G+1 is silently discarded
    Note over U,S: User speech continues straight into STT -> Turn (gen=G+1)
```

### Exact Measurement Anchors (No Proxy Metrics)
- **`E2E Audible TTFA`:** `t(browser first_audio_played) − t(server VAD speech_end)` *(clock-offset calibrated via `ping`/`pong` RTT/2, or recorded monolithically inside controlled loopback benchmark Mode A).*
- **`Barge-In Effective Stop`:** `t(browser playback_stopped) − t(server VAD speech_onset)`. Server-side `cancel_propagation_ms` is reported separately and NEVER substituted for end-to-end effective cessation.

---

## 7. Redis Session Lock Split & Optimistic Version Validation

### 7.1 Why v1's Full-Turn Lock Breaks Streaming
In VoiceCare v1, `OrchestratorGraph.run_turn()` wraps the entire `load_session → classify_intent → sub-agent → persist_session` execution inside `async with session_store.session_lock(session_id)`. Extending that pattern to hold the lock across SSE LLM streaming and streaming TTS would block:
1. Immediate barge-in cancellation when a user speaks over the AI.
2. Concurrent typed OTP submission (`POST /api/v1/sessions/{id}/auth/otp/verify`) arriving while an OTP prompt is still playing → `409 SessionLockTimeoutError`.

### 7.2 Backward-Compatible `state_version` & Atomic Lua CAS
In Milestone 20, `SessionState` gains `state_version: int = 0` (defaults to `0` so all existing Redis records deserialize seamlessly). Commits use an atomic Redis Lua Compare-And-Swap (`_SAVE_SESSION_CAS_LUA`):

```lua
-- KEYS[1] = session:{session_id}
-- ARGV[1] = expected_state_version (string integer)
-- ARGV[2] = new_session_json
-- ARGV[3] = ttl_seconds
local cur = redis.call("GET", KEYS[1])
if not cur then
    return -1  -- session missing / expired
end
local decoded = cjson.decode(cur)
local cur_ver = tonumber(decoded["state_version"] or 0)
if cur_ver ~= tonumber(ARGV[1]) then
    return 0   -- version conflict
end
redis.call("SET", KEYS[1], ARGV[2], "EX", tonumber(ARGV[3]))
return 1       -- committed
```

### 7.3 Three-Phase Split-Lock Turn Execution

```text
PHASE 1 — UNLOCKED (0 ms Redis lock held)
  • Read SessionState snapshot (base_version, base_auth_stage, base_is_auth, base_turn_count)
  • Run GroqIntentClassifier.classify(transcript, snapshot) under TurnCancellationToken
  • If cancelled during classify → abort cleanly (zero Redis writes, zero DB writes)

PHASE 2 — SHORT LOCKED COMMIT (~10–30 ms typical)
  • Re-check cancel_token before acquiring lock
  • Acquire lock:session:{session_id} (short TTL + wait timeout)
  • Re-read authoritative latest SessionState from Redis
  • Run Optimistic Version Validation (validate_optimistic_commit):
      - latest missing or status == "ended"        → ABORT (session_ended)
      - latest.state_version != base_version:
          • auth_stage or is_authenticated changed → ABORT (version_conflict_auth_transition)
            [Concurrent OTP verify/resend/lockout ALWAYS wins!]
          • turn_count > base_turn_count           → ABORT (version_conflict_stale_turn)
            [Newer committed turn ALWAYS wins!]
          • benign metadata/history-only bump      → REBASE expected_version = latest.state_version
  • Re-evaluate determine_route() against fresh latest (non-bypassable otp_pending_guard & auth gate)
  • Execute stateless sub-agent against PostgreSQL (existing row-locked repositories untouched)
  • Bump state_version = expected_version + 1; append turn; commit via _SAVE_SESSION_CAS_LUA
  • Release lock:session:{session_id} IMMEDIATELY (before LLM/TTS streaming!)

PHASE 3 — UNLOCKED STREAMING (0 ms Redis lock held)
  • Emit turn.agent_result
  • Stream Tier 1 verbatim text OR Tier 2 GroqResponseStreamer SSE → SentenceClauseBuffer → StreamingTTS
  • Stream binary audio frames fenced with generation_id = G
  • On completion or interruption, optionally patch latest assistant history entry with
    spoken prefix + " [interrupted]" under a brief (<5 ms) CAS update (without incrementing turn_count)
```

### 7.4 Concurrent Typed OTP Submission During Active WebSocket Call
1. User speaks mobile number → WS turn commits `auth_stage="otp_pending"` (`state_version=N`), unlocks Redis, and starts speaking the anti-enumeration OTP prompt (`gen=G`).
2. User types 6 digits in `OtpVerificationCard` **while the prompt is still speaking** → `POST /api/v1/sessions/{id}/auth/otp/verify` runs:
   - Acquires `lock:session:{id}` immediately (**no `409`!** — WS Phase 3 holds no lock).
   - Verifies HMAC OTP, auto-resumes pending intent, bumps `state_version=N+1`, commits via CAS.
   - Calls `ActiveStreamRegistry.cancel_session(session_id, reason="otp_submitted")` (in-process registry; multi-worker deployment upgrades this hook to Redis Pub/Sub channel `ws:ctrl:{session_id}`).
3. WS immediately cancels `gen=G` and emits `response.interrupted(reason="otp_submitted")`; the browser flushes the old OTP prompt and plays the single authoritative verified response (`no overlapping audio`).
4. Conversely, if a stale WS turn finishes Phase 1 classify right as OTP verifies, Phase 2 sees `auth_stage` changed (`otp_pending → verified`) and aborts with `turn.superseded(version_conflict_auth_transition)` — never overwriting verified auth state!

---

## 8. Failure Modes, Backpressure & Recovery Matrix

| Failure Scenario | Detection | System Action | Recovery |
|---|---|---|---|
| Slow backend / STT backpressure | Uplink `asyncio.Queue(maxsize=64)` (~2.0 s @ 32 ms) full | Drop oldest non-EOS audio frame, increment `uplink_dropped`, log warning | Emit `session.error(recoverable=true)` if sustained |
| Slow client downlink | Downlink `asyncio.Queue(maxsize=128)` full | Cancel stale response or close slow socket on sustained stall | Client reconnects using active Redis `session_id` |
| Idle / half-open TCP socket | No message / `pong` within `120 s` (ping every `15 s`) | Cancel tasks, close WS `1000` | Session stays in Redis until `1800 s` TTL; client can reconnect |
| Upstream TTS/LLM timeout or 429/5xx | `httpx` / WS timeout | Tier 2 LLM falls back to verbatim `customer_response`; TTS emits `tts_fallback=true` | User still sees full text response immediately |
| Redis unavailable mid-turn | `SessionStoreError` | Abort Phase 2 commit, emit `session.error(recoverable=true)` | Keep WS alive briefly or close `1011`; never bypass auth gate |
| Unexpected WS disconnect | `WebSocketDisconnect` | Cancel all active tasks in `finally`, unregister from `ActiveStreamRegistry` | Redis session preserved (unless `session.end` / hangup) |
| Rapid `response.cancel` spam | Sliding window limiter (e.g., max `10` cancels / `5 s`) | Ignore excess cancels, log security warning | Active call stays protected |

### Close Code Reference
- `1000` — Normal closure (`session.end` or idle timeout)
- `1008` — Policy violation (unsupported protocol version `!= 0x02`)
- `1009` — Message too big (binary `> 64 KiB` or JSON `> 32 KiB`)
- `1011` — Internal server error (unrecoverable Redis/runtime failure)
- `4003` — Origin forbidden (failed `CORS_ORIGINS` check)
- `4004` — Session not found or expired in Redis
- `4029` — Concurrent WebSocket session limit exceeded
