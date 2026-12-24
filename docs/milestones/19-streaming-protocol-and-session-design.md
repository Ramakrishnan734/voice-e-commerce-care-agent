# Milestone 19: Streaming Protocol v2.0 & Session Lock-Split Design (VoiceCare v2)

> **Status:** Complete (Design + Normative Test Vectors — Zero Application Code Modified)
> **Date:** `2026-12-23`
> **Phase:** Phase 1 — Streaming Architecture & Protocol Design
> **Baseline Commit:** `f3723c9` (`main`, v1 baseline re-verified before adding M19 tests)
> **Model & Agent Allocation:** Orchestrator (`Neon`, `Medium`) for milestone planning & architectural design; note honestly that Antigravity's built-in `ai-architect` subagent is specialized for Vercel AI SDK rather than Python/FastAPI/LangGraph, so FastAPI/Redis/WS protocol design was authored directly by the main orchestrator (`Neon`, `Medium`) with **zero Claude dependency**. Recommended independent review: `Gemini Carbon` (`Medium`).

---

## 1. Objective

Finalize and validate the normative contract for **VoiceCare v2** before modifying a single line of application code:

1. Reconfirm the existing green v1 test baseline in this remote VM (Postgres, Redis, backend pytest, frontend Vitest).
2. Author [docs/STREAMING_PROTOCOL.md](../STREAMING_PROTOCOL.md) specifying the **Hybrid Binary + JSON WebSocket Protocol v2.0** (`16-byte` big-endian binary header, JSON control/telemetry events, alignment, sequence tracking, generation fencing, validation errors, close codes).
3. Formalize the **Dual-Mode Grounded Streaming LLM Policy** (`llm_stream` vs `deterministic`, Tier 1 verbatim security/transactional invariants vs Tier 2 grounded SSE streaming).
4. Design the **4-layer `< 150 ms` barge-in cancellation propagation** protocol and real end-to-end measurement anchors.
5. Design the **3-phase Redis session lock split** with backward-compatible `state_version`, atomic Lua Compare-And-Swap (`_SAVE_SESSION_CAS_LUA`), optimistic version validation, and **concurrent typed-OTP coordination** (`ActiveStreamRegistry`).
6. Lock in canonical binary hex test vectors and protocol contract unit tests in `backend/tests/test_streaming_protocol_spec.py` (which Milestone 20's production implementation must satisfy identically).

---

## 2. Previous Architecture vs. New Architecture

### 2.1 Previous (VoiceCare v1)
- **Transport:** Half-duplex `POST /api/v1/sessions/{session_id}/voice` (multipart upload + Base64 MP3 in JSON `VoiceTurnResponse`).
- **Concurrency:** `OrchestratorGraph.run_turn()` holds `lock:session:{session_id}` (`15s` TTL) across `load_session → GroqIntentClassifier → sub-agent → persist_session`, which would block mid-turn barge-in and return `409 SessionLockTimeoutError` to concurrent typed OTP submissions if held during streaming LLM/TTS.
- **LLM Output:** `GroqIntentClassifier` is the only LLM call (non-streaming JSON); sub-agents return static templates.

### 2.2 New (VoiceCare v2.0 Protocol Design)
- **Transport:** Full-duplex `WS /api/v1/sessions/{session_id}/stream` alongside unchanged v1 REST endpoints.
  - Raw **16-byte big-endian binary frames** (`!BBBBIII`) for PCM16 uplink/downlink audio (zero-copy SIMD-aligned payload, no 33% Base64 expansion).
  - UTF-8 **JSON text frames** (`<= 32 KiB`) for lifecycle, transcripts, VAD, LLM tokens, agent structured results, barge-in cancellation, and latency waterfall metrics.
- **Concurrency:** **3-phase Redis lock split** (`Phase 1` unlocked read + classify → `Phase 2` short-locked ~10–30 ms re-read + optimistic version check + route re-eval + sub-agent + Lua CAS save → `Phase 3` unlocked LLM/TTS streaming) + `ActiveStreamRegistry` cancelling active WS OTP prompts on REST OTP verify/resend.
- **LLM Policy:** **Tier 1** strictly deterministic verbatim for Auth/OTP/transactional mutations/errors/goodbye; **Tier 2** grounded `GroqResponseStreamer` SSE (`stream=True`, zero tool calling) for read-only domain queries and clarifications.

---

## 3. Technical Decisions

| # | Decision | Rationale | Alternatives Considered | Trade-Offs | Failure Mode |
|---|---|---|---|---|---|
| 1 | 16-byte BE header (`!BBBBIII`) + LE PCM16 payload | Exact 4-byte field alignment, 16-byte payload offset for zero-copy `Int16Array`/`np.frombuffer`, unambiguous network byte order for header | JSON+Base64 (`+33%` size + parse jitter); 8-byte header (no `ts_ms` or `generation_id`) | 16 B overhead per 1024 B (32 ms @ 16 kHz) = `1.56%` | Truncated/malformed/reserved-flag frames explicitly rejected |
| 2 | Monotonic `generation_id` fence (never reused) | Single integer catches stale chunks at backend producer, downlink queue, and browser player | Boolean `is_cancelled` (vulnerable to rapid back-to-back barge-in races) | Requires `uint32` tracking across tasks & client | Stale frames silently dropped; cannot resume old audio |
| 3 | Dual-Mode Tier 1 / Tier 2 LLM policy | Guarantees zero hallucination of OTP, refund amounts, ticket IDs, or unconfirmed cancellations while delivering real LLM TTFT on read-only queries | Always stream LLM (unsafe for OTP/mutations); fake-chunk templates (dishonest) | Two explicit execution paths to maintain & test | Tier 2 timeout/error falls back verbatim to `customer_response` |
| 4 | 3-phase Redis lock split + Lua CAS (`state_version`) | Prevents `409` contention during barge-in & typed OTP submit without sacrificing single-writer integrity | Hold mutex across stream (breaks barge-in & OTP); lock-free blind overwrites (lost auth updates) | Requires optimistic conflict handling (`turn.superseded`) | Concurrent auth change ALWAYS wins; stale turn aborts cleanly |
| 5 | `ActiveStreamRegistry` hook on REST OTP endpoints | Eliminates overlapping audio when user types OTP mid-prompt | Rely on client-only stop (server keeps generating/billing TTS) | In-process for single worker; needs Redis Pub/Sub (`ws:ctrl:{session_id}`) for multi-worker scale | Documented multi-worker extension point in `STREAMING_PROTOCOL.md` |
| 6 | Flag `0x08` (`FLAG_EXT_HEADER`) reserved + rejected in v2.0 | Clean TLV forward-compatibility without bumping major version | Unversioned ad-hoc fields | Rejects unnegotiated extensions until negotiated in `session.ready` | Fails closed (`unsupported_extension`) |

---

## 4. Files Created & Modified

### 4.1 Files Created
| Filepath | Purpose |
|---|---|
| `docs/STREAMING_PROTOCOL.md` | Normative VoiceCare v2.0 protocol specification (binary framing, JSON catalog, hex vectors, lifecycles, Tier 1/2 LLM policy, 4-layer barge-in, 3-phase Redis lock split + Lua CAS, failure matrix) |
| `backend/tests/test_streaming_protocol_spec.py` | Self-contained normative reference implementation + `42` parametrized unit tests verifying all binary vectors, negative validations, sequence/generation fencing, JSON envelope, optimistic version validation, and Tier 1/2 policy |
| `docs/milestones/19-streaming-protocol-and-session-design.md` | This Milestone 19 technical record |

### 4.2 Files Modified
| Filepath | Change |
|---|---|
| `docs/PROJECT_STATUS.md` | Preserved v1 `17/17` table; added VoiceCare v2 tracker (`M18`–`M35`) with `M18` & `M19` completed, updated current position & references |

### 4.3 Application Code Modified
- **None.** `backend/app/` and `frontend/src/` remain 100% untouched pending Milestone 19 review and Milestone 20 approval.

---

## 5. Normative Reference Classes & Functions (`backend/tests/test_streaming_protocol_spec.py`)

> Milestone 20's production `backend/app/services/streaming/protocol.py` must match these signatures and invariants verbatim.

| Symbol | Parameters | Return Value | Responsibility |
|---|---|---|---|
| `pack_binary_frame(...)` | `frame_type, codec, generation_id, seq, ts_ms, payload, flags=0, version=0x02` | `bytes` | Pack 16-byte BE header + payload and validate invariants round-trip |
| `unpack_binary_frame(raw, *, ext_header_negotiated=False)` | `raw: bytes`, `ext_header_negotiated: bool` | `BinaryAudioFrame` | Decode & enforce all 13 binary framing rules; raise `ProtocolValidationError(code, message)` |
| `SequenceTracker.observe(seq)` | `seq: int >= 1` | `bool` | Per-direction gap accounting (`dropped_count`) and late/duplicate rejection (`out_of_order_count`) |
| `GenerationFence` | `initial: int = 0` | `advance() -> int`, `allows(gen) -> bool` | Monotonic cancellation fence rejecting stale audio chunks (`gen != active`) |
| `validate_json_envelope(raw_text)` | `raw_text: str` | `dict[str, Any]` | Enforce `<= 32 KiB`, valid JSON object, `v == 2`, required fields, non-bool integer types |
| `validate_optimistic_commit(base, latest)` | `base, latest: SessionSnapshotMeta` | `tuple[bool, str, Optional[int]]` | Abort on deleted/ended, auth transition, or newer turn; rebase on benign history-patch-only bump |
| `resolve_effective_response_mode(...)` | `requested_mode, route, intent, sub_action, agent_name, status` | `"llm_stream" \| "deterministic"` | Force Tier 1 deterministic verbatim for Auth/OTP/mutations/errors; allow Tier 2 SSE streaming for read-only & fallback |

---

## 6. Execution Flow Diagrams

See [docs/STREAMING_PROTOCOL.md](../STREAMING_PROTOCOL.md) for the complete normative diagrams:
- **Binary Header Bit Diagram:** Section 2.1 (`!BBBBIII`, 16-byte aligned).
- **Session & Turn State Machine (`stateDiagram-v2`):** Section 4.2 (`CONNECTING → READY → LISTENING → PROCESSING → SPEAKING → INTERRUPTING → ENDED → CLOSED`).
- **4-Layer Barge-In Cancellation Sequence (`sequenceDiagram`):** Section 6 (`Silero VAD → TurnCancellationToken → Downlink Fence → Browser 5 ms Ramp Flush`).
- **3-Phase Split-Lock Turn Execution & Concurrent OTP:** Sections 7.3–7.4 (`Unlocked Classify → Short-Locked CAS Commit → Unlocked Streaming`).

---

## 7. Baseline & Milestone 19 Verification Results (Observed)

### 7.1 Environment Provisioning
- Started dev containers via `docker compose -f docker-compose.dev.yml up -d`: `voicecare-postgres-dev` (`5433`, healthy) and `voicecare-redis-dev` (`6379`, healthy).
- Created Python `3.12.16` venv at `backend/.venv` via `uv` and installed all `60` packages from `backend/requirements.txt` (including `websockets==17.4`, already pulled via `uvicorn[standard]`).
- Ran `PYTHONPATH=backend backend/.venv/bin/python -m app.db.seed`:
  `Seed complete: {'customers': 3, 'orders': 6, 'complaints': 1, 'refunds': 2}`.
- Installed frontend deps via `npm ci` (`92` packages added; note npm reported 6 dev-dependency audit alerts — zero production changes made in M19).

### 7.2 Exact Test Results
| Suite | Command | Result | Duration | Notes |
|---|---|---|---|---|
| **v1 Frontend Baseline** | `npm test` (`frontend/`) | **`24 passed (24)`** | `800 ms` | `qaAudit.test.js` (`10`), `voiceApi.test.js` (`14`) |
| **v1 Backend Baseline** | `.venv/bin/pytest -v` (`backend/`) | **`110 passed, 1 skipped`** | `33.43 s` | `test_groq_whisper_live_smoke` **PASSED** live (`$GROQ_API_KEY` active); `test_elevenlabs_tts_live_smoke` **SKIPPED** (`ELEVENLABS_API_KEY` unset) |
| **Full Backend + M19 Protocol Spec** | `.venv/bin/pytest -v` (`backend/`) | **`152 passed, 1 skipped`** | `20.03 s` | All `110` v1 tests + **`42` new M19 protocol spec cases** passed (`0` failed) |

---

## 8. Remaining Risks & Open Items Carrying Into M20–M25

1. **Multi-worker stream cancellation:** `ActiveStreamRegistry` handles single-process FastAPI deployments cleanly; multi-worker Gunicorn/Uvicorn requires Redis Pub/Sub (`ws:ctrl:{session_id}`) before horizontal scaling.
2. **Clock skew in browser-to-server TTFA / barge-in measurements:** Mode A benchmark loopback uses a single monotonic clock; live browser mode must compensate clock offset via `ping`/`pong` RTT/2 and report residual uncertainty transparently.
3. **Client echo cancellation variance:** Laptop speakers without headphones can defeat software AEC and trigger false Silero VAD barge-in; M22 must test configurable thresholds and debounce under real acoustic echo & noise (never assuming a fixed 64 ms works universally).
4. **Silero VAD ONNX licensing & acquisition:** Verify Silero VAD v5 ONNX license/pinning and container RSS memory footprint explicitly in M22 before bundling.
5. **Groq free-tier rate limits:** Live `test_groq_whisper_live_smoke` succeeded, but QA previously observed transient `429` limits under `0.4s` pacing; M23/M30 must pace requests cleanly and handle fallbacks gracefully.
6. **Missing live provider keys:** `ELEVENLABS_API_KEY`, `SARVAM_API_KEY`, and `SMALLEST_API_KEY` remain unset (`Blocked (missing API key)` until provided).
7. **Frontend `npm ci` audit notice:** `npm ci` flagged 6 vulnerabilities in the lockfile (likely dev deps like `esbuild`/`vite` — verify `npm audit --omit=dev` separately when modifying frontend in M26/M32 without altering v1 unexpectedly in M19).

---

## 9. Security Implications

- Pre-accept WS checks enforce `Origin` allowlist (`4003`), Redis session existence (`4004`), and concurrency caps (`4029`).
- Protocol strictly caps binary frames (`64 KiB`) and JSON frames (`32 KiB`), forbids MP3 on uplink, rejects reserved/unnegotiated header flags, and enforces `generation_id == 0` on uplink and `>= 1` on downlink.
- Optimistic version check ensures **concurrent typed OTP verify/resend/lockout always wins** over any in-flight voice turn; Tier 1 policy forces verbatim deterministic output on Auth/OTP/transactional flows so `GroqResponseStreamer` cannot bypass authorization, leak redacted fields, or hallucinate transaction confirmation.
- Rapid `response.cancel` spam is rate-limited (`10` cancels / `5 s`).
- Zero secrets appear in any M19 documentation or test vector file.

---

## 10. Next Milestone & Recommended Model Allocation

- **Next Milestone:** `Milestone 20 — WebSocket Audio Ingestion & Session Manager` (`docs/milestones/20-websocket-audio-ingestion.md`).
  - Scope: `backend/app/services/streaming/protocol.py` (satisfying all `42` M19 spec tests), `backend/app/contracts/session_contracts.py` (`state_version: int = 0` + Redis Lua CAS in `session_store.py`), `backend/app/services/streaming/session_manager.py` (bounded queues, `SequenceTracker`, `GenerationFence`, `ActiveStreamRegistry`, ping/pong heartbeat), `backend/app/api/routes/ws_voice.py` (`WS /api/v1/sessions/{id}/stream`), `backend/app/core/config.py` + `logging.py` ContextVars, and WS integration tests.
- **Recommended Gemini Allocation:** Primary: `Gemini Helium` (`Medium`, `High` if available) for focused multi-file implementation & tests; Independent Review: `Gemini Neon` (`Medium`) on Redis CAS + WS lifecycle cleanup.
- **Pending User Action:** Confirm M18–M19 review (and whether to commit M18+M19 with Conventional Commits now) before starting M20 code edits.
