# Phase 2: Architecture Finalization & Gap Analysis

> **Status:** Drafted — Awaiting User Review & Approval on Flagged Decisions  
> **Baseline:** [00-original-system-design.md](00-original-system-design.md) & [01-project-analysis.md](01-project-analysis.md)  
> **Date:** 2026-12-09

---

## Section A: Original Design Decisions (Preserved Unchanged)

The following core architectural principles from [00-original-system-design.md](00-original-system-design.md) are **non-negotiable** and preserved without modification:

1. **Single Redis Writer (Orchestrator Ownership):** Only the LangGraph orchestrator reads/writes Redis session state. Sub-agents are strictly stateless.
2. **Session Lifetime (1 Call = 1 Session):** A session starts when a call begins and terminates when the call ends. No cross-call session resumption.
3. **Pure LLM Intent Routing:** Intent classification is performed purely via Groq LLM (no keyword rules or hybrid keyword+LLM routing).
4. **Request-Response REST Audio:** Full audio clips are submitted once via REST (`multipart/form-data`); no WebSockets or audio chunk streaming.
5. **Monorepo Single FastAPI Backend:** All 4 sub-agents (`auth`, `order`, `complaint`, `refund`) live as modules inside one FastAPI application.
6. **Vertical-Slice-First Development:** Build and verify the full end-to-end pipeline (`React -> FastAPI -> Whisper -> LangGraph -> Order Agent -> PostgreSQL -> ElevenLabs -> React`) before implementing Auth, Complaint, and Refund agents.

---

## Section B: Gap-by-Gap Analysis & Recommended Decisions

### Gap 1: Multi-Turn Conversation Handling & Redis Session State *(Priority Interface Blocker)*

1. **Existing problem:** The original design specifies that the Orchestrator owns Redis session state, but does not define what fields are stored in Redis or how follow-up utterances (e.g., *"Cancel it"*, *"What about the refund for that order?"*) resolve context within a single call.
2. **Why it matters:** Without structured session context, every utterance is treated in isolation, forcing the customer to repeat order IDs and mobile numbers on every turn and breaking natural conversational UX.
3. **Possible solutions:**
   - *Option A:* Store only `session_id` existence in Redis (stateless turns).
   - *Option B:* Store a bounded, typed `SessionState` JSON object in Redis under `session:{session_id}` containing auth state, active entity references (`last_order_id`, `mentioned_order_ids`, `last_ticket_id`, `last_refund_id`), pending interrupted intent, and a rolling window of the last 10 messages (5 turns).
4. **Recommended solution:** **Option B** — Typed `SessionState` JSON in Redis under `session:{session_id}` with a sliding TTL of `1800` seconds (30 minutes), explicitly deleted on `DELETE /api/v1/sessions/{session_id}` or `goodbye` intent.
5. **Reason for choosing it:** Enables natural anaphora resolution (*"cancel it"* -> `last_order_id`), preserves seamless post-auth resumption (`pending_intent`), bounds token growth via the 10-message rolling window, and keeps Redis memory predictable.
6. **Architectural impact:** Reinforces the single-writer invariant: `load_session_node` reads `SessionState` at graph entry and `persist_session_node` writes the updated `SessionState` at graph exit. Sub-agents never touch Redis.
7. **Implementation implications:**
   - Redis key: `session:{session_id}`, TTL `1800s` refreshed on every turn.
   - `SessionState` schema:
     ```json
     {
       "session_id": "uuid-v4",
       "status": "active",
       "created_at": "2026-12-09T15:30:00Z",
       "updated_at": "2026-12-09T15:31:10Z",
       "turn_count": 2,
       "auth": {
         "is_authenticated": false,
         "customer_id": null,
         "customer_name": null,
         "mobile_number": null,
         "mobile_number_masked": null,
         "failed_attempts": 0
       },
       "context": {
         "active_intent": "order",
         "active_action": "track",
         "last_order_id": "ORD-1002",
         "mentioned_order_ids": ["ORD-1002"],
         "last_ticket_id": null,
         "last_refund_id": null,
         "pending_intent": null,
         "pending_user_utterance": null,
         "clarification_count": 0
       },
       "last_agent_result": null,
       "conversation_history": [
         {"role": "user", "content": "Where is my order ORD-1002?"},
         {"role": "assistant", "content": "Order ORD-1002 is currently in transit..."}
       ]
     }
     ```

---

### Gap 2: Authentication Strength & Authorization Policy

1. **Existing problem:** The design verifies customers using only their spoken registered mobile number without OTP, and does not specify which operations require authentication before execution.
2. **Why it matters:** Mobile-number-only verification is vulnerable to caller-ID/number spoofing in production. Representing it as production-grade auth would be misleading, yet adding SMS OTP introduces external telephony dependencies outside project scope.
3. **Possible solutions:**
   - *Option A:* Add full SMS OTP verification (Twilio/SNS) now.
   - *Option B:* Retain mobile-number-only verification as an explicit, documented MVP scope limitation with defensive guardrails (normalization, attempt limits, log masking), and define clear per-action auth gates.
4. **Recommended solution:** **Option B** — Retain mobile-number-only auth as a **deliberate, documented portfolio scope limitation** (never described as production-grade). Enforce:
   - Spoken mobile normalization (strip `+91`, spaces, hyphens -> 10 digits).
   - Maximum `3` failed verification attempts per session before locking auth for that session.
   - Automatic masking in logs (`******3210`).
   - **Authorization Policy *(Flagged for User Approval)*:**
     - **Read-only `order.track` with explicit `order_id`:** Allowed without prior auth (returns shipping status only; **no** street address, phone, or PII) so the Milestone 06–08 vertical slice works cleanly before Auth Agent (Milestone 09) is built. Controlled by `REQUIRE_AUTH_FOR_ORDER_TRACK_BY_ID=false` (default).
     - **Personal order listing (no `order_id`), `order.cancel`, `order.return`, all `complaint` actions, and all `refund` actions:** Require `auth.is_authenticated == True` (plus ownership verification against `customer_id`).
5. **Reason for choosing it:** Preserves the original design without external SMS gateway costs while demonstrating clear security awareness, backend ownership checks, and an explicit production upgrade path (SMS OTP + signed session tokens + rate limiting).
6. **Architectural impact:** Orchestrator checks `auth.is_authenticated` before dispatching protected intents; if unauthenticated, it saves `pending_intent` + `pending_user_utterance` in `SessionState` and prompts for the customer's registered mobile number (resuming automatically once Auth Agent succeeds).
7. **Implementation implications:** `auth_agent` (Milestone 09) queries `customers` by normalized `mobile_number`, enforces `failed_attempts <= 3`, and returns `context_updates.auth_update` to the orchestrator.

---

### Gap 3: Intent-Not-Recognized & Low-Confidence Fallback *(Priority Interface Blocker)*

1. **Existing problem:** No behavior is defined when Groq cannot confidently classify an utterance into `auth`, `order`, `complaint`, or `refund`, or when Groq returns malformed JSON.
2. **Why it matters:** Without deterministic fallback handling, ambiguous queries (*"I need help"*), out-of-scope requests (*"What's the weather?"*), or LLM JSON parse failures cause crashes or wrong database actions.
3. **Possible solutions:**
   - *Option A:* Force-pick the nearest agent regardless of confidence.
   - *Option B:* Define a strict Pydantic `IntentClassification` schema with explicit `clarify`, `out_of_scope`, and `goodbye` intents, a confidence threshold (`0.70`), JSON repair retry, and bounded clarification loops.
4. **Recommended solution:** **Option B** — Structured Groq classification with `0.70` confidence threshold and bounded clarification.
5. **Reason for choosing it:** Prevents hallucinated mutations (e.g., accidental cancellations) while keeping pure LLM routing intact and providing natural voice recovery.
6. **Architectural impact:** Adds `fallback_node` and `goodbye_node` to the LangGraph state machine.
7. **Implementation implications:**
   - `IntentClassification` schema:
     - `intent`: `Literal["auth", "order", "complaint", "refund", "clarify", "out_of_scope", "goodbye"]`
     - `sub_action`: `Optional[str]` (e.g., `track`, `cancel`, `return`, `verify_mobile`, `raise_ticket`, `ticket_status`, `check_status`, `escalate`)
     - `confidence`: `float` (`0.0` to `1.0`)
     - `entities`: `ExtractedEntities` (`order_id`, `mobile_number`, `issue_type`, `description`, `refund_id`, `ticket_id`)
     - `is_ambiguous`: `bool`
     - `candidate_intents`: `list[str]`
     - `clarification_question`: `Optional[str]`
     - `reasoning`: `str`
   - Routing rules:
     - Malformed LLM JSON -> 1 automatic retry with strict JSON-repair prompt; if second attempt fails -> route to `fallback_node`.
     - `confidence < 0.70` or `is_ambiguous == True` or `intent == "clarify"` -> route to `fallback_node`, increment `clarification_count`.
     - If `clarification_count >= 2` -> speak structured list of supported services + offer human agent escalation, reset `clarification_count`.
     - `intent == "out_of_scope"` -> politely explain supported scope (orders, complaints, refunds).
     - `intent == "goodbye"` -> polite sign-off and mark `session_ended = true` (deleting Redis session).

---

### Gap 4: Speech-to-Text (STT) Failure & Unclear Audio Handling

1. **Existing problem:** No behavior is defined for empty audio files, silence, background noise, Whisper silence hallucinations (e.g., *"Thank you."*), or Whisper API outages.
2. **Why it matters:** Browser `MediaRecorder` frequently sends tiny or silent clips when a user taps too fast or speaks in a noisy room; passing garbage to Groq wastes tokens and confuses routing.
3. **Possible solutions:**
   - *Option A:* Forward all Whisper output directly to the orchestrator.
   - *Option B:* Implement a two-stage Pre-STT + Post-STT validation gate before invoking LangGraph.
4. **Recommended solution:** **Option B** — Pre-STT & Post-STT validation with graceful voice retry responses.
5. **Reason for choosing it:** Stops bad audio early, avoids polluting Redis `conversation_history` with noise, and guarantees FastAPI never crashes on STT failures.
6. **Architectural impact:** Introduces `AudioValidator` and `STTResult` before the LangGraph orchestrator node.
7. **Implementation implications:**
   - **Pre-STT:** Reject unsupported MIME types (`audio/webm`, `audio/wav`, `audio/mpeg`, `audio/mp4`, `audio/ogg`, `audio/flac` allowed) and sizes outside `1 KB` – `10 MB`.
   - **Post-STT (Whisper `verbose_json`):**
     - Empty or `< 2` alphanumeric characters -> retry prompt.
     - Segment `no_speech_prob > 0.80` or `avg_logprob < -1.5` -> retry prompt.
     - Known Whisper silence hallucinations (`"thank you."`, `"thanks for watching"`, `"you"`, `"bye."`) when `no_speech_prob > 0.55` -> treat as silence -> retry prompt.
   - **Provider Failure:** Catch `STTProviderError` -> return HTTP `200` with `status: "stt_error"`, spoken/text retry message (or HTTP `503` if configured), and structured error log.

---

### Gap 5: Agent-to-Agent Communication Contract *(Priority Interface Blocker)*

1. **Existing problem:** The design describes sub-agents as "input + context in, output out" without fixing the exact Pydantic schemas.
2. **Why it matters:** Without a shared contract, each of the 4 agents will invent incompatible dictionary keys, breaking orchestrator state updates and making vertical-slice replication error-prone.
3. **Possible solutions:**
   - *Option A:* Untyped Python `dict` payloads.
   - *Option B:* Strict Pydantic v2 `AgentInput` and `AgentOutput` models plus an abstract `BaseSubAgent` class.
4. **Recommended solution:** **Option B** — Standardized `AgentInput`, `AgentOutput`, `ContextUpdates`, `AgentError`, and `BaseSubAgent` ABC in `backend/app/contracts/agent_contracts.py`.
5. **Reason for choosing it:** Provides compile-time/IDE type safety, runtime validation, clear separation between orchestrator state and sub-agent logic, and a clean template for Order -> Auth/Complaint/Refund.
6. **Architectural impact:** All 4 sub-agents implement `async def execute(self, request: AgentInput) -> AgentOutput`.
7. **Implementation implications:**
   - `AgentInput`:
     - `session_id: str`
     - `turn_id: int`
     - `user_transcript: str`
     - `intent: Literal["auth", "order", "complaint", "refund"]`
     - `sub_action: str`
     - `extracted_entities: ExtractedEntities`
     - `auth_context: AuthContext` (`is_authenticated`, `customer_id`, `customer_name`, `failed_attempts`)
     - `conversation_context: ConversationContextSnapshot` (`last_order_id`, `last_ticket_id`, `last_refund_id`, `recent_turns`)
   - `AgentOutput`:
     - `agent_name: str`
     - `action_performed: str`
     - `status: Literal["success", "needs_input", "requires_auth", "not_found", "business_rule_violation", "error"]`
     - `customer_response: str` (concise, voice-ready plain text — no markdown/bullets)
     - `structured_data: dict[str, Any]`
     - `context_updates: ContextUpdates` (`last_order_id`, `last_ticket_id`, `last_refund_id`, `auth_update`)
     - `error: Optional[AgentError]` (`code`, `message`, `retryable`)

---

### Gap 6: Complaint Ticket Generation & Voice UX

1. **Existing problem:** Ticket ID format is undecided, and long UUIDs are painful to hear and remember over voice.
2. **Why it matters:** Customers need a concise, memorable reference ID they can understand when read aloud by ElevenLabs TTS and cite later in the call.
3. **Possible solutions:**
   - *Option A:* UUIDv4 strings.
   - *Option B:* PostgreSQL sequence-backed `CMP-XXXX` format (starting at `1001`) with a dedicated voice-formatting helper.
4. **Recommended solution:** **Option B** — Sequence-backed `CMP-XXXX` (`CMP-1001`, `CMP-1002`, ...) stored in PostgreSQL with a `UNIQUE` constraint.
5. **Reason for choosing it:** Short, collision-free, human-readable in UI/DB, and natural when spoken aloud via voice formatting (`"CMP-1001"` -> `"C M P, 1 0 0 1"`).
6. **Architectural impact:** Adds `complaint_ticket_seq` and `complaints` table to PostgreSQL; stores `last_ticket_id` in Redis `SessionState`.
7. **Implementation implications:** Backend enforces duplicate-open-complaint check for the same `(order_id, issue_type)` and persists the ticket before returning `AgentOutput`.

---

### Gap 7: End-to-End Latency Budget

1. **Existing problem:** Sequential REST processing (Upload -> Whisper -> Redis -> Groq -> Agent/Postgres -> Redis -> ElevenLabs) has no latency targets or instrumentation.
2. **Why it matters:** Voice UX degrades sharply above 4–5 seconds of silence after a user finishes speaking.
3. **Possible solutions:**
   - *Option A:* No latency targets or timing instrumentation.
   - *Option B:* Explicit per-stage p50/p95 budgets, a 5.0s ceiling, fast hosted inference models, and `time.perf_counter()` instrumentation on every stage.
4. **Recommended solution:** **Option B** — Measured per-stage latency budget:
   | Stage | Target p50 | Target p95 | Hard Timeout |
   |---|---|---|---|
   | Audio upload & validation | 150 ms | 300 ms | 1,000 ms |
   | Whisper STT (`whisper-large-v3-turbo`) | 600 ms | 1,200 ms | 4,000 ms |
   | Redis session read | 10 ms | 30 ms | 500 ms |
   | Groq LLM routing (`llama-3.3-70b-versatile` or `llama-3.1-8b-instant`) | 450 ms | 900 ms | 3,000 ms |
   | Sub-agent + PostgreSQL | 80 ms | 250 ms | 2,000 ms |
   | Redis session write | 10 ms | 30 ms | 500 ms |
   | ElevenLabs TTS (`eleven_flash_v2_5`) | 900 ms | 1,800 ms | 5,000 ms |
   | **Total End-to-End** | **~2.2 s** | **~4.5 s** | **5.0 s target** |
5. **Reason for choosing it:** Makes latency visible during demos and interviews, guides model selection (Flash/Turbo models over slow heavyweight models), and prevents hanging requests.
6. **Architectural impact:** Adds `latency_ms` breakdown to both structured JSON logs and `VoiceTurnResponse`.
7. **Implementation implications:** Instrument every pipeline step with `time.perf_counter()` in FastAPI and orchestrator services.

---

### Gap 8: Secrets & Configuration Management

1. **Existing problem:** No strategy is defined for `GROQ_API_KEY`, `ELEVENLABS_API_KEY`, PostgreSQL, Redis, or AWS credentials.
2. **Why it matters:** Accidental secret commits to GitHub or hardcoded credentials create immediate security exposure.
3. **Possible solutions:**
   - *Option A:* Hardcoded config or ad-hoc `os.getenv` calls.
   - *Option B:* Centralized Pydantic `BaseSettings` (`backend/app/core/config.py`) loading `.env` (gitignored), with `.env.example` committed and `chmod 600 .env` on EC2 (AWS SSM Parameter Store / Secrets Manager documented as production upgrade).
4. **Recommended solution:** **Option B**.
5. **Reason for choosing it:** Zero extra cloud cost/complexity for local & single-EC2 deployment while enforcing strict `.gitignore` protection and typed startup validation.
6. **Architectural impact:** Single `get_settings()` dependency across FastAPI, services, and DB/Redis clients.
7. **Implementation implications:** Pre-commit verification checks `git status` and `git diff` to guarantee `.env` and real keys are never staged.

---

### Gap 9: Logging & Observability

1. **Existing problem:** No structured logging is defined for routing decisions, session lifecycle, or errors.
2. **Why it matters:** Without observability, debugging multi-turn voice issues or demonstrating *"how the orchestrator routed this call"* in interviews is difficult.
3. **Possible solutions:**
   - *Option A:* `print()` statements or unstructured text logs.
   - *Option B:* Python standard-library `logging` with a custom JSON formatter + `contextvars` (`request_id`, `session_id`) and automatic PII masking.
4. **Recommended solution:** **Option B** — Lightweight structured JSON logging with zero extra heavy dependencies.
5. **Reason for choosing it:** Clean, grep/jq-friendly, production-style JSON logs without bloating the dependency tree.
6. **Architectural impact:** Middleware sets `request_id` (and `session_id` when present) for every request.
7. **Implementation implications:** Mandatory events: `session.created`, `session.ended`, `audio.received`, `stt.completed`, `stt.failed`, `orchestrator.routed`, `agent.executed`, `db.query`, `tts.completed`, `tts.failed`, `voice_turn.completed`. Phone numbers masked to `******3210`.

---

## Section C: Supplementary Technical Decisions & Finalized Contracts

### C.1 Whisper STT Runtime *(Flagged for User Approval)*
- **Recommended:** **Groq Whisper API (`whisper-large-v3-turbo`)** behind an abstract `STTService` interface.
- **Alternative:** Local `faster-whisper` running inside the FastAPI container.
- **Why recommended:** Reuses existing `GROQ_API_KEY`, achieves ~0.5s transcription latency, keeps Docker images small (~300 MB vs. multi-GB PyTorch/CUDA), and avoids RAM OOM on small AWS EC2 instances (`t3.small`/`t3.medium`). Swappable later via `STT_PROVIDER` env var.

### C.2 REST Audio Response Envelope *(Flagged for User Approval)*
- **Recommended:** Return `application/json` (`VoiceTurnResponse`) containing `audio_base64`, `audio_mime_type: "audio/mpeg"`, `tts_fallback`, `transcript`, `response_text`, `intent`, `agent`, `status`, `session_ended`, `structured_data`, `latency_ms`, and `error`.
- **Alternative:** Return raw `audio/mpeg` bytes with metadata stuffed into HTTP headers.
- **Why recommended:** Allows the React UI to play audio immediately while also displaying transcript/reply text, gracefully falling back to text if ElevenLabs fails, and avoiding HTTP header encoding/size limits.

### C.3 PostgreSQL Database Schema (4 Tables + Sequence)
1. `customers`:
   - `id` (`SERIAL PRIMARY KEY`)
   - `customer_code` (`VARCHAR(20) UNIQUE NOT NULL`, e.g., `CUST-101`)
   - `full_name` (`VARCHAR(120) NOT NULL`)
   - `mobile_number` (`VARCHAR(15) UNIQUE NOT NULL`, normalized 10 digits)
   - `email` (`VARCHAR(255) UNIQUE NOT NULL`)
   - `created_at` (`TIMESTAMPTZ NOT NULL DEFAULT NOW()`)
2. `orders`:
   - `id` (`SERIAL PRIMARY KEY`)
   - `order_id` (`VARCHAR(20) UNIQUE NOT NULL`, e.g., `ORD-1001`)
   - `customer_id` (`INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT`)
   - `item_name` (`VARCHAR(200) NOT NULL`)
   - `item_category` (`VARCHAR(80) NOT NULL`)
   - `amount` (`NUMERIC(10, 2) NOT NULL CHECK (amount >= 0)`)
   - `status` (`VARCHAR(30) NOT NULL CHECK (status IN ('placed', 'confirmed', 'packed', 'shipped', 'delivered', 'cancelled', 'return_requested', 'returned'))`)
   - `payment_status` (`VARCHAR(20) NOT NULL CHECK (payment_status IN ('paid', 'cod_pending', 'refund_pending', 'refunded'))`)
   - `order_date` (`TIMESTAMPTZ NOT NULL`)
   - `estimated_delivery` (`DATE`)
   - `delivered_at` (`TIMESTAMPTZ`)
   - `return_window_days` (`INTEGER NOT NULL DEFAULT 7`)
   - `tracking_number` (`VARCHAR(50)`)
   - `updated_at` (`TIMESTAMPTZ NOT NULL DEFAULT NOW()`)
   - Index on `(customer_id, order_date DESC)`
3. `complaints`:
   - `id` (`SERIAL PRIMARY KEY`)
   - `ticket_id` (`VARCHAR(20) UNIQUE NOT NULL`, generated from `complaint_ticket_seq` as `CMP-XXXX`)
   - `order_id` (`VARCHAR(20) NOT NULL REFERENCES orders(order_id) ON DELETE RESTRICT`)
   - `customer_id` (`INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT`)
   - `issue_type` (`VARCHAR(40) NOT NULL CHECK (issue_type IN ('damaged_item', 'wrong_item', 'missing_item', 'defective', 'other'))`)
   - `description` (`TEXT NOT NULL`)
   - `status` (`VARCHAR(30) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_review', 'resolved', 'closed'))`)
   - `created_at` (`TIMESTAMPTZ NOT NULL DEFAULT NOW()`)
   - `updated_at` (`TIMESTAMPTZ NOT NULL DEFAULT NOW()`)
   - Index on `(customer_id, created_at DESC)` and `(order_id, issue_type)`
4. `refunds`:
   - `id` (`SERIAL PRIMARY KEY`)
   - `refund_id` (`VARCHAR(20) UNIQUE NOT NULL`, e.g., `REF-5001`)
   - `order_id` (`VARCHAR(20) NOT NULL REFERENCES orders(order_id) ON DELETE RESTRICT`)
   - `customer_id` (`INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT`)
   - `amount` (`NUMERIC(10, 2) NOT NULL CHECK (amount > 0)`)
   - `status` (`VARCHAR(30) NOT NULL CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'escalated'))`)
   - `initiated_at` (`TIMESTAMPTZ NOT NULL DEFAULT NOW()`)
   - `expected_by` (`DATE`)
   - `is_escalated` (`BOOLEAN NOT NULL DEFAULT FALSE`)
   - `escalated_at` (`TIMESTAMPTZ`)
   - `escalation_reason` (`TEXT`)
   - `updated_at` (`TIMESTAMPTZ NOT NULL DEFAULT NOW()`)
   - Index on `(customer_id, order_id)`

### C.4 Backend-Enforced Business Rules
- **Order Cancel:** Allowed only if `status IN ('placed', 'confirmed', 'packed')`. Rejected if `shipped`, `delivered`, `cancelled`, or `returned`. If `payment_status == 'paid'`, automatically creates a `pending` refund record in the same DB transaction.
- **Order Return:** Allowed only if `status == 'delivered'` AND `NOW() <= delivered_at + INTERVAL '1 day' * return_window_days`. Rejected otherwise.
- **Complaint Raise:** Requires authenticated customer owning the order; prevents duplicate `open` complaint for the same `(order_id, issue_type)`.
- **Refund Escalate:** Allowed only if `status IN ('pending', 'processing', 'failed')` AND `is_escalated == FALSE` AND (expected date passed OR `status == 'failed'` OR pending > 3 days).

### C.5 LangGraph Orchestrator Topology
```
START
  -> load_session_node
  -> classify_intent_node (Groq pure LLM)
  -> conditional_route:
       - "auth_required" -> auth_required_node (sets pending_intent)
       - "auth"          -> auth_agent_node (-> if pending_intent & auth succeeded: resume pending agent)
       - "order"         -> order_agent_node
       - "complaint"     -> complaint_agent_node
       - "refund"        -> refund_agent_node
       - "fallback"      -> fallback_node
       - "goodbye"       -> goodbye_node
  -> persist_session_node (SINGLE WRITER to Redis)
  -> END
```
