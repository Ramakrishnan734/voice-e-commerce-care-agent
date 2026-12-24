# Milestone 18: Streaming Architecture Analysis & Phase 0 Reconnaissance (VoiceCare v2)

> **Status:** Complete (Documentation Only — Zero Application Code Modified)
> **Date:** `2026-12-23`
> **Phase:** Phase 0 — Repository Reconnaissance
> **Baseline Commit:** `f3723c9` (`main`, clean working tree, synchronized with `origin/main`)
> **Model Allocation (Milestone 18):** Primary: `Gemini Neon` (`Medium` — currently visible selector tier) / Review: `Gemini Carbon` (`Medium`) — *see Section 13 for full Gemini-only & specialized-agent allocation plan.*

---

## 1. Objective

Perform a complete, evidence-based architectural audit of the existing **VoiceCare v1** repository before modifying any code, to plan the incremental evolution into **VoiceCare v2** — a production-oriented, full-duplex streaming voice agent with:

1. Continuous bidirectional WebSocket audio (`16 kHz` mono PCM16 uplink, chunked audio downlink).
2. Silero VAD (ONNX) speech onset / endpointing and true end-to-end barge-in (`< 150 ms` target cessation of playback).
3. Genuine streaming STT → streaming LLM → sentence/clause buffer → streaming TTS pipeline (`700–800 ms` aspirational audible TTFA target).
4. Live per-stage latency waterfall instrumentation and structured correlation logs.
5. Pluggable Indian voice provider matrix (Groq Whisper, Sarvam Saaras, Sarvam Bulbul, Smallest.ai Lightning, ElevenLabs).
6. Reproducible 30–50 utterance Tamil-English / Tanglish evaluation suite (WER, CER, intent-routing accuracy, failure taxonomy) and 50-call latency benchmark with transparent cost-per-minute analysis.
7. Security hardening, regression protection for all existing e-commerce + typed-OTP workflows, and HTTPS/WSS deployment readiness.

**Non-negotiable Phase 0 rule:** Zero application code, tests, dependencies, Dockerfiles, Nginx configs, or `docs/PROJECT_STATUS.md` are modified in this milestone.

---

## 2. Repository & Environment Baseline (Verified)

### 2.1 Git State
- **Workspace path (remote VM):** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent`
- **Remote origin:** `https://github.com/Ramakrishnan734/voice-e-commerce-care-agent`
- **Branch:** `main` (tracking `origin/main`, up to date)
- **Working tree at reconnaissance start:** Clean (`nothing to commit, working tree clean`)
- **HEAD commit:** `f3723c9` (`docs(portfolio): add architecture walkthrough, demo guide, interview prep, and readiness report`)
- **Prior QA remediation commit:** `a2f6935` (`fix(qa): resolve concurrency, DB resilience, call-lifecycle, mic-lock, and accessibility defects`)
- **Prior milestone state:** All `17 / 17` v1 milestones (`docs/milestones/01`–`17`) and the 5-phase QA Audit (`docs/QA_TEST_REPORT.md`: `167 / 171` passed, `0` failed, `4` blocked by headless browser / unprovisioned cloud scope) are complete.

### 2.2 Toolchain & Runtime Environment (Remote VM)
| Component | Observed State | Notes |
|---|---|---|
| Python | `3.12.16` | Matches `backend/pyproject.toml` (`>=3.12,<3.13`) |
| Node.js | `v22.23.5` | Compatible with Vite 5.4 / Vitest 2.1 |
| Docker | `29.10.0` (daemon `UP`) | Build/smoke tests available locally |
| Package tools | `/opt/pipx/bin/uv`, `/opt/pipx/bin/pytest` | `uv` ready for fast venv creation |
| `backend/.venv` | Not yet initialized (`NONE`) | Create before M20 baseline pytest run |
| `frontend/node_modules` | Not yet initialized (`NONE`) | Run `npm install` before M20 baseline Vitest run |

### 2.3 Provider API Key Presence (Values Never Printed)
| Environment Variable | VM Status | Affected Providers |
|---|---|---|
| `GROQ_API_KEY` | **SET** | Groq Whisper STT (`whisper-large-v3-turbo`), Groq LLM (`qwen/qwen3.8-27b`) |
| `ELEVENLABS_API_KEY` | **UNSET** | ElevenLabs TTS (`eleven_flash_v2_5`, `eleven_v4_turbo`) |
| `SARVAM_API_KEY` | **UNSET** | Sarvam Saaras v4 STT, Sarvam Bulbul v4 Flash/v3 TTS |
| `SMALLEST_API_KEY` | **UNSET** | Smallest.ai Waves Lightning v3.1 Pro TTS |
| `DEEPGRAM_API_KEY` | **UNSET** | Optional comparison STT provider |

> **Honesty invariant:** Any provider without a live API key in the execution environment will have its real protocol adapter implemented and unit-tested with mocked transports (`httpx.MockTransport` / mocked WS servers), and will be reported explicitly as **`Blocked (missing API key)`** in live benchmark reports — never silently substituted or fabricated.

### 2.4 Existing Test Suite Inventory
Static count via repository scan:
- **Backend (`backend/tests/`):** `108` test functions across `14` files (`111` pytest test cases including parametrizations, as recorded in `docs/PROJECT_STATUS.md` and `docs/QA_TEST_REPORT.md`):
  - `test_auth_agent.py` (`8`), `test_complaint_agent.py` (`8`), `test_e2e_scenarios.py` (`9`), `test_health.py` (`7`), `test_orchestrator.py` (`9`), `test_order_agent.py` (`10`), `test_otp_foundation.py` (`8`), `test_otp_security.py` (`11`), `test_qa_audit.py` (`11`), `test_refund_agent.py` (`6`), `test_session_store.py` (`2`), `test_stt.py` (`8`), `test_tts.py` (`5`), `test_voice_endpoint.py` (`6`).
- **Frontend (`frontend/src/api/`):** `24` Vitest test cases (`14` in `voiceApi.test.js`, `10` in `qaAudit.test.js`).

---

## 3. Previous Architecture (VoiceCare v1 — Audited)

### 3.1 Existing File & Module Inventory
- **Backend Entry & Config:**
  - `backend/app/main.py` — `create_app()` FastAPI factory with `lifespan` wiring SQLAlchemy async engine/session factory, Redis client, `RedisSessionStore`, `GroqIntentClassifier`, 4 repositories, 4 stateless sub-agents, `OrchestratorGraph`, `STTService`, `TTSService`, `OTPDeliveryService`, CORS, and `request_context_middleware` (`X-Request-ID`, `X-Session-ID`).
  - `backend/app/core/config.py` — Pydantic v2 `Settings` (`get_settings()`), `validate_security_config()` fail-fast guard blocking `OTP_DELIVERY_PROVIDER=mock`, placeholder/short `OTP_SECRET_KEY`, or blank Twilio credentials when `APP_ENV=production`.
  - `backend/app/core/logging.py` — `JsonFormatter` with `ContextVar` correlation (`request_id_ctx`, `session_id_ctx`), `sanitize_log_text()`, `sanitize_log_payload()`, and `mask_mobile_number()` redacting API keys, OTPs, and Indian/10-digit/3-3-4 phone numbers.
- **API Routes (`backend/app/api/routes/`):**
  - `health.py` — `GET /health` checking Postgres (`SELECT 1`) and Redis (`PING`).
  - `sessions.py` — `POST /api/v1/sessions` (`201`), `DELETE /api/v1/sessions/{session_id}` (`200`).
  - `voice.py` — `POST /api/v1/sessions/{session_id}/voice` (multipart `audio`, bounded read `max_audio_bytes + 1`, returning `VoiceTurnResponse`).
  - `auth.py` — `POST /api/v1/sessions/{session_id}/auth/otp/verify` (`VerifyOTPRequest`, strict `^[0-9]{6}$`), `POST /api/v1/sessions/{session_id}/auth/otp/resend`.
  - `dev_otp.py` — `GET /api/v1/dev/otp/{session_id}` (mounted only when `is_dev_mock_otp_allowed` is `True`).
- **Contracts (`backend/app/contracts/`):**
  - `agent_contracts.py` — `ExtractedEntities`, `OTPChallengeSnapshot`, `AuthContext`, `ConversationTurn`, `ConversationContextSnapshot`, `AuthUpdate`, `ContextUpdates`, `AgentError`, `AgentInput`, `AgentOutput`, `BaseSubAgent`.
  - `session_contracts.py` — `OTPChallengeState`, `SessionAuthState`, `SessionContextState`, `SessionState` (includes `is_valid_otp_session()`).
  - `stt_contracts.py` — `STTFailureReason`, `STTResult`, `ValidatedAudio`, `AudioValidationError`, `STTProviderError`.
  - `voice_contracts.py` — `TTSResult`, `TTSProviderError`, `VoiceTurnResponse`.
- **Orchestrator & Sub-Agents (`backend/app/orchestrator/`, `backend/app/agents/`):**
  - `graph.py` — `OrchestratorGraph` compiling LangGraph `StateGraph(OrchestratorGraphState)` (`load_session` → `classify_intent` → conditional route → `otp_pending_guard` / `auth_required` / `auth_agent` / `order_agent` / `complaint_agent` / `refund_agent` / `fallback` / `goodbye` → `persist_session` → `END`), plus `verify_otp_for_session()` and `resend_otp_for_session()`.
  - `nodes.py` — `OrchestratorNodes`, `determine_route()`, `should_require_auth()`, `apply_auth_update()`, `execute_domain_agent()`.
  - `intent_classifier.py` — `IntentClassification`, `IntentClassifier` ABC, `GroqIntentClassifier` (non-streaming JSON-object Groq chat completion with 1-retry repair).
  - `state.py` — `OrchestratorResult`, `OrchestratorGraphState`.
  - `auth_agent.py` — Stateless 2-step OTP `AuthAgent` (strict anti-enumeration decoy challenges, HMAC-SHA256 verification, cooldown/resend/lockout).
  - `order_agent.py`, `complaint_agent.py`, `refund_agent.py` — Stateless deterministic sub-agents returning templated `customer_response` strings + `structured_data` (with backend redaction of `tracking_number`/`payment_status` on unauthenticated `order.track`).
- **Persistence & Session Store:**
  - `backend/app/db/models.py`, `session.py`, `seed.py`, `init.sql` — PostgreSQL 16 via SQLAlchemy 2.0 `asyncpg` (`pool_size=5`, `max_overflow=10`). 4 tables (`customers`, `orders`, `complaints`, `refunds`) + `complaint_ticket_seq`. Seeded with `3` customers (`CUST-101`–`103`), `6` orders (`ORD-1001`–`1006`), `1` complaint (`CMP-1001`), `2` refunds (`REF-5001`–`5002`).
  - `backend/app/repositories/` — `CustomerRepository`, `OrderRepository` (advisory-locked refund IDs, `CANCELLABLE_STATUSES`), `ComplaintRepository` (`FOR UPDATE` duplicate check), `RefundRepository` (SLA escalation).
  - `backend/app/services/session_store.py` — `RedisSessionStore` managing `session:{id}` (`1800s` sliding TTL), `lock:session:{id}` (`15s` TTL, Lua compare-and-delete release), `otp:rl:send:{mobile_hmac}`, `otp:rl:fail:{mobile_hmac}`.
  - `backend/app/services/redis_client.py` — `create_redis_client()`, `check_redis_health()`, `close_redis_client()`.
- **Speech Services (`backend/app/services/stt/`, `backend/app/services/tts/`):**
  - `stt/base.py` — `STTService` ABC with single method `transcribe(audio_bytes, filename, content_type) -> STTResult`.
  - `stt/audio_validator.py` — `AudioValidator` enforcing MIME whitelist (`webm`, `wav`, `mpeg`, `mp4`, `ogg`, `flac`) and byte bounds (`1024 B`–`10 MB`).
  - `stt/groq_whisper.py` — `GroqWhisperSTTService` (`whisper-large-v3-turbo`, `verbose_json` segment quality gates for empty/hallucination/silence/low-confidence) + `create_stt_service()`.
  - `tts/base.py` — `TTSService` ABC with single method `synthesize(text) -> TTSResult` + `sanitize_text_for_tts()`.
  - `tts/elevenlabs_tts.py` — `ElevenLabsTTSService` (`eleven_flash_v2_5`, `mp3_44100_128`, non-streaming `response.content` read, graceful fallback) + `create_tts_service()`.
- **Frontend (`frontend/src/`):**
  - `App.jsx` — Manages call state (`idle`, `listening`, `processing`, `speaking`, `error`, `ended`), `callTokenRef` + `AbortController` race guards, `OtpVerificationCard` state, `Audio` element playback, `AudioContext.createMediaElementSource` + `AnalyserNode` orb animation.
  - `hooks/useVoiceRecorder.js` — `MediaRecorder` capturing compressed `audio/webm;codecs=opus` chunks into memory and emitting one `Blob` only on `stop()`.
  - `api/voiceApi.js` — REST client (`checkHealth`, `startSession`, `sendVoiceTurn`, `verifyOtp`, `resendOtp`, `fetchDevMockOtp`, `endSession`, `base64ToAudioUrl`).
  - `components/` — `Header.jsx`, `VoiceOrb.jsx`, `CallControls.jsx`, `OtpVerificationCard.jsx`, `SupportContextStrip.jsx`, `ConversationTranscript.jsx`.
  - `utils/` — `otpHelpers.js`, `sessionContext.js`.
- **Deployment:**
  - `backend/Dockerfile` (`python:3.12-slim`, `uv pip install`, non-root `appuser`, runs `python -m app.db.seed && exec uvicorn ...`).
  - `frontend/Dockerfile` + `frontend/nginx.conf` (static Vite bundle + `/health` & `/api/` proxy; **no WebSocket upgrade headers**, `proxy_read_timeout 30s`, buffering on).
  - `docker-compose.yml` (4 containers: `postgres`, `redis`, `backend`, `frontend`) and `docker-compose.dev.yml` (`postgres` on `5433`, `redis` on `6379`).

### 3.2 Current Voice Interaction Lifecycle (Half-Duplex REST)

```text
[User presses Mic]
   │
   ▼
useVoiceRecorder.js (MediaRecorder buffers audio/webm;codecs=opus until manual Stop)
   │  (zero bytes sent while speaking)
   ▼
POST /api/v1/sessions/{session_id}/voice (multipart upload, max_audio_bytes + 1)
   │
   ▼
AudioValidator.validate() ──► GroqWhisperSTTService.transcribe() (full batch REST)
   │
   ▼
OrchestratorGraph.run_turn()
   └─ Holds lock:session:{id} for ENTIRE LangGraph run:
        load_session ──► GroqIntentClassifier (non-streaming JSON)
                     ──► deterministic sub-agent (Postgres query, templated text)
                     ──► persist_session (Redis SET)
   │
   ▼
ElevenLabsTTSService.synthesize() (waits for FULL MP3 response body)
   │
   ▼
Base64-encodes MP3 into VoiceTurnResponse JSON
   │
   ▼
frontend base64ToAudioUrl() ──► new Audio(blobUrl).play()
   │  (Mic button disabled during uiState === "processing" || "speaking")
   ▼
[User hears AI only AFTER entire pipeline completes]
```

**Observed v1 baseline latency (documented, not re-measured in this phase):**
- `1,464 ms` single live E2E turn recorded in `docs/PROJECT_STATUS.md` (Milestone 14).
- `1,800 ms`–`2,090 ms` live browser turns recorded in `docs/QA_TEST_REPORT.md`.
- Strictly **half-duplex**: `App.jsx` lines 419–427 block `handleMicClick()` whenever `uiState === "processing" || uiState === "speaking"`.

### 3.3 Critical Architectural Discovery: Zero LLM Response Generation in v1
A careful audit of `backend/app/orchestrator/intent_classifier.py` and `backend/app/agents/*.py` reveals:
- **`GroqIntentClassifier` is the ONLY LLM call in v1**, and it outputs structured routing JSON (`response_format={"type": "json_object"}`) — not customer-facing prose.
- All four sub-agents (`AuthAgent`, `OrderAgent`, `ComplaintAgent`, `RefundAgent`) execute deterministic PostgreSQL logic and return hardcoded/templated `customer_response` strings.
- **Architectural implication:** Blindly streaming `intent_classifier` JSON tokens to TTS would speak raw JSON (`{"intent": "order"...}`). Conversely, simply chunking static templated strings into fake `llm.token` events would violate Principle 3.4 (*No fake streaming*).
- **Solution:** Introduce a **Dual-Mode Grounded Streaming Architecture**:
  1. **Security-Critical Deterministic Path** (`auth_agent` anti-enumeration prompts, `otp_pending_guard`, `auth_required`, lockouts): stream exact verbatim deterministic text directly to `StreamingTTS` without LLM paraphrasing, preserving anti-enumeration and security guarantees.
  2. **Grounded Streaming LLM Path** (`order`, `complaint`, `refund`, `fallback` when `response_mode == "llm_stream"`): pass `AgentOutput.structured_data` + `AgentOutput.customer_response` + conversation language (`en` / `ta-en`) into a new `GroqResponseStreamer` (SSE `stream=True` token stream) that verbalizes a natural, grounded, concise spoken reply (never hallucinating prices, IDs, or statuses, never executing duplicate DB/tool calls). Feed tokens immediately into `SentenceClauseBuffer` → `StreamingTTSService`.
  3. **Toggleable Benchmark Mode** (`response_mode: "llm_stream" | "deterministic"`): allows comparing genuine LLM streaming TTFT + mid-LLM barge-in against zero-LLM-overhead templated responses.

### 3.4 Key Limitations Preventing Full-Duplex Streaming in v1
1. **Transport:** `POST /voice` is unary HTTP multipart/JSON — cannot send audio while receiving audio.
2. **Browser Capture:** `MediaRecorder` outputs compressed Opus/WebM containers only on `stop()` (or coarse chunk timeslices lacking standalone headers) instead of raw `16 kHz` PCM16 frames.
3. **Browser Playback:** `HTMLAudioElement` requires a complete blob, cannot seamlessly chain PCM chunks, and cannot guarantee `< 150 ms` queue flush with generation fencing.
4. **No VAD / Endpointing:** Relies on manual Start/Stop button taps; zero speech onset or interruption detection.
5. **Redis Mutex Scope:** `OrchestratorGraph.run_turn()` holds `lock:session:{id}` across the entire LLM + DB turn; in streaming mode, holding it across LLM/TTS generation would block concurrent barge-in or typed OTP verification (`409 SessionLockTimeoutError`).
6. **Batch-Only Speech ABCs:** `STTService` and `TTSService` lack capability discovery, streaming async iterators, cancellation hooks, and chunk-level latency metrics.
7. **Reverse Proxy:** `frontend/nginx.conf` lacks WebSocket upgrade headers, sets `proxy_read_timeout 30s`, and leaves buffering enabled.

---

## 4. What Can Be Reused vs. What Must Be Redesigned

| Component | Disposition | Rationale |
|---|---|---|
| `backend/app/agents/*.py` (`Auth`, `Order`, `Complaint`, `Refund`) | **REUSE untouched** | Tested, stateless, row-locked business logic & OTP anti-enumeration invariants |
| `backend/app/repositories/*.py` & `backend/app/db/*` | **REUSE untouched** | Atomic cancel+refund, advisory locks, `FOR UPDATE` duplicate checks, schema & seed |
| `backend/app/services/otp/*` & `api/routes/auth.py`, `dev_otp.py` | **REUSE untouched** | Typed-only HMAC OTP security contract (keep REST OTP keypad working mid-WS-call) |
| `backend/app/api/routes/voice.py` & `VoiceTurnResponse` | **REUSE untouched** | Backward-compatible REST path preserved alongside new WS endpoint |
| `backend/app/core/config.py`, `logging.py` | **EXTEND** | Add streaming/VAD/provider settings & `turn_id`/`response_id`/`generation_id` ContextVars |
| `backend/app/services/session_store.py` | **REUSE + tighten lock scope** | Keep single-writer Redis keys; never hold `lock:session:{id}` across LLM/TTS streaming |
| `backend/app/orchestrator/graph.py`, `nodes.py` | **EXTEND (non-breaking)** | Add split read/execute/persist streaming helper while preserving `run_turn()` |
| `backend/app/services/stt/base.py`, `groq_whisper.py` | **EXTEND** | Add `ProviderCapabilities` + `StreamingSTTService` ABC; keep batch `STTService` explicit |
| `backend/app/services/tts/base.py`, `elevenlabs_tts.py` | **EXTEND** | Add `StreamingTTSService` ABC + HTTP/WS streaming chunk delivery |
| `frontend/src/hooks/useVoiceRecorder.js` | **KEEP for REST fallback; ADD `useAudioStreamCapture.js`** | `AudioWorklet` PCM16 16 kHz 32 ms frame capture with AEC/NS/AGC |
| `frontend/src/App.jsx` audio playback | **REDESIGN (new `useStreamingAudioPlayer.js`)** | Web Audio `AudioBufferSourceNode` scheduler with 5 ms ramp stop & `generation_id` fencing |
| `frontend/nginx.conf` | **EXTEND** | Add WSS upgrade headers, `proxy_buffering off`, `proxy_read_timeout 300s` |

---

## 5. New Target Architecture (VoiceCare v2)

### 5.1 End-to-End Full-Duplex Streaming Pipeline

```mermaid
flowchart LR
    subgraph Browser["React Browser Client (HTTPS / WSS)"]
        MIC["Mic + AudioWorklet\n16 kHz Int16 PCM\n512 samples / 32 ms\n(AEC + NS + AGC)"]
        PLR["Web Audio Player\nAudioBufferSourceNode\n5 ms Ramp Flush\ngeneration_id Fence"]
        UI["VoiceCare v2 UI\nOrb + Live Transcript\nWaterfall + Provider Matrix"]
    end

    subgraph Edge["Nginx / Caddy TLS Proxy"]
        WSX["WSS Reverse Proxy\nUpgrade Headers\nproxy_buffering off"]
    end

    subgraph Backend["FastAPI Streaming Backend"]
        SM["StreamingSessionManager\nUplink + Downlink Tasks\nBackpressure + Auth"]
        VAD["SileroVADEngine (ONNX)\n32 ms Frame Scoring\nBarge-in + Endpointing"]
        STT["STT Router\nStreaming: Sarvam Saaras v4 WS\nEndpointed Batch: Groq Whisper"]
        ORCH["OrchestratorGraph\nShort Redis Lock Read/Write\nIntent Classify + Sub-Agents"]
        LLM["GroqResponseStreamer\nSSE stream=True\n(Deterministic for Auth/OTP)"]
        BUF["SentenceClauseBuffer\nPunctuation + Adaptive Flush"]
        TTS["TTS Router\nElevenLabs / Sarvam Bulbul\nSmallest Lightning (PCM)"]
        OBS["Latency Waterfall Tracker\nStructured JSON Logs\n+ Correlation IDs"]
    end

    subgraph Data["Existing Stores (Single Writer)"]
        PG[("PostgreSQL 16\nOrders/Complaints/Refunds")]
        RD[("Redis 7\nSession + OTP RL + Locks")]
    end

    MIC -- "Binary Frame (0x01 PCM16)" --> WSX --> SM
    SM --> VAD
    VAD -- "Speech Frames" --> STT
    STT -- "transcript.partial / final" --> ORCH
    ORCH <--> RD
    ORCH <--> PG
    ORCH --> LLM --> BUF --> TTS
    TTS -- "Binary Frame (0x02 Audio)" --> SM --> WSX --> PLR
    SM -- "JSON Control + Waterfall" --> WSX --> UI
    VAD -. "Speech Onset During AI Reply" .-> SM
    OBS -. "Timing Events" .-> SM
```

### 5.2 Concurrent Barge-In & Cancellation Flow (< 150 ms Target)

```text
  AI IS SPEAKING (generation_id = G, LLM/TTS tasks active, browser queue populated)
        │
        ▼
  User begins speaking ──► Browser AudioWorklet sends 32 ms PCM16 frames
        │
        ▼
  [Layer 1] SileroVADEngine (ONNX) detects speech onset
            (configurable threshold=0.5, barge_in_min_speech_frames=2 → 64 ms debounce)
        │
        ▼
  [Layer 2] StreamingSessionManager.cancel_active_response(reason="barge_in")
            ├─ Increment session.generation_id: G → G+1
            ├─ Set TurnCancellationToken.cancel_event (asyncio.Event)
            ├─ Cancel llm_task & tts_task (task.cancel())
            └─ Close active upstream HTTP/WS provider stream
        │
        ▼
  [Layer 3] Downlink Sender
            ├─ Immediately drop any queued frame where frame.generation_id < G+1
            └─ Send JSON control event: response.interrupted { cancelled_gen: G, active_gen: G+1 }
        │
        ▼
  [Layer 4] Browser Streaming Audio Player (useStreamingAudioPlayer.js)
            ├─ Bump activeGenerationId → G+1 (stale late packets discarded on arrival)
            ├─ Exponential gain ramp-down (5 ms) → AudioBufferSourceNode.stop() all active/scheduled nodes
            ├─ Clear pending PCM chunk queue immediately
            └─ Emit client playback-stop timestamp back for measured end-to-end barge-in latency
        │
        ▼
  New user utterance continues seamlessly into STT → Orchestrator → Fresh Response (G+1)
```

**Estimated Barge-In Latency Budget (Unmeasured Target — To Verify in M25):**
| Sub-Stage | Estimated Range | Notes |
|---|---|---|
| Silero VAD onset detection (`2 × 32 ms` frames) | `32–64 ms` | Tunable to 1 frame (`32 ms`) vs false-positive rate |
| Backend cancel propagation & WS enqueue | `5–15 ms` | In-process `asyncio.Event` + task cancel |
| WebSocket delivery (`response.interrupted`) | `5–30 ms` | Localhost/LAN vs regional WAN |
| Browser queue flush + 5 ms gain ramp stop | `2–10 ms` | Web Audio `AudioBufferSourceNode.stop()` |
| **Projected Total (Local / Low-RTT)** | **`~44–119 ms`** | **Target: `< 150 ms`** (end-to-end effective cessation) |

---

## 6. Proposed Hybrid WebSocket Protocol v2.0

**Endpoint:** `WS /api/v1/sessions/{session_id}/stream` (REST `/api/v1/sessions/{session_id}/voice` remains fully operational).

### 6.1 Binary Audio Frames (16-Byte Big-Endian Header + Raw Audio Payload)
Eliminates the `~33%` Base64 expansion and JSON parse/stringify overhead per 32 ms audio frame (`1024 B` raw Int16 PCM payload vs `~1.5 KB` JSON+Base64):

```text
Offset  Size    Field           Values
0       1 B     version         0x02
1       1 B     frame_type      0x01 = uplink PCM input | 0x02 = downlink TTS audio
2       1 B     codec           0x01 = pcm_s16le_16k | 0x02 = pcm_s16le_24k | 0x03 = mp3
3       1 B     flags           bit 0 (0x01) = end_of_stream
4       4 B     generation_id   uint32 BE (monotonic fence; 0 for uplink)
8       4 B     seq             uint32 BE (per-direction monotonic sequence)
12      4 B     ts_ms           uint32 BE (sender relative monotonic ms mod 2^32)
16+     var     payload         raw audio bytes (1024 B for 32 ms @ 16 kHz mono Int16)
```

### 6.2 JSON Control & Telemetry Frames
Common envelope:
```json
{
  "v": 2,
  "type": "<event_type>",
  "session_id": "uuid",
  "turn_id": "uuid-or-null",
  "response_id": "uuid-or-null",
  "generation_id": 3,
  "seq": 42,
  "ts_ms": 1734942000123,
  "payload": {}
}
```
Core events:
- **Session lifecycle:** `session.start`, `session.ready`, `session.config` (switch provider / `response_mode`), `ping`/`pong`, `session.error`, `session.end`.
- **Input & VAD:** `audio.input.end` (manual push-to-talk endpoint fallback), `vad.speech_start`, `vad.speech_end`.
- **STT:** `transcript.partial`, `transcript.final`.
- **Orchestrator & LLM:** `turn.agent_result` (carries `structured_data`, `status`, `otp_required` so `OtpVerificationCard` & `SupportContextStrip` work identically in v2), `llm.response_start`, `llm.token`, `llm.response_end`.
- **TTS & Cancellation:** `tts.audio_end`, `response.cancel` (client manual stop/barge-in), `response.interrupted` (server cancellation confirmation with `cancelled_generation_id`).
- **Observability:** `metrics.turn_waterfall` (exact stage timestamps & durations), `metrics.barge_in_ack` (client-reported actual playback stop timestamp).

---

## 7. Technical Decisions & Trade-Offs

| # | Decision | Selected | Alternatives Considered | Key Trade-Offs | Failure Behavior |
|---|---|---|---|---|---|
| 1 | Audio transport | Hybrid binary (16-byte header + raw PCM) + JSON control | JSON + Base64 audio; WebRTC | Binary WS avoids 33% overhead & WebRTC SFU/TURN complexity; slightly higher tail jitter on lossy mobile links than UDP WebRTC | Sequence gaps logged; WS auto-reconnect or REST fallback |
| 2 | VAD runtime | Silero VAD v5 on `onnxruntime` CPU (~80 MB) | PyTorch `silero-vad` (~2 GB); WebRTC VAD | Keeps Docker image small for EC2 `t3.small`/`t3.medium`; slightly higher accuracy than classic WebRTC energy VAD | Configurable fallback to manual `audio.input.end` if ONNX fails to load |
| 3 | LLM streaming | Dual-mode: `GroqResponseStreamer` (grounded SSE) for domain turns; deterministic verbatim for Auth/OTP | Streaming JSON classifier output; fake chunking templates | Preserves zero-hallucination OTP anti-enumeration & DB integrity while delivering real LLM TTFT + mid-LLM barge-in | Timeout/error falls back cleanly to `AgentOutput.customer_response` |
| 4 | Redis lock scope | Short read lock + unlock + compute + short write lock (optimistic turn version) | Holding `lock:session:{id}` across entire stream | Eliminates `409` lock contention during mid-turn barge-in and concurrent typed OTP keypad submits | Version mismatch discards stale turn commit cleanly |
| 5 | Browser capture & playback | Native `AudioWorklet` (16 kHz PCM16) + Web Audio `AudioBufferSourceNode` | `MediaRecorder`; `HTMLAudioElement`; `MediaSource` | True frame-level streaming, AEC/NS/AGC, O(1) click-free stop & queue flush, zero npm deps | Clear browser HTTPS/mic error copy + REST fallback preserved |
| 6 | Frontend visualization | Pure SVG latency waterfall + CSS animated orb | Chart.js / Recharts / D3 | Zero extra production npm deps (`0` vulnerabilities preserved) | Renders raw measurements only; shows `—` when unmeasured |

---

## 8. Provider Integration Feasibility Matrix (Official Docs Verified Dec 2026)

| Provider | Role | Model(s) | True Streaming API? | Language Coverage | Documented TTFB / Speed | Documented Pricing (Source Caveat) | VM Key Status |
|---|---|---|---|---|---|---|---|
| **Groq Whisper** | STT | `whisper-large-v3-turbo` (also `whisper-large-v3`) | **NO** — Batch REST multipart only (implemented as VAD-endpointed batch) | 99+ languages incl. Tamil | Unmeasured (v1 REST E2E included Groq STT) | `whisper-large-v3-turbo`: ~$0.04/hr (`$0.000667/min` per third-party Eden AI listing — verify on Groq Console); `whisper-large-v3`: `$0.111/hr` (GroqDocs) | **`GROQ_API_KEY` SET** |
| **Sarvam AI Saaras** | STT | `saaras:v4` | **YES** — Realtime WebSocket (`wss://`, 8/16 kHz PCM, true partials, `codemix`/`transcribe`/`translit`/`translate`) | 22 Indian languages + English | Unmeasured (needs key) | `₹0.49/min` PAYG, `₹0.45/min` Pro (Sarvam Docs, Dec 2026) | **`SARVAM_API_KEY` UNSET** |
| **Sarvam AI Bulbul** | TTS | `bulbul:v4-flash`, `bulbul:v3` | **YES** — REST, HTTP streaming & WebSocket streaming | 11 Indian languages incl. `ta-IN`, `en-IN` (200+ voices) | `< 250 ms` doc claim (unmeasured) | Starts at `₹20 / 10,000 chars` (`₹2 / 1,000 chars`, Sarvam Docs Dec 2026) | **`SARVAM_API_KEY` UNSET** |
| **Smallest.ai Waves** | TTS | `lightning_v3.1_pro` (`lightning_v3.1`) | **YES** — HTTP, SSE & WebSocket (`api.smallest.ai/waves/v1`, PCM 8/16/24/44.1 kHz) | 31 langs (10 Indic; confirm Tamil voice list via `/get_voices`) | `~200 ms` @ 40 concurrent (doc claim, unmeasured) | Standard plan pricing page (exact rate unverified from search snippets; check `smallest.ai/pricing`) | **`SMALLEST_API_KEY` UNSET** |
| **ElevenLabs** | TTS | `eleven_flash_v2_5` (current config), `eleven_v4_turbo` | **YES** — HTTP `/stream` & bidirectional WS `/stream-input` (`pcm_16000`) | 32–90+ languages | `~100 ms` doc claim for `eleven_v4_turbo` (unmeasured) | `$0.04 / 1K chars` for `eleven_v4_turbo` (Apidog Dec 2026 — verify tier & free-tier `pcm_16000` eligibility) | **`ELEVENLABS_API_KEY` UNSET** |
| **Groq LLM** | LLM | `qwen/qwen3.8-27b` (current config) | **YES** — OpenAI-compatible SSE `stream=True` | Multilingual incl. English/Tanglish | Unmeasured TTFT | Verify current Groq Console token rates before M30 cost table | **`GROQ_API_KEY` SET** |

> **Important:** Documented vendor claims are **not** VoiceCare v2 benchmark results. All actual latency, WER, CER, and cost numbers will come exclusively from M29–M31 executions.

---

## 9. Files Audited & Files Planned

### 9.1 Files Created in Milestone 18
- `docs/milestones/18-streaming-architecture-analysis.md` (this file).

### 9.2 Files Modified in Milestone 18
- **None** (strict Phase 0 documentation-only reconnaissance).

### 9.3 Major Existing Files Audited
| Filepath | Key Symbols Inspected |
|---|---|
| `backend/app/main.py` | `create_app()`, `lifespan`, `request_context_middleware` |
| `backend/app/core/config.py` | `Settings`, `validate_security_config()`, `effective_otp_secret_key()`, `get_settings()` |
| `backend/app/core/logging.py` | `JsonFormatter`, `sanitize_log_text()`, `sanitize_log_payload()`, `mask_mobile_number()` |
| `backend/app/api/routes/voice.py` | `process_voice_turn()`, `_build_voice_response()` |
| `backend/app/api/routes/sessions.py` | `create_session()`, `delete_session()` |
| `backend/app/api/routes/auth.py` | `verify_session_otp()`, `resend_session_otp()`, `VerifyOTPRequest` |
| `backend/app/api/routes/health.py` | `health_check()`, `HealthResponse` |
| `backend/app/api/routes/dev_otp.py` | `get_dev_mock_otp()`, `DevOTPResponse` |
| `backend/app/contracts/*.py` | `AgentInput`, `AgentOutput`, `SessionState`, `STTResult`, `TTSResult`, `VoiceTurnResponse` |
| `backend/app/orchestrator/graph.py` | `OrchestratorGraph`, `run_turn()`, `verify_otp_for_session()`, `resend_otp_for_session()` |
| `backend/app/orchestrator/nodes.py` | `OrchestratorNodes`, `determine_route()`, `should_require_auth()`, `execute_domain_agent()` |
| `backend/app/orchestrator/intent_classifier.py` | `IntentClassifier`, `GroqIntentClassifier`, `IntentClassification` |
| `backend/app/orchestrator/state.py` | `OrchestratorResult`, `OrchestratorGraphState` |
| `backend/app/agents/*.py` | `AuthAgent`, `OrderAgent`, `ComplaintAgent`, `RefundAgent` |
| `backend/app/services/session_store.py` | `RedisSessionStore`, `session_lock()`, `acquire_session_lock()`, OTP RL helpers |
| `backend/app/services/redis_client.py` | `create_redis_client()`, `check_redis_health()`, `close_redis_client()` |
| `backend/app/services/stt/*.py` | `STTService`, `AudioValidator`, `GroqWhisperSTTService`, `create_stt_service()` |
| `backend/app/services/tts/*.py` | `TTSService`, `ElevenLabsTTSService`, `sanitize_text_for_tts()`, `create_tts_service()` |
| `backend/app/db/models.py`, `session.py`, `seed.py` | `Customer`, `Order`, `Complaint`, `Refund`, `complaint_ticket_seq`, `seed_database()` |
| `backend/app/repositories/order_repository.py` | `OrderRepository`, `normalize_order_id()`, `CANCELLABLE_STATUSES` |
| `frontend/src/App.jsx` | `App`, `handleMicClick`, `playResponse`, `applyTurnOutcome`, `callTokenRef` |
| `frontend/src/hooks/useVoiceRecorder.js` | `useVoiceRecorder`, `pickSupportedMimeType` |
| `frontend/src/api/voiceApi.js` | `sendVoiceTurn`, `verifyOtp`, `resendOtp`, `fetchDevMockOtp`, `base64ToAudioUrl` |
| `frontend/src/components/*.jsx` | `Header`, `VoiceOrb`, `CallControls`, `SupportContextStrip`, `ConversationTranscript` |
| `frontend/src/utils/otpHelpers.js`, `sessionContext.js` | `deriveOtpUiState`, `extractSupportContext`, `classifyMessageCategory` |
| `docker-compose.yml`, `docker-compose.dev.yml`, `backend/Dockerfile`, `frontend/nginx.conf`, `.env.example` | Container topology, Nginx proxy limits, production guards |

### 9.4 Planned New Modules (Milestones 19–34 — Not Yet Created)
- **Backend Streaming Core:** `backend/app/contracts/streaming_contracts.py`, `backend/app/api/routes/ws_voice.py`, `backend/app/services/streaming/{protocol,session_manager,cancellation,vad,sentence_buffer,llm_streamer,latency_tracker}.py`.
- **Provider Adapters:** `backend/app/services/stt/{capabilities,endpointed_batch,sarvam_saaras}.py`, `backend/app/services/tts/{capabilities,sarvam_bulbul,smallest_lightning}.py` + streaming additions to `elevenlabs_tts.py`.
- **Evaluation & Benchmarks:** `benchmarks/{dataset,scripts,reports}/` (Tanglish audio manifest, SNR noise mixer, WER/CER/intent evaluator, 50-call WS benchmark runner, cost calculator).
- **Frontend Streaming & Dashboard:** `frontend/public/worklets/pcm16-capture-worklet.js`, `frontend/src/hooks/{useAudioStreamCapture,useStreamingAudioPlayer,useVoiceStreamSocket}.js`, `frontend/src/components/{LatencyWaterfall,ProviderSelector,BenchmarkDashboard}.jsx`.

---

## 10. Dependencies, Testing Strategy & Effort Estimates

### 10.1 Expected New Dependencies
- **Backend (`backend/requirements.txt`):**
  - `websockets>=14.0` (upstream Sarvam/ElevenLabs/Smallest WS clients; FastAPI/Uvicorn already support inbound WS via `uvicorn[standard]`).
  - `onnxruntime>=1.20.0` + `numpy>=1.26.0` (Silero VAD v5 ONNX CPU inference — avoids PyTorch ~2 GB bloat).
  - `jiwer>=3.0.0` (standard WER/CER computation).
  - Pure-NumPy / `wave` DSP for SNR-calibrated noise augmentation (avoids unnecessary heavy audio libs unless resampling requires `soxr`/`scipy`).
- **Frontend (`frontend/package.json`):**
  - **Zero** new runtime npm dependencies planned (uses native browser `AudioWorklet`, `AudioContext`, `WebSocket`, and pure SVG).

### 10.2 Baseline Verification Plan (Execute Before M20 Edits)
1. Start dev dependencies: `docker compose -f docker-compose.dev.yml up -d`.
2. Initialize Python 3.12 virtualenv via `uv` and install `backend/requirements.txt`.
3. Run `PYTHONPATH=. backend/.venv/bin/python -m app.db.seed`.
4. Run existing backend pytest (`111` tests) and frontend Vitest (`24` tests) to confirm green baseline.
5. Verify `/health` returns `200 {"status":"ok","postgres":"ok","redis":"ok"}`.

### 10.3 Benchmarking & Tanglish Evaluation Strategy (M29–M30)
- **Dataset:** 30–50 original utterances spanning order tracking, cancellation, complaints, refunds, product inquiries, safe synthetic OTP/phone prompts, English numerals, self-corrections, and hesitations — tagged with Tamil/English code-switch markers, expected intent, and expected entities.
- **Noise Conditions:** Clean, moderate SNR (`15 dB`), stronger SNR (`5 dB`), speed perturbations (`0.85x`, `1.15x`) with documented realistic background noise sources (traffic/cafe/fan — not claiming white noise equals real Indian acoustics).
- **Metrics:** Normalized WER, CER (reporting aggregate + Tamil/English breakdown), Intent-Routing Accuracy (`Audio → STT → LangGraph Intent Classifier`), and 10-category failure taxonomy.
- **50-Call Benchmark:** Mode A (controlled prerecorded replay for apples-to-apples provider comparison) + Mode B (live mic testing). Emits raw JSON, turn-level CSV, Markdown report, p50/p95/avg/min/max, failure/timeout/cancellation counts, and transparent cost-per-minute formula.

### 10.4 Estimated Engineering Effort (M18–M35)
| Phase | Milestones | Est. Effort |
|---|---|---|
| Phase 0–1: Analysis & Protocol Design | M18–M19 | `6–8 hrs` |
| Phase 2–3: WebSocket Audio + Silero VAD + Barge-In | M20, M22, M25, M26 | `24–32 hrs` |
| Phase 4–5: Streaming STT, LLM, Sentence Buffer & TTS | M21, M23, M24 | `20–26 hrs` |
| Phase 6: Provider Matrix Adapters | M28 | `8–12 hrs` |
| Phase 7: Latency Waterfall, Tanglish Eval & 50-Call Benchmark | M27, M29, M30, M31 | `16–22 hrs` |
| Phase 8–10: Security Hardening, E2E, HTTPS/WSS, Portfolio | M32, M33, M34, M35 | `12–16 hrs` |
| **Total Estimated Effort** | **M18–M35** | **`~86–116 hrs`** |

---

## 11. Known Limitations & Major Technical Risks

1. **Acoustic Echo / Self-Interruption Risk:** Speaker audio bleeding into mic triggers false barge-in. *Mitigation:* Browser `echoCancellation: true`, configurable Silero VAD threshold + 2-frame debounce (`64 ms`), optional echo-suppression cooldown window after playback start.
2. **Groq Whisper Batch Latency:** Groq Whisper lacks native WS partial streaming; VAD endpointing introduces silence-wait latency (`300–600 ms` typical) before batch upload. *Mitigation:* Document explicitly as `endpointed_batch`; compare honestly against true-streaming Sarvam Saaras v4 WS when key is supplied.
3. **Provider Free-Tier Rate Limits & Format Restrictions:** Previously observed Groq free-tier rate limits under `0.4s` burst pacing (`docs/QA_TEST_REPORT.md`); ElevenLabs free tier may restrict `pcm_16000` vs MP3. *Mitigation:* Adaptive pacing in benchmark runner, explicit MP3/PCM capability flags, honest blocker reporting.
4. **TTFA Target Feasibility Over WAN:** `700–800 ms` audible TTFA is aggressive when combining VAD endpointing (`180–300 ms`) + batch STT (`200–350 ms`) + LLM TTFT + TTS TTFB (`100–250 ms`) + browser scheduling. *Mitigation:* Measure every component separately, optimize clause buffering & endpointing aggressiveness, report actual p50/p95 honestly rather than overclaiming.
5. **Cancellation Race Conditions & Zombie Tasks:** Upstream HTTP/WS streams or late queued chunks leaking into the next turn. *Mitigation:* Monotonic `generation_id` checked at backend producer, downlink sender, and browser playback scheduler + `asyncio.Task` cancellation + explicit unit/barge-in tests for all 10 interruption scenarios.
6. **Code-Switching Script Mismatch:** STT may output Tamil Unicode script, Romanized Tanglish, or translated English, shifting `GroqIntentClassifier` accuracy. *Mitigation:* Evaluate `transcribe` vs `codemix` modes where supported and track intent-routing accuracy separately from WER/CER.
7. **Reverse-Proxy WS Buffering/Timeouts:** Default Nginx `proxy_read_timeout 30s` and buffering break full-duplex streams. *Mitigation:* Dedicated WSS location block tested through Dockerized Nginx before cloud deploy.
8. **Missing API Keys in Current VM:** `ELEVENLABS_API_KEY`, `SARVAM_API_KEY`, and `SMALLEST_API_KEY` are unset right now; live benchmarks for those providers remain blocked until keys are configured.

---

## 12. Security Implications (Streaming Attack Surface Review)

New vectors introduced by full-duplex WebSockets (to be hardened in M20 & M32):
- **Cross-session hijacking / eavesdropping:** Validate active Redis `session_id` before `websocket.accept()`; bind socket strictly to one session; enforce Origin allowlist (`CORS_ORIGINS`).
- **Unbounded buffering / DoS:** Strict binary frame size cap (e.g., `<= 64 KB` per chunk), bounded `asyncio.Queue` with drop/backpressure policy, max concurrent WebSocket sessions cap, max session/idle duration timeouts, per-message rate limiting.
- **Malformed binary frames:** Validate protocol version (`0x02`), header length (`>= 16 B`), `codec`, and even byte length for Int16 PCM before passing to Silero VAD.
- **Cancellation abuse:** Throttle rapid `response.cancel` spam; ensure cancelled tasks always close upstream HTTP/WS handles (`finally`).
- **PII / OTP safety:** Never accept spoken OTPs (preserve `otp_pending_guard` verbatim in WS pipeline); redact 10-digit/3-3-4 phone numbers & API keys from logs/transcripts; never expose provider keys to React client; retain zero raw audio on disk in production unless explicitly opted into benchmark mode.

---

## 13. Gemini-Only Model Allocation Plan (Zero Claude Dependency)

### 13.1 Antigravity Runtime Mapping & Selector Constraints
- **Currently visible Gemini selector entries offer `Medium`.** Do **not** assume `High` or `Extra High` can be selected; `Medium` is the concrete baseline across all Gemini models (`Gemini Neon`, `Gemini Carbon`, `Gemini Helium`, `Gemini Hydrogen`, `Orchestrator (Neon)`, `Orchestrator (Carbon)`). Any `High` or `Extra High` recommendation below applies **only if exposed in the selector**.
- This environment runs in **Orchestrator Plan/Execute mode** (planning turn on strong Gemini reasoning model; execution turn handed off via `exit_plan_mode`) with specialized subagents (`research`, `browser`, `ai-architect`, `performance-optimizer`, `deployment-expert`, `self`).
- Note: `invoke_subagent` accepts `inherit | flash_lite | flash | pro` rather than explicit `Neon`/`Carbon`/`Helium`/`Hydrogen` model selectors. All milestones run with **zero dependency on Claude**.

### 13.2 Milestone-by-Milestone Allocation Matrix (`Medium` Baseline)
| Milestone | Focus | Primary Gemini Model | Thinking Level (Baseline / If Available) | Independent Review | Specialized Agent | Quota Intensity |
|---|---|---|---|---|---|---|
| **18** | Streaming architecture analysis | Gemini Neon | `Medium` | Gemini Carbon (`Medium`) | `research` | Medium |
| **19** | Streaming protocol & session design | Gemini Neon | `Medium` (`High`/`Extra High` if available) | Gemini Carbon (`Medium`) | `ai-architect` | High |
| **20** | WebSocket audio foundation | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | Main Agent | Medium |
| **21** | Streaming STT abstraction | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | Main Agent | Medium |
| **22** | Silero VAD & endpointing | Gemini Neon | `Medium` (`High` if available) | Gemini Carbon (`Medium`) | `performance-optimizer` | High |
| **23** | LLM token streaming | Gemini Neon | `Medium` (`High` if available) | Helium (impl) / Neon (review) | `ai-architect` | High |
| **24** | Sentence buffer & streaming TTS | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | `performance-optimizer` | High |
| **25** | Full-duplex barge-in & cancellation | Gemini Neon | `Medium` (`Extra High` if available) | Gemini Carbon (`Medium` / `High` if available) | `performance-optimizer` | High |
| **26** | Browser AudioWorklet & playback queue | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | Main Agent | Medium |
| **27** | Live latency waterfall instrumentation | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | Main Agent | Medium |
| **28** | Provider adapter matrix | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | Main Agent | Medium |
| **29** | Tanglish evaluation dataset & metrics | Gemini Neon | `Medium` (`High` if available) | Gemini Carbon (`Medium`) | Main Agent | Medium |
| **30** | 50-call benchmark runner & cost model | Gemini Neon | `Medium` (`High` if available) | Gemini Carbon (`Medium`) | `performance-optimizer` | High |
| **31** | Latency & bottleneck optimization | Gemini Neon | `Medium` (`High`/`Extra High` if available) | Gemini Carbon (`Medium`) | `performance-optimizer` | High |
| **32** | Security & concurrency hardening | Gemini Neon | `Medium` (`High`/`Extra High` if available) | Gemini Carbon (`Medium`) | Main Agent | High |
| **33** | Regression & E2E testing | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | `browser` (UI check) | Medium |
| **34** | HTTPS / WSS deployment | Gemini Helium | `Medium` (`High` if available) | Gemini Neon (`Medium`) | `deployment-expert` | Medium |
| **35** | Portfolio readiness & Loom script | Gemini Hydrogen / Helium | `Medium` | Gemini Neon (`Medium`) | Main Agent | Low |

**Quota & Escalation Policy:** Use `Hydrogen (Medium)` for boilerplate/formatting/small docs; use `Helium (Medium, High if available)` for multi-file implementation & tests; use `Neon (Medium, High/Extra High if available)` for protocol, cancellation, optimization, and security reasoning; invoke `Carbon (Medium, High if available)` independently with only diff + architecture doc + test output on high-risk milestones.

### 13.3 Specialized Agent Allocation
| Agent | Responsibility | Preferred Model | Assigned Milestones |
|---|---|---|---|
| `Main Agent` | Overall orchestration, milestone tracking, coordination | `Orchestrator (Neon)` | All (`M18`–`M35`) |
| `ai-architect` | Streaming architecture, WebSocket protocol, LangGraph streaming design | `Gemini Neon` | `M19`, `M23` |
| `performance-optimizer` | Silero VAD latency, barge-in `< 150 ms` profiling, 50-call benchmark & TTFA optimization | `Gemini Neon` | `M22`, `M24`, `M25`, `M30`, `M31` |
| `deployment-expert` | Docker, Nginx WebSocket proxy, Caddy/TLS HTTPS/WSS deployment | `Gemini Helium` | `M34` |
| `browser` | Live UI, responsive viewport, and waterfall verification | `flash` tier (Antigravity default) | `M33` |
| `research` | Targeted read-only codebase / API lookups if needed | `inherit` (read-only) | `M18` / ad hoc |
| `firestore-rules-author` | **Not assigned** — VoiceCare uses PostgreSQL 16 + Redis 7 with zero Firebase/Firestore dependency | N/A | None |

---

## 14. Performance Baselines vs. Targets

| Metric | v1 Baseline (Documented) | v2 Target (Aspirational) | v2 Measured |
|---|---|---|---|
| Transport mode | Half-duplex REST multipart | Full-duplex WSS binary+JSON | Pending M20 |
| Audio input format | Compressed Opus/WebM blob | 16 kHz mono Int16 PCM (32 ms frames) | Pending M20/M26 |
| E2E TTFA (after endpoint) | `1,464 ms`–`2,090 ms` (REST full turn) | `700–800 ms` | Pending M27/M30 |
| Barge-in playback stop | N/A (mic locked while speaking) | `< 150 ms` | Pending M25/M26 |
| Benchmark sample size | 1–2 manual turns (`185` mocked concurrency reqs) | `>= 50` turns (p50 & p95) | Pending M30 |
| Indic evaluation | 1 mixed-language smoke test (`TC-A08`) | `30–50` Tanglish utterances (WER/CER/Intent) | Pending M29 |

---

## 15. Next Milestone & Pending Approvals

**Next Milestone:** `19-streaming-protocol-and-session-design.md` (Phase 1 — finalize `docs/STREAMING_PROTOCOL.md`, exact Pydantic frame contracts, Redis lock-splitting state machine, and barge-in test matrix before writing backend code in Milestone 20).

**4 Decisions Required Before Implementation Begins:**
1. **Dual-Mode Grounded Streaming LLM:** Confirm adding `GroqResponseStreamer` (SSE `stream=True`) grounded strictly in `AgentOutput.structured_data` for domain/Tanglish responses while keeping Auth/OTP prompts verbatim deterministic, with a `response_mode: "llm_stream" | "deterministic"` toggle.
2. **Hybrid Binary + JSON WebSocket Protocol v2.0:** Confirm 16-byte big-endian binary frames for PCM16 uplink and TTS downlink + JSON control/waterfall frames.
3. **Silero VAD Runtime:** Confirm `onnxruntime` CPU + Silero VAD v5 ONNX (~80 MB) over PyTorch (~2 GB) to preserve EC2 `t3.small`/`t3.medium` sizing.
4. **Provider API Keys:** Confirm which live keys (`ELEVENLABS_API_KEY`, `SARVAM_API_KEY`, `SMALLEST_API_KEY`) will be provided (`GROQ_API_KEY` is already active in the VM).
