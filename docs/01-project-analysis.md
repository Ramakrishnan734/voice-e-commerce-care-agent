# Phase 1: Project Analysis — Voice E-commerce Customer Care Agent

> **Status:** Completed  
> **Source Baseline:** [00-original-system-design.md](00-original-system-design.md)  
> **Date:** 2026-12-09

---

## 1. Project Overview

The **Voice E-commerce Customer Care Agent** is a voice-first customer support system modeled after modern e-commerce support experiences (Amazon / Flipkart). Instead of forcing callers through rigid touch-tone IVR menu trees ("Press 1 for Orders, Press 2 for Refunds...") and hold queues, the customer speaks naturally into a web microphone interface.

The system captures the spoken audio, transcribes it with Whisper, classifies intent and extracts context using an LLM-powered LangGraph orchestrator (backed by Groq), routes the request to a specialized stateless sub-agent, executes deterministic business operations against PostgreSQL, updates single-session state in Redis, synthesizes a natural spoken reply with ElevenLabs, and plays the response back in the browser.

This project is being built from scratch as a flagship portfolio and learning-by-building engineering project (targeting June 2027 campus placements, with completion targeted before Pongal 2027).

---

## 2. Problem Statement

Traditional e-commerce phone support relies on multi-level IVR trees and long hold times:
- Customers must listen to lengthy menus and repeatedly press keypad options before reaching a relevant workflow.
- Multi-turn context is frequently lost when transferring between departments (e.g., from Order Status to Refund Escalation).
- Naive single-prompt chatbots fail to enforce deterministic backend business rules (e.g., preventing cancellation of an already-delivered order or preventing duplicate refund escalations).

**Goal:** Build a modular, testable, voice-driven customer care application where:
1. Natural speech replaces IVR menus.
2. An orchestrator maintains short-lived per-call conversation state in Redis.
3. Specialized sub-agents remain stateless and delegate all state mutations and business-rule enforcement to deterministic backend logic and PostgreSQL.

---

## 3. Functional Requirements

### 3.1 Call & Session Lifecycle
- **FR-1:** A customer can start a new support call session from the React UI (`POST /api/v1/sessions`), receiving a unique `session_id`.
- **FR-2:** One call equals one session. Sessions are not resumed across separate calls.
- **FR-3:** A customer can end the call (`DELETE /api/v1/sessions/{session_id}`), which immediately deletes the session from Redis.

### 3.2 Voice Input & Output
- **FR-4:** The React frontend provides a microphone button with clear recording, processing, playback, and error states.
- **FR-5:** Complete audio clips are submitted over REST (`POST /api/v1/sessions/{session_id}/voice`) and transcribed via Whisper STT.
- **FR-6:** The system converts the customer-facing text response to speech via ElevenLabs TTS and returns audio for playback in React.
- **FR-7:** If audio is silent, corrupted, or unintelligible, the system returns a polite voice/text retry prompt without crashing.

### 3.3 Core Customer Care Domains
- **FR-8 (Authentication Agent):** Verify customer identity using their spoken registered mobile number (no OTP, documented as a deliberate scope limitation).
- **FR-9 (Order Agent):**
  - **Track Order:** Return current order status, item summary, and estimated delivery/status details.
  - **Cancel Order:** Cancel eligible orders (`placed` / `confirmed` / `packed`) and trigger/record refund eligibility where applicable; reject ineligible orders (`shipped`, `delivered`, `cancelled`).
  - **Return Order:** Initiate a return for eligible `delivered` orders within the return window; reject ineligible orders.
- **FR-10 (Complaint Agent):** Raise a support complaint ticket (e.g., damaged item, wrong item, missing item) linked to the order and return a voice-friendly ticket reference ID.
- **FR-11 (Refund Agent):**
  - **Check Refund Status:** Report current refund state, amount, and expected timeline for an order or refund ID.
  - **Escalate Refund:** Escalate eligible delayed/pending refunds and record escalation status in PostgreSQL.

### 3.4 Orchestration & Multi-Turn Handling
- **FR-12:** Pure LLM-based intent classification via Groq routes utterances to `auth`, `order`, `complaint`, `refund`, or fallback/clarification/goodbye.
- **FR-13:** Multi-turn context within a single session resolves follow-up references (e.g., "cancel *it*", "what about the refund for that order?").
- **FR-14:** Unrecognized or ambiguous intents trigger a clarification response rather than hallucinating an action.

---

## 4. Non-Functional Requirements

| Category | Requirement | Target / Constraint |
|---|---|---|
| **Latency** | End-to-end sequential REST voice turn | Target p50 <= 2.2s, p95 <= 4.5s, hard timeout ceiling 5.0s (see Gap 7) |
| **Reliability** | Graceful degradation on external API/audio errors | STT, LLM, Redis, DB, or TTS failures return structured JSON + safe voice/text fallback; FastAPI never crashes |
| **Modularity** | Monorepo, single FastAPI app | All 4 sub-agents are stateless Python modules inside one FastAPI service |
| **Security & Privacy** | Secrets hygiene & PII protection | Zero hardcoded secrets; `.env` gitignored; phone numbers masked in logs; backend enforces ownership & rules |
| **Observability** | Structured logging | JSON logs with `request_id`, `session_id`, stage latencies, routing decisions, and error codes |
| **Maintainability** | Strict contracts & code clarity | Pydantic v2 I/O contracts (`AgentInput` / `AgentOutput`), type hints, clean separation of routes/orchestrator/agents/repositories |
| **Runtime & Portability** | Containerized reproducibility | Python 3.12 (`python:3.12-slim` in Docker; `/opt/homebrew/bin/python3.12` locally to avoid 3.14 wheel gaps), Docker Compose, AWS EC2 runbook |

---

## 5. Complete Architecture Explanation

The system follows a **layered, single-backend monorepo architecture** with a strict separation between **transport/audio I/O**, **session-owning orchestration**, **stateless domain sub-agents**, and **persistent storage**:

```mermaid
flowchart TD
    U["Customer (Microphone)"] --> FE["React Frontend (Mic Button + Audio Player)"]
    FE -->|"POST /api/v1/sessions/{id}/voice (REST Audio)"| API["FastAPI Backend"]
    API --> VAL["Audio Validator (MIME, Size)"]
    VAL --> STT["Whisper STT Service"]
    STT -->|"Transcript + Confidence"| ORCH["LangGraph Orchestrator (Groq LLM)"]
    ORCH <-->|"Single Writer: Read / Write SessionState"| REDIS[("Redis (Session Store)")]
    ORCH -->|"AgentInput (Stateless)"| AUTH["Authentication Agent"]
    ORCH -->|"AgentInput (Stateless)"| ORDER["Order Agent"]
    ORCH -->|"AgentInput (Stateless)"| COMP["Complaint Agent"]
    ORCH -->|"AgentInput (Stateless)"| REFUND["Refund Agent"]
    AUTH <-->|"SQLAlchemy / Asyncpg"| PG[("PostgreSQL (Mock E-Commerce DB)")]
    ORDER <-->|"SQLAlchemy / Asyncpg"| PG
    COMP <-->|"SQLAlchemy / Asyncpg"| PG
    REFUND <-->|"SQLAlchemy / Asyncpg"| PG
    AUTH -->|"AgentOutput"| ORCH
    ORDER -->|"AgentOutput"| ORCH
    COMP -->|"AgentOutput"| ORCH
    REFUND -->|"AgentOutput"| ORCH
    ORCH -->|"customer_response"| TTS["ElevenLabs TTS Service"]
    TTS -->|"MP3 Audio + Metadata"| API
    API -->|"JSON (audio_base64 + response_text + metadata)"| FE
    FE -->|"Speaker Playback"| U
```

### Key Architectural Invariants
1. **Single Writer to Redis:** Only the LangGraph orchestrator reads and writes `SessionState` in Redis. Sub-agents receive an immutable snapshot (`AgentInput`) and return `AgentOutput` with requested `context_updates`.
2. **Stateless Sub-Agents:** Sub-agents hold no session state in memory and never import or access the Redis client.
3. **Deterministic Business Rules:** PostgreSQL constraints and Python service/repository logic enforce order cancellation, return windows, complaint creation, and refund escalation rules — never relying solely on LLM prompt instructions.

---

## 6. Component Responsibilities

| Component | Primary Responsibilities | Must NOT Do |
|---|---|---|
| **React Frontend** | Start/end call session, record mic audio via `MediaRecorder`, submit REST `FormData`, show recording/processing/error states, decode & play `audio_base64` response | Perform intent logic, store customer DB state, or stream WebSockets |
| **FastAPI API Layer** | HTTP routing, request validation, `request_id` injection, dependency wiring, translating domain/external errors to clean HTTP/JSON responses | Contain business rules or direct SQL queries |
| **Audio Validator + Whisper STT** | Validate audio MIME type & size; call Whisper STT; detect empty/silence/hallucinated transcripts | Modify session state or route intents |
| **LangGraph + Groq Orchestrator** | Load Redis session, classify intent via Groq (pure LLM), enforce auth gates, invoke the selected sub-agent, handle fallbacks/clarifications, persist updated `SessionState` to Redis | Execute SQL directly or bypass sub-agent contracts |
| **Redis Session Store** | Store active call `SessionState` under `session:{session_id}` with sliding TTL; delete immediately on call end | Store long-term order/complaint/refund records |
| **4 Stateless Sub-Agents** | Execute domain workflows (`auth`, `order`, `complaint`, `refund`), enforce domain rules, call PostgreSQL repositories, return structured `AgentOutput` | Read or write Redis; call other sub-agents directly |
| **PostgreSQL + Repositories** | Persist `customers`, `orders`, `complaints`, `refunds`, and `complaint_ticket_seq`; execute parameterized queries and transactions | Contain LLM prompts or HTTP logic |
| **ElevenLabs TTS Service** | Convert `customer_response` text into MP3 audio; handle timeouts/API errors gracefully so text fallback still succeeds | Alter business response content |

---

## 7. End-to-End Request Lifecycle

### 7.1 Call Start (`POST /api/v1/sessions`)
1. Customer clicks **Start Call** in React.
2. FastAPI generates a UUID `session_id`, initializes an empty `SessionState` in Redis (`turn_count=0`, `is_authenticated=False`), and returns `201 Created` with `session_id`.

### 7.2 Voice Turn (`POST /api/v1/sessions/{session_id}/voice`)
1. Customer presses and holds (or toggles) the mic button, speaks, and stops recording.
2. React sends `multipart/form-data` with `audio` file to FastAPI.
3. FastAPI validates `session_id` existence in Redis and validates audio MIME type/size.
4. Whisper STT transcribes audio into text and checks quality signals (empty, silence, low log-prob).
5. If audio is unusable, FastAPI returns a polite retry prompt (synthesized via TTS) without polluting conversation history.
6. Otherwise, FastAPI invokes the compiled LangGraph orchestrator:
   - `load_session` node reads `SessionState` from Redis.
   - `classify_intent` node sends the transcript + rolling session history + active context (`last_order_id`, `is_authenticated`) to Groq for structured JSON intent classification.
   - Conditional router dispatches to `auth_agent`, `order_agent`, `complaint_agent`, `refund_agent`, `auth_required`, `fallback`, or `goodbye`.
   - Selected sub-agent executes deterministic PostgreSQL operations and returns `AgentOutput`.
   - `persist_session` node merges `context_updates`, appends turn history, and writes updated `SessionState` back to Redis (or deletes on `goodbye`).
7. ElevenLabs TTS converts `customer_response` to MP3 bytes (if TTS fails, `audio_base64` is `null` and `tts_fallback: true` is returned).
8. FastAPI returns JSON with `audio_base64`, `transcript`, `response_text`, `intent`, `agent`, `status`, `latency_ms`, and `session_ended`.
9. React plays the audio (or displays text fallback if audio is unavailable).

### 7.3 Call End (`DELETE /api/v1/sessions/{session_id}`)
1. Customer clicks **End Call** (or closes session after `goodbye`).
2. FastAPI deletes `session:{session_id}` from Redis and returns `200 OK`.

---

## 8. Data Flow Between Components

| Boundary | Payload / Data Type | Direction |
|---|---|---|
| React -> FastAPI | `multipart/form-data` (`audio: UploadFile`) | Client -> Server |
| FastAPI -> Whisper STT | Audio bytes + filename + MIME type | API -> STT Service |
| Whisper STT -> Orchestrator | `STTResult(text, confidence, is_valid, failure_reason)` | STT -> Graph Input |
| Redis -> Orchestrator | `SessionState` JSON | Redis -> `load_session` |
| Orchestrator -> Groq | System prompt + rolling `conversation_history` + current transcript | `classify_intent` -> Groq API |
| Groq -> Orchestrator | `IntentClassification` JSON (Pydantic-validated) | Groq API -> `classify_intent` |
| Orchestrator -> Sub-Agent | `AgentInput` (Pydantic model) | Graph Node -> Sub-Agent |
| Sub-Agent <-> PostgreSQL | Parameterized SQLAlchemy queries / ORM rows | Sub-Agent <-> Postgres |
| Sub-Agent -> Orchestrator | `AgentOutput` (Pydantic model) | Sub-Agent -> Graph Node |
| Orchestrator -> Redis | Updated `SessionState` JSON (with TTL) | `persist_session` -> Redis |
| Orchestrator -> ElevenLabs | `customer_response: str` | API -> TTS Service |
| ElevenLabs -> FastAPI | Raw MP3 `bytes` | TTS Service -> API |
| FastAPI -> React | `VoiceTurnResponse` JSON (`audio_base64`, `response_text`, metadata, `latency_ms`) | Server -> Client |

---

## 9. External Service Dependencies

| Service | Purpose | Failure Mode & Impact |
|---|---|---|
| **Groq API** | LLM intent classification & entity extraction (plus recommended Whisper STT) | Rate limits, timeouts, malformed JSON -> handled by retry + graceful fallback response |
| **ElevenLabs API** | Text-to-Speech synthesis (`audio/mpeg`) | Quota/network timeout -> graceful degradation returning `response_text` with `audio_base64: null` |
| **PostgreSQL** | Persistent store for customers, orders, complaints, refunds | Connection pool exhaustion / constraint errors -> structured error `AgentOutput` |
| **Redis** | Ephemeral per-call `SessionState` store | Connection failure -> `503 Service Unavailable` with clear diagnostic |
| **AWS EC2** | Production Docker Compose hosting target | Network/security group/env misconfiguration -> mitigated via deployment runbook & healthchecks |

---

## 10. Existing Design Decisions (Non-Negotiable Baseline)

Preserved directly from [00-original-system-design.md](00-original-system-design.md):
1. **Single Redis Writer:** Only the LangGraph orchestrator writes to Redis; sub-agents are strictly stateless.
2. **One Call = One Session:** Session is created at call start and destroyed at call end; no cross-call resume.
3. **Pure LLM Routing:** Intent classification uses Groq LLM only — no keyword or hybrid keyword+LLM routing.
4. **Request-Response REST Audio:** Full audio clips are submitted over REST; no WebSockets or chunked audio streaming.
5. **Monorepo Single FastAPI App:** All 4 sub-agents are Python modules inside one FastAPI backend; no microservices.
6. **Vertical-Slice-First Build Order:** Complete the full end-to-end pipeline for **Order Agent** (`React -> FastAPI -> Whisper -> LangGraph -> Order Agent -> Postgres -> ElevenLabs -> React`) before implementing Auth, Complaint, and Refund agents.
7. **2-Minute Explainability Self-Check:** Each agent must be explainable unaided in under 2 minutes before moving on.

---

## 11. Known Limitations

1. **Sequential Latency:** Non-streaming REST STT + LLM + DB + TTS adds latencies serially (~2.0s–4.5s per turn).
2. **Weak Authentication by Design:** Spoken mobile-number verification without OTP is an intentional MVP scope boundary and is **not** production-grade security.
3. **Mock E-Commerce Data:** Orders, customers, complaints, and refunds use seeded mock records rather than live payment/logistics integrations.
4. **No Cross-Call Memory:** Ending a call permanently deletes Redis session context (though created complaints/cancellations/returns/escalations persist in PostgreSQL).
5. **English-First Voice UX:** Prompts, voice formatting, and STT/TTS tuning prioritize English customer care interactions.
6. **Single-Node Deployment:** Docker Compose on a single AWS EC2 instance does not include multi-node HA clustering.

---

## 12. Unresolved Architectural Questions

All 9 open gaps from the original system design (with **Gaps 1, 3, and 5** flagged as priority interface blockers) plus 3 supplementary implementation questions are resolved in [02-architecture-finalization.md](02-architecture-finalization.md):
- **Gap 1 (Priority):** Multi-turn conversation handling & exact Redis `SessionState` schema.
- **Gap 2:** Mobile-number-only authentication strength & authorization policy.
- **Gap 3 (Priority):** Intent-not-recognized / low-confidence / malformed LLM output fallback.
- **Gap 4:** STT failure, silence, background noise, and hallucination handling.
- **Gap 5 (Priority):** Standardized `AgentInput` / `AgentOutput` sub-agent contract.
- **Gap 6:** Voice-friendly complaint ticket ID generation and persistence.
- **Gap 7:** End-to-end latency budget across all pipeline stages.
- **Gap 8:** Secrets and configuration management (`.env`, `.env.example`, EC2).
- **Gap 9:** Structured logging and observability taxonomy.
- **Supplementary Q1–Q3:** Whisper runtime (Groq Whisper API vs. local), REST audio response envelope (`audio_base64` JSON vs. raw binary), and vertical-slice auth gate ergonomics.
