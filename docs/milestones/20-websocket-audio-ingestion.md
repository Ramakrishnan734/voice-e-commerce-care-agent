# Milestone 20 — WebSocket Audio Ingestion & Session Manager

> **Status:** Completed (`2026-12-23`)
> **Model Allocation (Gemini-Only, Zero Claude):**
> - **Orchestrator:** Orchestrator (Neon), Medium
> - **Primary Implementation:** Gemini Helium, Medium
> - **Independent Architecture & Security Review:** Gemini Neon, Medium *(Phase 8)*
> **Baseline:** `origin/main` `f3723c9` (VoiceCare v1 `17/17` + QA Audit; M18–M19 uncommitted in working tree)
> **Normative Spec:** [docs/STREAMING_PROTOCOL.md](../STREAMING_PROTOCOL.md)

---

## 1. Milestone Objective

Build the first production application-code layer of **VoiceCare v2** without disturbing any VoiceCare v1 REST endpoints, business agents, or OTP security guarantees:

- Implement the normative **Hybrid Binary + JSON WebSocket Protocol v2.0** (`!BBBBIII` 16-byte big-endian header, raw audio payloads, JSON control envelopes).
- Add backward-compatible **Redis `SessionState.state_version`** and atomic Lua Compare-And-Swap (`_SAVE_SESSION_CAS_LUA`) with short-locked optimistic commits.
- Provide cancellation-safe **streaming lifecycle primitives** (`TurnCancellationToken`, bounded uplink/downlink queues, `CancelRateLimiter`, `HeartbeatTracker`, `ActiveStreamRegistry`).
- Orchestrate per-connection lifecycles inside **`StreamingSessionManager` / `StreamingSession`**.
- Expose **`WS /api/v1/sessions/{session_id}/stream`** with pre-accept Origin validation, active Redis session validation, concurrency caps, and deterministic teardown.
- Add typed streaming **`Settings`** and 4-ID async **`ContextVar` observability** with raw-bytes and provider-key log redaction.

**Explicit Scope Boundaries (Not Implemented in M20):** Silero VAD ONNX, streaming STT, `GroqResponseStreamer` SSE LLM, sentence/clause buffer, streaming TTS, browser AudioWorklet/playback queue flushing, real audible barge-in, latency waterfall UI, Tanglish benchmark suite, and AWS EC2 deployment. `session.ready` honestly reports `stt_provider="none"`, `stt_streaming=false`, `tts_provider="none"`, `tts_streaming=false`, and `vad_enabled=false`.

---

## 2. Strict Sequential Execution Sequence (Phases 0–9)

| Phase | Deliverable | Gate Result |
|---|---|---|
| Phase 0 | Baseline audit (Docker Postgres `5433` + Redis `6379`, Python `3.12.16` venv, `node_modules`) | `42 passed` M19 spec; `152 passed, 1 skipped` BE; `24 passed` FE |
| Phase 1 | `backend/app/services/streaming/protocol.py` + `__init__.py` + re-bound spec tests | `43 passed in 0.18s` (`test_streaming_protocol_spec.py`) |
| Phase 2 | `session_contracts.py` (`state_version`) + `session_store.py` (`_SAVE_SESSION_CAS_LUA`, `commit_session_optimistic`) | `25 passed in 5.29s` (CAS + session_store + OTP tests) |
| Phase 3 | `backend/app/services/streaming/lifecycle.py` (cancellation, bounded queues, rate limit, heartbeat, registry) | `6 passed in 0.09s` (`test_streaming_lifecycle.py`) |
| Phase 4 | `backend/app/services/streaming/session_manager.py` (`StreamingSession`, `StreamingSessionManager`) | `4 passed in 0.48s` (`test_session_manager.py`) |
| Phase 5 | `backend/app/api/routes/ws_voice.py`, `main.py`, `auth.py`, `sessions.py` + cancellation-safe cleanup fix | `26 passed in 6.22s` (initial hang on `session.end` fixed via `unregister_nowait` + `anyio.CancelScope(shield=True)`) |
| Phase 6 | `config.py` (`ws_*` + `streaming_session_lock_*`), `main.py` wiring, `logging.py` 4-ID `ContextVar`s & redaction | `30 passed in 2.26s` (`test_streaming_observability.py` + regressions) |
| Phase 7 | Full backend + frontend verification before review | `177 passed, 1 skipped in 21.46s` BE; `24 passed in 766ms` FE |
| Phase 8 | Independent Gemini Neon review + 4 surgical fixes + 3 focused regression tests | `180 passed, 1 skipped in 22.35s` BE; `24 passed in 806ms` FE |
| Phase 9 | Documentation (`20-websocket-audio-ingestion.md`, `PROJECT_STATUS.md`), secret scan, git status audit | Verified (uncommitted per user instruction) |

---

## 3. Architecture & Lifecycle Diagrams

### 3.1 Ingestion, Downlink, and Control Plane Architecture

```mermaid
flowchart LR
    Client["Browser / WS Client"] -->|"WS /api/v1/sessions/{id}/stream"| Route["ws_voice.py (Pre-Accept Guards)"]
    Route -->|"Origin + Redis + Cap"| Reg["ActiveStreamRegistry"]
    Route -->|"accept()"| Mgr["StreamingSessionManager"]

    subgraph Sess["StreamingSession (per call)"]
        direction TB
        Recv["run_connection() Race Loop"]
        Bin["handle_binary_message() + protocol.py"]
        Txt["handle_text_message() + JSON Envelope"]
        Seq["SequenceTracker"]
        UpQ["BoundedAudioQueue (max 64, preserve EOS)"]
        Fence["GenerationFence + TurnCancellationToken"]
        DownQ["BoundedDownlinkQueue (max 128, ctrl priority)"]
        HB["HeartbeatTracker + CancelRateLimiter"]
        Send["_downlink_sender_loop()"]
    end

    Mgr --> Sess
    Recv --> Bin --> Seq --> UpQ
    Recv --> Txt --> Fence
    Txt --> HB
    Fence --> DownQ --> Send --> Client

    AuthREST["REST /auth/otp/verify & /resend"] -->|"cancel_session(otp_submitted)"| Reg
    DelREST["DELETE /sessions/{id}"] -->|"close_session(session_deleted)"| Reg
    Sess -->|"get_session() / CAS"| Redis["RedisSessionStore (state_version + Lua CAS)"]
```

### 3.2 Connection, Uplink, Cancellation, and `DELETE /sessions/{id}` Teardown Sequence

```mermaid
sequenceDiagram
    participant C as WS Client
    participant R as ws_voice.py
    participant G as ActiveStreamRegistry
    participant S as StreamingSession
    participant D as RedisSessionStore
    participant API as REST DELETE /sessions/{id}

    C->>R: Connect /api/v1/sessions/{id}/stream
    R->>R: Check Origin allowlist (else close 4003)
    R->>D: get_session(id) status == active (else close 4004)
    R->>G: try_register(id, stream) (else close 4029)
    R->>C: accept()

    C->>S: JSON session.start (16 kHz mono pcm_s16le)
    S->>D: get_session(id) -> state_version
    S->>C: JSON session.ready (honest M20 caps: streaming=false)

    C->>S: Binary 0x01 PCM16 frame (gen=0, seq=1)
    S->>S: 13 binary checks + SequenceTracker + BoundedAudioQueue

    C->>S: JSON response.cancel (target_generation_id?)
    S->>S: Ignore if target < active; else cancel token, gen+1, purge_stale
    S->>C: JSON response.interrupted (cancelled_at_stage: playback|llm|idle)

    API->>D: delete_session(id)
    API->>G: close_session(id, reason="session_deleted")
    G->>S: request_close(code=1000, emit_ended=true)
    S->>C: JSON session.ended (reason="session_deleted")
    S->>C: Close frame 1000
    S->>S: cleanup() sync unregister_nowait + shielded task gather + log
```

---

## 4. Files Created and Modified

### Created Files
- `backend/app/services/streaming/__init__.py` — Package exports for leaf `protocol` and `lifecycle` modules *(intentionally omits `session_manager` to avoid circular imports with `session_store.py`)*.
- `backend/app/services/streaming/protocol.py` — Normative v2.0 binary framing, JSON envelope validation, `SequenceTracker`, `GenerationFence`, `validate_optimistic_commit`, `resolve_effective_response_mode`, and WS close code constants.
- `backend/app/services/streaming/lifecycle.py` — `StreamLifecycleState`, `TurnCancellationToken`, `DownlinkItem`, `BoundedAudioQueue`, `BoundedDownlinkQueue`, `CancelRateLimiter`, `HeartbeatTracker`, and `ActiveStreamRegistry`.
- `backend/app/services/streaming/session_manager.py` — `StreamWebSocket` protocol, `StreamingSession`, and `StreamingSessionManager`.
- `backend/app/api/routes/ws_voice.py` — `is_ws_origin_allowed` and `WS /api/v1/sessions/{session_id}/stream`.
- `backend/tests/test_session_store_cas.py` — 5 real-Redis CAS, concurrency, optimistic commit, and cancellation-safe lock tests.
- `backend/tests/test_streaming_lifecycle.py` — 6 unit tests for cancellation, queues, rate limit, heartbeat, and registry.
- `backend/tests/test_session_manager.py` — 6 unit tests for session lifecycle, validation, fencing, idle timeout, shielded cleanup, stage mapping, and stale cancel handling.
- `backend/tests/test_ws_voice_integration.py` — 5 real-Redis/Postgres `TestClient` WebSocket integration tests.
- `backend/tests/test_streaming_observability.py` — 5 unit + integration tests for async `ContextVar` isolation, log redaction, and WS settings validation.
- `docs/milestones/20-websocket-audio-ingestion.md` — This milestone record.

### Modified Files
- `backend/app/contracts/session_contracts.py` — Added `state_version: int = Field(default=0, ge=0)` and `to_snapshot_meta()`.
- `backend/app/services/session_store.py` — Added `SessionVersionConflictError`, `_SAVE_SESSION_CAS_LUA`, version bumping in `save_session()`, `save_session_cas()`, `commit_session_optimistic()`, and `anyio.CancelScope(shield=True)` in `session_lock()`.
- `backend/app/core/config.py` — Added typed `ws_*` and `streaming_session_lock_*` settings, `effective_ws_allow_missing_origin`, and extended `validate_security_config()`.
- `backend/app/core/logging.py` — Added `turn_id_ctx`, `response_id_ctx`, `generation_id_ctx`, helper setters/getters, `set_stream_context()`, `clear_stream_context()`, expanded `_SENSITIVE_KEY_NAMES`, bytes redaction in `sanitize_log_payload()`, and conditional stream ID fields in `JsonFormatter.format()`.
- `backend/app/main.py` — Wired `ActiveStreamRegistry`, `StreamingSessionManager` with `app_settings`, shutdown `close_all("server_shutdown")`, and `ws_voice_router`.
- `backend/app/api/routes/auth.py` — Non-breaking `active_stream_registry.cancel_session(session_id, reason="otp_submitted")` hooks in `verify_session_otp` and `resend_session_otp`.
- `backend/app/api/routes/sessions.py` — Non-breaking `active_stream_registry.close_session(session_id, reason="session_deleted")` hook in `delete_session`.
- `backend/tests/test_streaming_protocol_spec.py` — Re-bound directly to `app.services.streaming.protocol` (now 43 tests).
- `docs/PROJECT_STATUS.md` — Updated VoiceCare v2 tracker, position, test counts, and next milestone pointer (v1 `17/17` preserved intact).

*(Note: Zero files in `backend/app/agents/`, `backend/app/repositories/`, or `frontend/` were modified.)*

---

## 5. Key Classes and Functions

| File | Symbol | Parameters / Signature | Return Value | Responsibility |
|---|---|---|---|---|
| `protocol.py` | `pack_binary_frame(...)` | `frame_type, codec, generation_id, seq, ts_ms, payload, flags=0, version=2, ext_header_negotiated=False, max_payload_bytes=65536` | `bytes` | Strictly validates uint ranges/bool rejection, packs `!BBBBIII` 16B header + payload, and verifies via `unpack_binary_frame`. |
| `protocol.py` | `unpack_binary_frame(...)` | `raw, ext_header_negotiated=False, max_payload_bytes=65536` | `BinaryAudioFrame` | Enforces all 13 normative checks; raises `ProtocolValidationError(code, message)`. |
| `protocol.py` | `SequenceTracker.observe(seq)` | `seq: int` | `bool` | Returns `False` for duplicate/late frames; counts forward gaps in `dropped_count`/`last_gap_size` without stalling audio. |
| `protocol.py` | `GenerationFence` | `initial: int = 0`; `advance()`, `allows(generation_id)` | `int` / `bool` | Monotonic uint32 fence ensuring stale audio (`!= active` or `active == 0`) is rejected. |
| `protocol.py` | `validate_json_envelope(raw_text, max_bytes)` | `raw_text: str, max_bytes: int = 32768` | `dict[str, Any]` | Checks UTF-8 byte length, required fields, `v == 2`, strict integer types, and object payload. |
| `protocol.py` | `build_json_envelope(...)` | `event_type, session_id, seq, ts_ms, payload, generation_id=0, turn_id=None, response_id=None` | `str` | Serializes compact UTF-8 JSON and validates before return. |
| `protocol.py` | `validate_optimistic_commit(base, latest)` | `SessionSnapshotMeta`, `Optional[SessionSnapshotMeta]` | `tuple[bool, str, Optional[int]]` | Allows clean commit (`"ok"`), safe history-only rebase (`"rebased_benign_update"`), or blocks `session_ended`, `version_conflict_auth_transition`, and `version_conflict_stale_turn`. |
| `protocol.py` | `resolve_effective_response_mode(...)` | `requested_mode, route, intent, sub_action, agent_name, status` | `"llm_stream" \| "deterministic"` | Forces Tier 1 deterministic output for Auth/OTP/mutations/errors; permits Tier 2 grounded streaming for read-only/fallback intents. |
| `session_store.py` | `save_session_cas(state, expected_version)` | `SessionState, expected_version: int` | `SessionState` | Executes `_SAVE_SESSION_CAS_LUA`; returns `-1` (`SessionNotFoundError`), `-2` (corrupt JSON), `-3` (`session_ended`), `0` (`version_mismatch`), `1` (committed). Does not mutate in-memory `state` on rejection. |
| `session_store.py` | `commit_session_optimistic(...)` | `session_id, base_snapshot, mutator, lock_ttl_seconds=10, lock_wait_timeout=2.0` | `tuple[SessionState, str]` | Short-locked Phase 2 read → `validate_optimistic_commit` → mutate → Lua CAS commit. |
| `lifecycle.py` | `TurnCancellationToken` | `generation_id: int`; `attach_task()`, `register_cleanup()`, `cancel(reason)`, `run_cleanups()` | `bool` / `None` | Tracks tasks and async cleanup callbacks per generation; cancels late-attached tasks immediately. |
| `lifecycle.py` | `BoundedAudioQueue` | `maxsize: int = 64`; `push_uplink(frame)`, `pop_uplink()`, `clear()` | `tuple[bool, bool]` / `BinaryAudioFrame` | Drop-oldest non-EOS backpressure while preserving `FLAG_EOS` markers. |
| `lifecycle.py` | `BoundedDownlinkQueue` | `maxsize: int = 128`; `enqueue(item, fence)`, `pop()`, `purge_stale(fence)`, `clear()` | `bool` / `DownlinkItem` / `int` | Drops stale/future-generation frames; control frames (`generation_id=None`) evict audio rather than being dropped. |
| `lifecycle.py` | `ActiveStreamRegistry` | `max_concurrent_sessions: int = 50`; `try_register()`, `unregister()`, `unregister_nowait()`, `cancel_session()`, `close_session()`, `close_all()` | various | Single-worker in-process registry with identity-checked unregistration and cancellation-safe `unregister_nowait`. |
| `session_manager.py` | `StreamingSession` | `session_id, websocket, session_store, registry, ...` | instance | Owns per-stream queues, trackers, heartbeat, `request_close()`, `cancel_active_response()`, `drain_downlink()`, `cleanup()`, and background tasks. |
| `session_manager.py` | `StreamingSessionManager` | `session_store, registry, ...`; `create_session()`, `run_connection()` | `StreamingSession` / `None` | Factory and connection loop racing `websocket.receive()` against `_close_requested_event.wait()`. |
| `ws_voice.py` | `is_ws_origin_allowed(...)` | `origin, allowed_origins, allow_missing_origin` | `bool` | Normalized CSWSH Origin allowlist check. |
| `ws_voice.py` | `voice_stream_websocket(websocket, session_id)` | `WebSocket, str` | `None` | Pre-accept `4003`/`4004`/`4029` validation, `accept()`, `run_connection()`, and guaranteed `cleanup()`. |
| `logging.py` | `set_stream_context(...)` / `clear_stream_context()` | `session_id, turn_id, response_id, generation_id` | `None` | Manages async `ContextVar` correlation IDs; `JsonFormatter` omits stream fields when `None` for v1 compatibility. |

---

## 6. Binary Protocol, CAS, Backpressure & Cleanup Mechanics

### 6.1 Binary Protocol Validation (`!BBBBIII`)
- **16-byte header:** `version (0x02)` · `frame_type (0x01/0x02)` · `codec (0x01–0x04)` · `flags (0x00–0x0F)` · `generation_id (u32 BE)` · `seq (u32 BE >= 1)` · `ts_ms (u32 BE)`.
- **Key guards:** Rejects truncated frames, bad version (`1008`), unknown frame_type/codec, reserved flag bits `0xF0`, unnegotiated `FLAG_EXT_HEADER`, MP3 on uplink, uplink `generation_id != 0`, downlink `generation_id == 0`, `seq == 0`, payload `> 64 KiB` (`1009`), empty non-EOS payload, and odd PCM16 payload byte lengths.
- **Close codes:** `1000` (normal/`session.end`/idle/`session_deleted`), `1008` (version or session mismatch), `1009` (oversized frame), `1011` (Redis unavailable), `4003` (Origin forbidden), `4004` (session missing/inactive), `4029` (duplicate session or global cap exceeded).

### 6.2 Redis `state_version` & Atomic Lua CAS
- `SessionState.state_version` defaults to `0`, so legacy Redis records lacking the field deserialize cleanly and upgrade atomically on the next write.
- `_SAVE_SESSION_CAS_LUA` runs atomically inside Redis: verifies key exists (`-1`), JSON decodes cleanly (`-2`), `status != "ended"` (`-3`), and `tonumber(decoded["state_version"] or 0) == tonumber(ARGV[1])` (`0` on conflict), then writes new JSON with sliding TTL (`1`).
- `session_lock()` now shields `release_session_lock()` inside `anyio.CancelScope(shield=True)` so task cancellation never strands `lock:session:{id}` until TTL expiry.

### 6.3 Bounded Queues & Backpressure
- **Uplink (`maxsize=64`, ~2.0 s @ 32 ms):** Full queue evicts the oldest non-EOS frame while protecting `FLAG_EOS` markers so end-of-utterance signals are never lost.
- **Downlink (`maxsize=128`):** Stale/future fenced frames are rejected immediately; on overflow, fenced audio drops while unfenced critical control events (`session.ended`, `response.interrupted`, `session.error`, `pong`) evict stale/oldest audio so control signals still arrive.
- **Cancel spam guard:** `CancelRateLimiter` enforces a sliding window (`10` cancels / `5.0 s` default).
- **Keepalive:** `HeartbeatTracker` sends `ping` every `15 s` and closes with `1000` after `120 s` of inactivity.

### 6.4 Cancellation-Safe Cleanup & Observability
- `cleanup()` runs idempotently: synchronous, zero-`await` teardown first (`token.cancel()`, background `task.cancel()`, queue clears, `_downlink_idle.set()`, `registry.unregister_nowait()`), followed by `anyio.CancelScope(shield=True)` around `token.run_cleanups()`, bounded `asyncio.gather(..., timeout=1.0)`, final `ws.session_closed` summary log, and `clear_request_context()`.
- `drain_downlink()` uses an event-driven `self._downlink_idle` `asyncio.Event` rather than busy polling.
- `sanitize_log_payload()` masks `bytes`/`bytearray`/`memoryview` values as `[REDACTED_BYTES:<len>]` and redacts `sarvam_api_key`, `smallest_api_key`, `deepgram_api_key`, `raw_audio`, `audio_bytes`, `pcm_payload`, and `audio_base64` alongside all v1 OTP/phone/key rules.

---

## 7. Tests Executed and Exact Observed Results

### Final Full Verification Commands (Post-Phase 8 Fixes)
- **Backend (`backend/`):** `.venv/bin/pytest -v` → **`180 passed, 1 skipped in 22.35s`** (exit `0`; log: `task-372.log`).
- **Frontend (`frontend/`):** `npm test` → **`Test Files 2 passed (2)`, `Tests 24 passed (24)`, `Duration 806ms`** (`qaAudit.test.js`: 10, `voiceApi.test.js`: 14; exit `0`).

### Exact Backend Breakdown by Test Category
| Category | Test File | Passed | Skipped | Notes |
|---|---|---|---|---|
| Unit (Protocol v2.0) | `tests/test_streaming_protocol_spec.py` | `43` | `0` | Canonical hex vectors, JSON envelopes, CAS matrix, Tier 1/2 policy |
| Unit (Lifecycle) | `tests/test_streaming_lifecycle.py` | `6` | `0` | Token, bounded queues, rate limiter, heartbeat, registry |
| Unit (Session Manager) | `tests/test_session_manager.py` | `6` | `0` | Handshake, validation, fencing, idle timeout, shielded cleanup, stage mapping & stale cancel |
| Unit + Integration (Observability/Config) | `tests/test_streaming_observability.py` | `5` | `0` | Concurrent `ContextVar` isolation, redaction, `Settings` bounds, missing-Origin `4003` |
| Integration (Real Redis CAS) | `tests/test_session_store_cas.py` | `5` | `0` | Version bump, legacy fallback, 6-writer race, optimistic commit, shielded lock release |
| Integration (Real Redis/PG WS) | `tests/test_ws_voice_integration.py` | `5` | `0` | Full lifecycle + `session.end` (`1000`), `4003`/`4004`/`4029`, malformed/`1008`/`1009`, concurrent OTP cancel + REST `/voice`, `DELETE /sessions/{id}` teardown |
| v1 Regression Suite | `test_auth_agent`, `test_complaint_agent`, `test_e2e_scenarios`, `test_health`, `test_orchestrator`, `test_order_agent`, `test_otp_foundation`, `test_otp_security`, `test_qa_audit`, `test_refund_agent`, `test_session_store`, `test_voice_endpoint` | `95` | `0` | Includes `test_qa_single_writer_ast_invariant_all_agents_and_repositories` |
| v1 STT (Mocked + Live Groq) | `tests/test_stt.py` | `11` | `0` | `test_groq_whisper_live_smoke` **PASSED live** using `$GROQ_API_KEY` |
| v1 TTS (Mocked + Live ElevenLabs) | `tests/test_tts.py` | `4` | `1` | `tests/test_tts.py::test_elevenlabs_tts_live_smoke` **SKIPPED** (`ELEVENLABS_API_KEY` unset) |
| **TOTAL** | **20 files** | **`180`** | **`1`** | **0 failed** |

---

## 8. Phase 8 Independent Review Findings & Resolutions

Gemini Neon independently reviewed all Milestone 20 files against `docs/STREAMING_PROTOCOL.md`, concurrency safety, and security requirements:

| # | Severity | Finding | Resolution | Verification |
|---|---|---|---|---|
| 1 | Medium-High | `DELETE /api/v1/sessions/{id}` only called `cancel_session()` instead of closing the live WS, and `run_connection()` blocked indefinitely inside `websocket.receive()` when background tasks requested close (idle timeout / downlink error). | Added `StreamingSession.request_close(..., emit_ended=bool)` + `_close_requested_event`, `ActiveStreamRegistry.close_session()`, wired `DELETE /sessions/{id}` to `close_session()`, and raced `websocket.receive()` against `_close_requested_event.wait()` in `run_connection()` (with `try/finally` task cancellation). | `test_ws_session_delete_closes_active_stream_and_frees_slot` PASSED |
| 2 | Medium | `cancel_active_response()` emitted `"speaking"`/`"processing"` instead of normative `"playback"`/`"llm"`, and `response.cancel` ignored `target_generation_id`, allowing a late cancel from an old turn to cancel a newer generation. | Mapped `SPEAKING -> "playback"`, `PROCESSING -> "llm"`, else `"idle"` (with optional `stage_override`); validated strict non-negative `int` `target_generation_id` and ignored stale `0 < target < active`. | `test_cancelled_at_stage_mapping_and_stale_target_generation_ignored` PASSED |
| 3 | Medium | `RedisSessionStore.session_lock()` awaited `release_session_lock()` unshielded (task cancellation could strand lock until TTL), and `streaming_session_lock_ttl_seconds` was typed `float` instead of `int`. | Wrapped lock release inside `anyio.CancelScope(shield=True)` in `session_store.py`; changed `streaming_session_lock_ttl_seconds` to `int = 5` with `< 1` check in `config.py`. | `test_session_lock_releases_under_anyio_cancel_scope` PASSED |
| 4 | Low | Untrusted `Origin` header was logged unbounded in `ws.origin_rejected`. | Truncated logged value to `origin[:256] if origin else None` in `ws_voice.py`. | Verified in code diff |

*(Note: Phase 5 also diagnosed and fixed a Starlette `WebSocketTestSession.__exit__` cancellation bug where unshielded `await asyncio.gather()` inside `cleanup()` prevented `registry.unregister()` and `ws.session_closed` from executing — resolved by synchronous `unregister_nowait()` + `anyio.CancelScope(shield=True)`.)*

---

## 9. Known Limitations & Unresolved Risks

- **Single-worker in-process registry:** `ActiveStreamRegistry` coordinates cancellation within one FastAPI worker process. Multi-worker deployments (e.g., Gunicorn/Uvicorn `--workers > 1`) must bridge `cancel_session()` and `close_session()` over Redis Pub/Sub (`ws:ctrl:{session_id}`).
- **No speech/AI streaming stages yet:** M20 drains validated PCM frames in `_uplink_drain_loop()` intentionally without fake STT/VAD/LLM/TTS responses. Real streaming STT, Silero VAD, `GroqResponseStreamer`, and streaming TTS arrive in M21–M24.
- **No browser-side AudioWorklet yet:** WebSocket audio capture and AudioBufferSourceNode queue flushing are scheduled for M26.
- **`session.start` vs binary framing sample rate:** `session.start` enforces `16000 Hz` mono `pcm_s16le` for browser clients, while `protocol.py` also permits `0x04` (`PCM_S16LE_8K`) at the binary frame layer for future telephony benchmarks.
- **WebSocket authentication:** Uses active Redis `session_id` + CSWSH `Origin` allowlist matching v1's session model; additional hardening (per-connection tokens / rate limiting) is planned in M32.
- **Uncommitted workspace:** Milestones 18, 19, and 20 remain uncommitted locally per user instruction (`no auto-commit/push`).
- **Live ElevenLabs check skipped:** `ELEVENLABS_API_KEY` is not set in this environment; `test_elevenlabs_tts_live_smoke` remains skipped (not fabricated).

---

## 10. Next Milestone Dependencies

**Milestone 21 — Streaming STT Abstraction & Provider Router** builds directly on M20:
- Consumes validated `BinaryAudioFrame` items from `StreamingSession.uplink_queue` (replacing the M20 no-op `_uplink_drain_loop`).
- Uses `TurnCancellationToken` to cancel in-flight recognition streams on disconnect or barge-in.
- Emits `transcript.partial` and `transcript.final` via `StreamingSession.send_control_event()` using existing `session_id`/`turn_id`/`generation_id` ContextVars.
- Updates `session.ready` capability flags honestly per selected provider (`stt_provider`, `stt_streaming`), keeping batch-only providers (Groq Whisper REST) distinct from true streaming providers.
