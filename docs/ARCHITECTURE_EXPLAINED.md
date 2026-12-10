# Architecture Explained — VoiceCare (Voice E-commerce Customer Care Agent)

> Code-verified architectural walkthrough designed for engineering reviewers and technical interviews. Every component, route, node, Redis key, and SQL lock below maps directly to the current repository (`main`).

---

## 1. End-to-End Request-Response Architecture

VoiceCare replaces traditional IVR phone trees with a sequential REST voice pipeline powered by a single-writer **LangGraph** orchestrator, **four stateless domain sub-agents**, **backend-enforced typed 6-digit OTP authentication**, **PostgreSQL** row-locked transactions, and **Redis** ephemeral session management.

```mermaid
flowchart TD
    User["Customer (Browser Microphone & Speaker)"]
    React["React 18 UI (VoiceOrb, CallControls, OtpVerificationCard)"]
    Nginx["Nginx Reverse Proxy (Docker) / Direct Vite Dev"]
    VoiceAPI["FastAPI POST /api/v1/sessions/{id}/voice"]
    AuthAPI["FastAPI POST /api/v1/sessions/{id}/auth/otp/verify & /resend"]
    STT["GroqWhisperSTTService (AudioValidator + whisper-large-v3-turbo)"]
    Lock["RedisSessionStore.session_lock (lock:session:{id})"]

    subgraph LG["LangGraph Compiled Orchestrator (Single Redis Writer)"]
        Load["load_session_node"]
        Classify["classify_intent_node (Groq qwen/qwen3.8-27b + 1-retry JSON repair)"]
        Guard["otp_pending_guard_node (blocks spoken OTP & bypasses)"]
        AuthReq["auth_required_node (saves pending_intent)"]
        AuthNode["auth_agent_node (cross-session rate limit + AuthAgent)"]
        OrderNode["order_agent_node"]
        CompNode["complaint_agent_node"]
        RefNode["refund_agent_node"]
        Fallback["fallback_node (clarify cap / out_of_scope)"]
        Bye["goodbye_node"]
        Persist["persist_session_node (PII scrub + save/delete session)"]
    end

    Redis[("Redis 7 (session:{id}, lock:session:{id}, otp:rl:*)")]
    PG[("PostgreSQL 16 (customers, orders, complaints, refunds)")]
    OTPDel["OTPDeliveryService (Mock in dev/test | Twilio in prod)"]
    TTS["ElevenLabsTTSService (eleven_flash_v2_5 + tts_fallback)"]

    User -->|"Speak / Click Mic"| React
    React -->|"Multipart audio clip"| Nginx
    React -->|"Typed 6-digit OTP JSON"| Nginx
    Nginx --> VoiceAPI
    Nginx --> AuthAPI

    VoiceAPI -->|"Read max+1 bytes"| STT
    STT -->|"Valid transcript"| Lock
    STT -.->|"Unclear / silence / STT error"| TTS
    Lock --> Load
    Load <-->|"GET session:{id}"| Redis
    Load --> Classify

    Classify -->|"auth_stage == otp_pending"| Guard
    Classify -->|"Protected & unverified"| AuthReq
    Classify -->|"auth"| AuthNode
    Classify -->|"order (track unauth or verified)"| OrderNode
    Classify -->|"complaint (verified)"| CompNode
    Classify -->|"refund (verified)"| RefNode
    Classify -->|"clarify / out_of_scope / conf < 0.70"| Fallback
    Classify -->|"goodbye"| Bye

    AuthNode -->|"OTP issue"| OTPDel
    AuthNode <--> PG
    AuthNode -.->|"Already verified & pending_intent"| OrderNode
    AuthNode --> Persist

    OrderNode <-->|"SELECT FOR UPDATE / advisory lock"| PG
    CompNode <-->|"SELECT FOR UPDATE + sequence"| PG
    RefNode <-->|"SELECT FOR UPDATE + SLA check"| PG

    Guard --> Persist
    AuthReq --> Persist
    OrderNode --> Persist
    CompNode --> Persist
    RefNode --> Persist
    Fallback --> Persist
    Bye --> Persist

    Persist -->|"SET/DEL session:{id}"| Redis
    Persist --> TTS

    AuthAPI -->|"Serialized by session_lock"| AuthNode
    AuthAPI -.->|"On verified OTP: execute_domain_agent()"| PG
    AuthAPI -->|"Single-writer save_session()"| Redis
    AuthAPI --> TTS

    TTS -->|"VoiceTurnResponse JSON (audio_base64)"| React
    React -->|"Web Audio AnalyserNode + Speaker"| User
```

---

## 2. Typed 6-Digit OTP Interrupt & Auto-Resume Flow

Voice channels are vulnerable to shoulder-surfing, audio-log capture, and STT mishearing of digits. VoiceCare solves this by **interrupting** protected voice intents (`order.cancel`, `order.return`, `order.list`, all `complaint` actions, all `refund` actions), issuing an HMAC-hashed 6-digit challenge, blocking spoken OTPs via `otp_pending_guard`, verifying strictly through the typed React keypad, and **auto-resuming** the paused action inside the same HTTP response.

```mermaid
sequenceDiagram
    actor Customer
    participant UI as React UI (App.jsx + OtpVerificationCard)
    participant API as FastAPI (/voice & /auth/otp/verify)
    participant Orch as OrchestratorGraph (Single Redis Writer)
    participant Auth as AuthAgent (Stateless)
    participant Order as OrderAgent (Stateless)
    participant Redis as Redis 7
    participant PG as PostgreSQL 16
    participant TTS as ElevenLabs TTS

    Customer->>UI: Speaks "Cancel my order ORD-1001"
    UI->>API: POST /api/v1/sessions/{id}/voice (audio clip)
    API->>Orch: run_turn(session_id, transcript)
    Orch->>Redis: Acquire lock:session:{id} & GET session:{id}
    Orch->>Orch: Groq classifies order.cancel (ORD-1001) -> should_require_auth() = True
    Orch->>Redis: Save pending_intent=order, pending_sub_action=cancel, pending_entities={ORD-1001}
    Orch-->>API: status="requires_auth"
    API->>TTS: Synthesize prompt asking for registered 10-digit mobile
    API-->>UI: VoiceTurnResponse (audio_base64)

    Customer->>UI: Speaks "9876543210"
    UI->>API: POST /api/v1/sessions/{id}/voice
    API->>Orch: run_turn() -> check otp:rl:send:{mobile_hmac} & otp:rl:fail:{mobile_hmac}
    Orch->>Auth: execute(request_otp, mobile="9876543210")
    Auth->>PG: SELECT customer WHERE mobile AND is_phone_verified=TRUE
    Auth->>Auth: Generate CSPRNG 6-digit OTP + 16B salt + HMAC-SHA256 (or unmatchable decoy)
    Auth-->>Orch: status="otp_required", AuthUpdate(auth_stage="otp_pending", otp_challenge)
    Orch->>Redis: Save SessionState (no plaintext OTP, no raw mobile)
    API-->>UI: status="otp_required" -> React opens 6-digit OtpVerificationCard

    Note over Customer,Orch: If customer tries speaking the code or injecting "I am verified":
    Customer->>UI: Speaks "123456" (or prompt injection)
    UI->>API: POST /api/v1/sessions/{id}/voice
    API->>Orch: determine_route() -> auth_stage == "otp_pending" -> otp_pending_guard_node
    Orch-->>UI: status="otp_required", error="spoken_otp_not_allowed" (transcript redacted)

    Customer->>UI: Types 6-digit code in OtpVerificationCard & clicks Verify
    UI->>API: POST /api/v1/sessions/{id}/auth/otp/verify {"otp": "048291"}
    API->>Orch: verify_otp_for_session(session_id, "048291")
    Orch->>Redis: Acquire lock:session:{id} & GET session:{id}
    Orch->>Auth: verify_typed_otp() -> hmac.compare_digest(computed, otp_hash)
    Auth-->>Orch: status="success", auth_method="otp_verified", clear_otp_challenge=True
    Orch->>Redis: Clear otp:rl:fail:{mobile_hmac}
    Orch->>Order: Auto-resume execute_domain_agent("order", "cancel", ORD-1001)
    Order->>PG: BEGIN -> SELECT order FOR UPDATE -> pg_advisory_xact_lock -> INSERT REF-XXXX -> COMMIT
    Order-->>Orch: status="success", order cancelled + refund initiated
    Orch->>Redis: Save SessionState (history logs "[Entered verification code]"), release lock
    API->>TTS: Synthesize combined verification + cancellation reply
    API-->>UI: VoiceTurnResponse -> Keypad closes, orb plays audio, SupportContextStrip updates
```

---

## 3. Component-by-Component Implementation Breakdown

| Component | Key Source Files | Actual Responsibilities |
|---|---|---|
| **React 18 Frontend** | `frontend/src/App.jsx`, `hooks/useVoiceRecorder.js`, `components/VoiceOrb.jsx`, `components/OtpVerificationCard.jsx`, `api/voiceApi.js` | Records one complete audio clip via `MediaRecorder` (`isStartingRef` prevents double-click stream leaks), sends REST uploads with `AbortController` + `callTokenRef` call-generation guards, drives a 6-state animated orb (`idle`, `listening`, `processing`, `speaking`, `error`, `ended`) with Web Audio `AnalyserNode` playback reactivity, renders the typed 6-digit OTP keypad (leading-zero safe, paste/keyboard accessible), and tree-shakes the `import.meta.env.DEV` mock OTP badge out of production builds. |
| **FastAPI Backend** | `backend/app/main.py`, `api/routes/{health,sessions,voice,auth,dev_otp}.py`, `core/{config,logging}.py` | Lifespan wiring of async SQLAlchemy engine, async Redis client, compiled `OrchestratorGraph`, and swappable STT/TTS/OTP services. Runs `validate_security_config()` at startup, propagates `X-Request-ID` via `contextvars`, enforces ASCII `^[0-9]{6}$` on OTP verify, bounds `/voice` reads to `max_audio_bytes + 1`, and conditionally mounts `/api/v1/dev/otp/{session_id}` **only** when `APP_ENV in ("development", "test")` and `OTP_DELIVERY_PROVIDER == "mock"`. |
| **Groq Whisper STT** | `backend/app/services/stt/{audio_validator,groq_whisper}.py` | `AudioValidator` enforces `1 KB`–`10 MB` and MIME allowlist (`webm`, `wav`, `mpeg`, `mp4`, `ogg`, `flac`). Calls Groq Whisper `whisper-large-v3-turbo` (`verbose_json`), then applies post-STT quality gates (`alnum_count < 2`, hallucination list when `no_speech_prob > 0.55`, silence `no_speech_prob > 0.80`, low confidence `avg_logprob < -1.5`). Unclear clips return `200` (`unclear_audio`) **before** invoking the LLM or mutating history. |
| **LangGraph Orchestrator** | `backend/app/orchestrator/{graph,nodes,state}.py` | Compiles an 11-node `StateGraph` (`load_session`, `classify_intent`, `otp_pending_guard`, `auth_required`, `auth_agent`, `order_agent`, `complaint_agent`, `refund_agent`, `fallback`, `goodbye`, `persist_session`). Wraps `run_turn`, `verify_otp_for_session`, and `resend_otp_for_session` in `session_store.session_lock(session_id)` and acts as the **sole Redis writer**. |
| **Groq LLM Classifier** | `backend/app/orchestrator/intent_classifier.py` | Pure-LLM classifier (`qwen/qwen3.8-27b`, `temperature=0.0`, `response_format={"type": "json_object"}`) emitting Pydantic `IntentClassification` (`intent`, `sub_action`, `confidence`, `entities`, `is_ambiguous`, `clarification_question`). Performs 1 automatic JSON-repair retry on validation failure and degrades safely to `clarify` (`confidence=0.0`) on double failure, missing key, or timeout. |
| **Stateless Sub-Agents** | `backend/app/agents/{auth,order,complaint,refund}_agent.py` | Implement `BaseSubAgent.execute(AgentInput) -> AgentOutput`. Receive immutable `AuthContext` and `ConversationSnapshot`, enforce their own `auth_context.is_otp_verified()` checks independently of the orchestrator, delegate DB mutations to repositories, and return `ContextUpdates` (`last_order_id`, `last_ticket_id`, `last_refund_id`, `auth_update`) without touching Redis. |
| **PostgreSQL 16** | `backend/app/db/{init.sql,models.py,seed.py}`, `backend/app/repositories/*.py` | 4 normalized tables (`customers` with `is_phone_verified`, `orders`, `complaints`, `refunds`) with CHECK constraints, `ON DELETE RESTRICT` foreign keys, `complaint_ticket_seq` (`CMP-XXXX`), `SELECT ... FOR UPDATE` row locks on cancellations/returns/complaints/escalations, and `pg_advisory_xact_lock(982451653)` for concurrent refund ID allocation. |
| **Redis 7** | `backend/app/services/{redis_client,session_store}.py` | Stores ephemeral `session:{id}` JSON (`1800s` sliding TTL), per-session mutex `lock:session:{id}` (`15s` TTL, Lua compare-and-delete release), and cross-session rate-limit counters `otp:rl:send:{mobile_hmac}` and `otp:rl:fail:{mobile_hmac}` (`900s` window). |
| **ElevenLabs TTS** | `backend/app/services/tts/elevenlabs_tts.py` | Calls `eleven_flash_v2_5` (`mp3_44100_128`, voice Sarah `EXAVITQu4vr4xnSDxMaL`) after stripping Markdown formatting (`sanitize_text_for_tts`). Any timeout, `429`, `401/403`, network error, or missing key returns `TTSResult(tts_fallback=True, audio_bytes=None)` so HTTP `200` still delivers `response_text` cleanly. |
| **Docker Compose** | `docker-compose.yml`, `docker-compose.dev.yml`, `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf` | 4-container stack (`postgres`, `redis`, non-root `backend` with `uv`, and multi-stage Node → Nginx `frontend` serving static SPA + reverse-proxying `/api/` and `/health` with `client_max_body_size 12m`). Postgres and Redis remain on the internal Docker bridge network with no host ports exposed in `docker-compose.yml`. |

---

## 4. Key Architectural Decisions (Interview-Ready Answers)

### Why LangGraph instead of a single LLM prompt with tool-calling?
- **Deterministic policy gating:** Security checks (`otp_pending_guard`, `should_require_auth`, 3-attempt lockout, 2-turn clarification cap) execute in explicit Python nodes and conditional edges, never inside LLM prompt instructions. Even if a prompt injection tricks Groq into outputting `intent="order", sub_action="cancel"`, `determine_route()` intercepts it deterministically when `auth_stage == "otp_pending"` or `is_valid_otp_session()` is false.
- **Explicit state lifecycle:** Every turn follows an auditable graph path (`load_session → classify_intent → handler → persist_session`) with per-stage `time.perf_counter()` instrumentation (`redis_read_ms`, `llm_routing_ms`, `agent_ms`, `redis_write_ms`).

### Why is the orchestrator the sole Redis writer?
- **Eliminates split-brain state mutations:** When sub-agents cannot read or write Redis directly, partial updates cannot corrupt `SessionState` if a later step fails.
- **Centralized privacy & locking:** Every Redis write happens inside `session_store.session_lock(session_id)` and passes through `persist_session_node` (or `verify_otp_for_session` / `resend_otp_for_session`), guaranteeing that raw phone numbers and rejected spoken OTPs are scrubbed before writing to `conversation_history`.
- **Enforced by tests:** `test_qa_single_writer_ast_invariant_all_agents_and_repositories` parses the AST of every file in `app/agents/` and `app/repositories/` to verify zero `redis` imports.

### Why are specialized sub-agents stateless?
- **Testability & substitutability:** Every sub-agent is a pure async boundary (`AgentInput -> AgentOutput`) backed only by an injected PostgreSQL repository (and `OTPDeliveryService` for `AuthAgent`). Tests can invoke `OrderAgent` or `RefundAgent` directly with crafted `AuthContext` values to prove defense-in-depth without booting Redis or mocking LangGraph.
- **Clean horizontal scaling:** No per-user state is held in Python memory across turns (the sole dev-only exception is `MockOTPDeliveryService`'s in-memory code map, which is forbidden in production).

### How is conversation context maintained within a call?
- Each call gets a UUIDv4 `session_id` (`1 call = 1 session`, deleted on `DELETE /api/v1/sessions/{id}` or `goodbye` intent; `1800s` sliding TTL safety net).
- `SessionState` stores:
  - `auth`: `auth_stage` (`unauthenticated | otp_pending | verified | locked`), `auth_method`, `customer_id`, `mobile_number_masked`, `auth_expires_at` (`900s`), and `otp_challenge` (salted HMAC digest only).
  - `context`: `last_order_id`, `mentioned_order_ids`, `last_ticket_id`, `last_refund_id`, `clarification_count`, and paused `pending_intent` / `pending_sub_action` / `pending_entities` / `pending_user_utterance`.
  - `conversation_history`: Rolling window capped at `MAX_HISTORY_MESSAGES=10` (last 5 turns), of which the last 6 messages are summarized into the Groq classifier prompt for pronoun resolution (*"Cancel it"*, *"Escalate that refund"*).

### How is customer isolation (IDOR protection) enforced?
- **Defense in depth at three layers:**
  1. **Orchestrator gate:** `should_require_auth()` blocks `order.list`, `order.cancel`, `order.return`, all `complaint` actions, and all `refund` actions unless `session_state.auth.is_valid_otp_session()` is `True`.
  2. **Sub-agent verification:** `OrderAgent`, `ComplaintAgent`, and `RefundAgent` re-check `request.auth_context.is_otp_verified()` and `customer_id` before calling repositories.
  3. **SQL ownership scoping:** All protected queries filter by `customer_id == auth_context.customer_id` (`WHERE order_id = :oid AND customer_id = :cid`). Unauthenticated `order.track` (allowed only for explicit `order_id` when `REQUIRE_AUTH_FOR_ORDER_TRACK_BY_ID=false`) strips `tracking_number` and `payment_status` inside `_order_public_summary_dict()` on the backend before constructing the JSON response.

### How are failures handled across every layer?
- **Audio / STT failures:** Empty (`0 B`), too small (`<1 KB`), silence (`no_speech_prob > 0.80`), low confidence (`avg_logprob < -1.5`), Whisper hallucinations, or Groq Whisper timeouts return HTTP `200` (`unclear_audio` / `stt_error`) with a spoken retry prompt and **never pollute `conversation_history`**. Oversized (`>10 MB`) or invalid MIME uploads return HTTP `400` without buffering unbounded RAM (`audio.read(max_audio_bytes + 1)`).
- **LLM failures:** Malformed Groq JSON triggers 1 automatic repair call; double failure, HTTP `429`/`503`, or `3.0s` timeout degrades to `clarify` fallback (`confidence=0.0`) rather than crashing or mutating DB state.
- **Database failures:** All sub-agent executions—including `verify_otp_for_session` and `resend_otp_for_session`—catch unexpected exceptions, log structured events, and return graceful `agent_internal_error` messages (never stack traces or DSNs). PostgreSQL transactions roll back atomically on CHECK/FK violations.
- **Redis failures:** Unreachable Redis returns HTTP `503 Service Unavailable` cleanly across `/health`, `/sessions`, `/voice`, `/auth/otp/verify`, and `/auth/otp/resend`. Concurrent requests on the same session wait up to `3.0s` for `lock:session:{id}` and otherwise return HTTP `409 Conflict`.
- **TTS failures:** ElevenLabs outages or missing API keys return HTTP `200` with `tts_fallback=true` and `audio_base64=null`, allowing the React transcript to display the full reply seamlessly.
- **Frontend lifecycle failures:** `callTokenRef` + `AbortController` abort and discard late responses if the user ends or restarts a call mid-request; `useVoiceRecorder` guards unsupported/non-HTTPS contexts and prevents concurrent `getUserMedia` track leaks.

---

## 5. Performance & Deployment Boundaries

- **Locally Measured Performance (Not Production-Scale Benchmarks):**
  - Local API overhead (`GET /health`, `POST/DELETE /sessions`): `p50` `1.13–1.93 ms`, `p95` `1.39–3.21 ms`.
  - Controlled local concurrency (`1 / 5 / 10 / 20` concurrent users against local FastAPI + PostgreSQL + Redis with mocked external STT/LLM/TTS): `185 / 185` requests succeeded (`0%` errors); at `20` concurrent users (`100` requests), `p50=51.45 ms`, `p95=76.65 ms`, `max=82.29 ms`, RSS memory delta `+4.51 MB`.
  - Live single-user voice turns (Groq Whisper + Groq LLM + ElevenLabs on local machine): `1.34 s–2.20 s` end-to-end.
- **Deployment Scope:** Full 4-container Docker Compose stack and production startup fail-fast guards (`mock` forbidden, `<32`-char secret rejected, missing Twilio credentials rejected, `/api/v1/dev/otp/{session_id}` unmounted) are verified locally. **AWS EC2 cloud deployment, public HTTPS/TLS, and live Twilio SMS delivery remain unexecuted.**
