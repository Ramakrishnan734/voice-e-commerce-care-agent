# Phase 3: Implementation Roadmap

> **Status:** Approved (2026-12-09)  
> **Strategy:** Dependency-Aware, Vertical-Slice-First (Order Pipeline End-to-End before Auth/Complaint/Refund)  
> **Date:** 2026-12-09

---

## Roadmap Overview & Vertical-Slice Rationale

Per **Architectural Principle 4.6 (Vertical-Slice-First Development)**, the first working end-to-end voice pipeline (`React -> FastAPI -> Whisper -> LangGraph -> Order Agent -> PostgreSQL -> ElevenLabs -> React`) is completed in **Milestones 03–08**. Only after this vertical slice is verified end-to-end are the remaining three sub-agents (**Authentication**, **Complaint**, **Refund**) implemented in **Milestones 09–11**, followed by full E2E hardening, Docker/EC2 deployment, and final validation (**Milestones 12–14**).

| No. | Milestone | Phase | Doc Path |
|---|---|---|---|
| 01 | Project Analysis | Analysis | `docs/milestones/01-project-analysis.md` |
| 02 | Architecture Validation & Roadmap | Architecture | `docs/milestones/02-architecture-validation.md` |
| 03 | Project Scaffolding & Infrastructure | Foundation | `docs/milestones/03-project-scaffolding.md` |
| 04 | Input Audio Pipeline (Whisper STT) | Vertical Slice | `docs/milestones/04-input-audio-pipeline.md` |
| 05 | LangGraph Orchestrator, Redis Session & Routing | Vertical Slice | `docs/milestones/05-orchestrator-and-routing.md` |
| 06 | Order Agent (Vertical Slice Core) | Vertical Slice | `docs/milestones/06-order-agent.md` |
| 07 | Output Audio Pipeline (ElevenLabs TTS) | Vertical Slice | `docs/milestones/07-output-tts-pipeline.md` |
| 08 | React Frontend & Vertical Slice Verification | Vertical Slice | `docs/milestones/08-frontend-vertical-slice.md` |
| 09 | Authentication Agent | Sub-Agent Expansion | `docs/milestones/09-authentication-agent.md` |
| 10 | Complaint Agent | Sub-Agent Expansion | `docs/milestones/10-complaint-agent.md` |
| 11 | Refund Agent | Sub-Agent Expansion | `docs/milestones/11-refund-agent.md` |
| 12 | End-to-End Testing & Hardening | QA & Hardening | `docs/milestones/12-end-to-end-testing.md` |
| 13 | Dockerization & AWS EC2 Deployment | DevOps | `docs/milestones/13-docker-and-deployment.md` |
| 14 | Final Validation & Portfolio Handoff | Handoff | `docs/milestones/14-final-validation.md` |
| 15 | OTP Authentication Backend Foundation | Security Upgrade | `docs/milestones/15-otp-auth-foundation.md` |
| 16 | Backend OTP Auth Flow, Endpoints & Authz Enforcement | Security Upgrade | `docs/milestones/16-otp-backend-flow.md` |
| 17 | React 6-Digit OTP Keypad UI & Full E2E Verification | Security Upgrade | `docs/milestones/17-otp-frontend-and-e2e.md` |

---

## Detailed Milestone Specifications

### Milestone 01: Project Analysis
- **Milestone number:** 01
- **Milestone name:** Project Analysis
- **Objective:** Inspect the supplied system design and workspace, and produce a comprehensive Phase 1 technical analysis.
- **Scope:** Repository/Git initialization, `.gitignore`, archiving `docs/00-original-system-design.md`, and writing `docs/01-project-analysis.md`.
- **Features:** Complete 12-section system analysis covering overview, problem statement, FR/NFRs, architecture diagram, component responsibilities, request lifecycle, data flow, dependencies, constraints, and unresolved questions.
- **Files expected to be created:** `.gitignore`, `docs/00-original-system-design.md`, `docs/01-project-analysis.md`, `docs/milestones/01-project-analysis.md`.
- **Existing files expected to be modified:** None.
- **Dependencies:** Supplied system design document.
- **Functions and classes expected:** None (documentation milestone).
- **Expected inputs and outputs:** Input: System design spec. Output: Validated `01-project-analysis.md`.
- **Database changes:** None.
- **API changes:** None.
- **Testing requirements:** Manual verification of completeness against all 12 required sections.
- **Completion criteria:** All sections complete, committed to Git, and milestone doc created.

---

### Milestone 02: Architecture Validation & Roadmap
- **Milestone number:** 02
- **Milestone name:** Architecture Validation & Roadmap
- **Objective:** Resolve all 9 architectural gaps, finalize DB schema, agent I/O contracts, LangGraph topology, and produce the implementation roadmap and status tracker.
- **Scope:** `docs/02-architecture-finalization.md`, `docs/03-implementation-roadmap.md`, `docs/PROJECT_STATUS.md`, `docs/milestones/02-architecture-validation.md`.
- **Features:** Gap-by-gap resolutions (Gaps 1–9), supplementary technical decisions, Pydantic contract specs, PostgreSQL schema spec, 14-milestone roadmap, and canonical status tracker.
- **Files expected to be created:** `docs/02-architecture-finalization.md`, `docs/03-implementation-roadmap.md`, `docs/PROJECT_STATUS.md`, `docs/milestones/02-architecture-validation.md`.
- **Existing files expected to be modified:** None.
- **Dependencies:** Milestone 01.
- **Functions and classes expected:** Specifications only (no code).
- **Expected inputs and outputs:** Input: `01-project-analysis.md`. Output: Approved architecture & roadmap.
- **Database changes:** Schema designed (not yet applied).
- **API changes:** API contracts designed (not yet implemented).
- **Testing requirements:** Cross-document consistency check and user approval of flagged decisions.
- **Completion criteria:** User approves flagged decisions and roadmap.

---

### Milestone 03: Project Scaffolding & Infrastructure
- **Milestone number:** 03
- **Milestone name:** Project Scaffolding & Infrastructure
- **Objective:** Establish the Python 3.12 FastAPI backend skeleton, structured logging, Pydantic config, PostgreSQL schema + seed data, Redis client, and local Docker Compose dev services (Postgres + Redis).
- **Scope:** Monorepo `backend/` structure, `.env.example`, `docker-compose.dev.yml`, SQLAlchemy models, SQL init/seed script, FastAPI `/health` endpoint.
- **Features:** Config loading, JSON logging with `request_id` and PII masking, DB connection pool, Redis health check, 4-table PostgreSQL schema with `complaint_ticket_seq` and 3 mock customers / 6 mock orders.
- **Files expected to be created:** `backend/pyproject.toml`, `backend/requirements.txt`, `backend/app/main.py`, `backend/app/core/config.py`, `backend/app/core/logging.py`, `backend/app/db/session.py`, `backend/app/db/models.py`, `backend/app/db/init.sql`, `backend/app/db/seed.py`, `backend/app/contracts/agent_contracts.py`, `backend/app/contracts/session_contracts.py`, `backend/app/api/routes/health.py`, `.env.example`, `docker-compose.dev.yml`, `backend/tests/test_health.py`.
- **Existing files expected to be modified:** `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 02 approved.
- **Functions and classes expected:** `Settings`, `get_settings()`, `configure_logging()`, `mask_mobile_number()`, `Base`, `Customer`, `Order`, `Complaint`, `Refund`, `AgentInput`, `AgentOutput`, `BaseSubAgent`, `SessionState`, `health_check()`.
- **Expected inputs and outputs:** `GET /health` -> `{"status": "ok", "postgres": "ok", "redis": "ok"}`.
- **Database changes:** Create `customers`, `orders`, `complaints`, `refunds` tables, `complaint_ticket_seq`, indexes, and seed mock data.
- **API changes:** `GET /health`.
- **Testing requirements:** Pytest health & DB/Redis connectivity tests; schema & seed verification.
- **Completion criteria:** FastAPI starts on Python 3.12, `/health` reports Postgres & Redis healthy, tests pass.

---

### Milestone 04: Input Audio Pipeline (Whisper STT)
- **Milestone number:** 04
- **Milestone name:** Input Audio Pipeline (Whisper STT)
- **Objective:** Implement audio validation and Whisper speech-to-text transcription with silence/noise/hallucination filtering and error handling.
- **Scope:** `AudioValidator`, `STTService` ABC, `GroqWhisperSTTService`, and a testable transcription helper/endpoint.
- **Features:** MIME type & file size validation, Groq Whisper `verbose_json` transcription, silence/low-logprob/hallucination detection, `STTProviderError` graceful handling.
- **Files expected to be created:** `backend/app/services/stt/base.py`, `backend/app/services/stt/audio_validator.py`, `backend/app/services/stt/groq_whisper.py`, `backend/app/contracts/stt_contracts.py`, `backend/tests/test_stt.py`.
- **Existing files expected to be modified:** `backend/app/core/config.py`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 03.
- **Functions and classes expected:** `STTResult`, `AudioValidationError`, `STTProviderError`, `AudioValidator.validate()`, `STTService.transcribe()`, `GroqWhisperSTTService.transcribe()`.
- **Expected inputs and outputs:** Input: `(audio_bytes, filename, content_type)`. Output: `STTResult(text, is_valid, failure_reason, avg_logprob, no_speech_prob, latency_ms)`.
- **Database changes:** None.
- **API changes:** Internal service ready for voice endpoint (plus optional dev-only/testable transcription verification).
- **Testing requirements:** Unit tests for MIME/size rejection, empty/silence/hallucination filtering, mocked Groq API error handling, and live Groq Whisper test if `GROQ_API_KEY` is provided.
- **Completion criteria:** All STT unit tests pass; live Whisper test verified (or explicitly noted if key absent).

---

### Milestone 05: LangGraph Orchestrator, Redis Session & Routing
- **Milestone number:** 05
- **Milestone name:** LangGraph Orchestrator, Redis Session & Routing
- **Objective:** Build the session lifecycle API, Redis single-writer session store, Groq pure-LLM intent classifier, and LangGraph state machine.
- **Scope:** Session endpoints (`POST /api/v1/sessions`, `DELETE /api/v1/sessions/{id}`), `RedisSessionStore`, `GroqIntentClassifier`, LangGraph `StateGraph` with routing, auth gate, fallback, goodbye, and single-writer persistence.
- **Features:** Sliding 1800s TTL, rolling 10-message history, pure-LLM structured JSON routing with 1-retry JSON repair, confidence threshold `0.70`, bounded clarification (`clarification_count`), post-auth pending intent resume.
- **Files expected to be created:** `backend/app/services/session_store.py`, `backend/app/orchestrator/intent_classifier.py`, `backend/app/orchestrator/state.py`, `backend/app/orchestrator/graph.py`, `backend/app/orchestrator/nodes.py`, `backend/app/api/routes/sessions.py`, `backend/tests/test_session_store.py`, `backend/tests/test_orchestrator.py`.
- **Existing files expected to be modified:** `backend/app/main.py`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestones 03, 04.
- **Functions and classes expected:** `RedisSessionStore` (`create_session`, `get_session`, `save_session`, `delete_session`), `IntentClassification`, `GroqIntentClassifier.classify()`, `OrchestratorGraph` (`load_session_node`, `classify_intent_node`, `route_intent`, `fallback_node`, `goodbye_node`, `persist_session_node`).
- **Expected inputs and outputs:** Input: `(session_id, stt_result)`. Output: `OrchestratorResult(response_text, intent, agent_name, status, session_ended, structured_data, latency_ms)`.
- **Database changes:** None.
- **API changes:** `POST /api/v1/sessions`, `DELETE /api/v1/sessions/{session_id}`.
- **Testing requirements:** Unit & integration tests for Redis TTL/CRUD, single-writer invariant, Groq routing mocks, JSON repair retry, fallback after 2 clarifications, and multi-turn context preservation.
- **Completion criteria:** Session APIs and LangGraph orchestrator pass all tests.

---

### Milestone 06: Order Agent (Vertical Slice Core)
- **Milestone number:** 06
- **Milestone name:** Order Agent (Vertical Slice Core)
- **Objective:** Implement the first stateless sub-agent (`OrderAgent`) as the canonical template for all future agents, backed by PostgreSQL repository logic.
- **Scope:** `OrderRepository`, `OrderAgent(BaseSubAgent)`, orchestrator wiring for `order` intent, and temporary text-turn verification or voice route wiring.
- **Features:** Track order (by explicit ID or authenticated customer's latest order), cancel order (with `placed`/`confirmed`/`packed` rule + auto pending refund creation for `paid` orders), return order (with `delivered` + `return_window_days` rule), voice-friendly formatting.
- **Files expected to be created:** `backend/app/repositories/order_repository.py`, `backend/app/agents/order_agent.py`, `backend/tests/test_order_agent.py`.
- **Existing files expected to be modified:** `backend/app/orchestrator/nodes.py`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 05.
- **Functions and classes expected:** `OrderRepository` (`get_by_order_id`, `get_latest_by_customer`, `cancel_order`, `request_return`), `OrderAgent.execute(request: AgentInput) -> AgentOutput`.
- **Expected inputs and outputs:** Input: `AgentInput(intent="order", sub_action="track|cancel|return", ...)`. Output: `AgentOutput` with `context_updates.last_order_id`.
- **Database changes:** Reads/updates `orders` and inserts into `refunds` on paid order cancellation.
- **API changes:** None (wired into orchestrator).
- **Testing requirements:** Unit & DB integration tests for track, cancel (valid + shipped/delivered rejection), return (valid + expired window rejection), multi-turn `"cancel it"` using `last_order_id`.
- **Completion criteria:** All Order Agent tests pass against real PostgreSQL; 2-minute self-check documented.

---

### Milestone 07: Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint
- **Milestone number:** 07
- **Milestone name:** Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint
- **Objective:** Integrate ElevenLabs TTS and expose the complete `POST /api/v1/sessions/{session_id}/voice` REST endpoint completing the backend vertical slice.
- **Scope:** `TTSService` ABC, `ElevenLabsTTSService`, voice text sanitizer, `POST /api/v1/sessions/{session_id}/voice` route.
- **Features:** MP3 synthesis via ElevenLabs (`eleven_flash_v2_5`), base64 encoding into `VoiceTurnResponse`, graceful `tts_fallback: true` when ElevenLabs fails/times out, per-stage `latency_ms` reporting.
- **Files expected to be created:** `backend/app/services/tts/base.py`, `backend/app/services/tts/elevenlabs_tts.py`, `backend/app/contracts/voice_contracts.py`, `backend/app/api/routes/voice.py`, `backend/tests/test_tts.py`, `backend/tests/test_voice_endpoint.py`.
- **Existing files expected to be modified:** `backend/app/main.py`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestones 04, 05, 06.
- **Functions and classes expected:** `TTSService.synthesize()`, `ElevenLabsTTSService.synthesize()`, `VoiceTurnResponse`, `process_voice_turn()`.
- **Expected inputs and outputs:** `POST /api/v1/sessions/{id}/voice` (`multipart/form-data` audio) -> `VoiceTurnResponse` JSON.
- **Database changes:** None.
- **API changes:** `POST /api/v1/sessions/{session_id}/voice`.
- **Testing requirements:** Unit tests for TTS success + fallback on API error; FastAPI `TestClient` integration test for full STT -> Orchestrator -> OrderAgent -> Postgres -> TTS pipeline.
- **Completion criteria:** Backend vertical slice executes end-to-end and passes all tests.

---

### Milestone 08: React Frontend & Vertical Slice Verification
- **Milestone number:** 08
- **Milestone name:** React Frontend & Vertical Slice Verification
- **Objective:** Build the minimal React mic-button UI and verify the complete browser-to-backend-to-browser vertical slice for Order Management.
- **Scope:** Vite + React app (`frontend/`), `MediaRecorder` audio capture hook, API client, minimal call UI (Start/End Call, Mic button, recording/processing/speaking/error states, audio playback + transcript/response display).
- **Features:** Single-button voice interaction, automatic MP3 playback from `audio_base64`, text fallback display if `tts_fallback` is true, CORS config in FastAPI.
- **Files expected to be created:** `frontend/package.json`, `frontend/vite.config.js`, `frontend/index.html`, `frontend/src/App.jsx`, `frontend/src/App.css`, `frontend/src/api/voiceApi.js`, `frontend/src/hooks/useVoiceRecorder.js`.
- **Existing files expected to be modified:** `backend/app/main.py` (CORS), `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 07.
- **Functions and classes expected:** `useVoiceRecorder()`, `startSession()`, `sendVoiceTurn()`, `endSession()`, `App`.
- **Expected inputs and outputs:** Mic audio in browser -> spoken audio + status feedback in browser.
- **Database changes:** None.
- **API changes:** CORS enabled for frontend origin.
- **Testing requirements:** Frontend build check (`npm run build`), UI state verification, and end-to-end Order vertical-slice test.
- **Completion criteria:** Complete Order vertical slice works end-to-end from React mic to speaker playback.

---

### Milestone 09: Authentication Agent
- **Milestone number:** 09
- **Milestone name:** Authentication Agent
- **Objective:** Implement the stateless `AuthAgent` (mobile-number verification without OTP) and enable post-auth intent resumption in the orchestrator.
- **Scope:** `CustomerRepository`, `AuthAgent(BaseSubAgent)`, mobile normalization & 3-attempt lockout, orchestrator auth-gate & `pending_intent` resume.
- **Features:** Spoken mobile number extraction/normalization, DB lookup, max 3 failed attempts per session, log masking, automatic execution of paused intent once authenticated.
- **Files expected to be created:** `backend/app/repositories/customer_repository.py`, `backend/app/agents/auth_agent.py`, `backend/tests/test_auth_agent.py`.
- **Existing files expected to be modified:** `backend/app/orchestrator/nodes.py`, `backend/app/orchestrator/graph.py`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 08 (validated Order template).
- **Functions and classes expected:** `CustomerRepository.get_by_mobile()`, `normalize_mobile_number()`, `AuthAgent.execute()`.
- **Expected inputs and outputs:** Input: `AgentInput(intent="auth", ...)`. Output: `AgentOutput` with `context_updates.auth_update`.
- **Database changes:** Reads `customers`.
- **API changes:** None.
- **Testing requirements:** Unit & integration tests for valid mobile, invalid mobile, 3-attempt lockout, and post-auth resume of protected Order action.
- **Completion criteria:** All Auth tests pass; 2-minute self-check documented.

---

### Milestone 10: Complaint Agent
- **Milestone number:** 10
- **Milestone name:** Complaint Agent
- **Objective:** Implement the stateless `ComplaintAgent` for raising and checking e-commerce complaints with voice-friendly `CMP-XXXX` ticket IDs.
- **Scope:** `ComplaintRepository`, `ComplaintAgent(BaseSubAgent)`, voice ticket formatter, duplicate-open-complaint prevention.
- **Features:** Raise complaint (`damaged_item`, `wrong_item`, `missing_item`, `defective`, `other`), check complaint status, verify customer ownership of order, format `CMP-1001` for TTS.
- **Files expected to be created:** `backend/app/repositories/complaint_repository.py`, `backend/app/agents/complaint_agent.py`, `backend/tests/test_complaint_agent.py`.
- **Existing files expected to be modified:** `backend/app/orchestrator/nodes.py`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 09.
- **Functions and classes expected:** `ComplaintRepository` (`create_complaint`, `get_by_ticket_id`, `find_open_duplicate`), `format_ticket_for_voice()`, `ComplaintAgent.execute()`.
- **Expected inputs and outputs:** Input: `AgentInput(intent="complaint", ...)`. Output: `AgentOutput` with `context_updates.last_ticket_id`.
- **Database changes:** Inserts/reads `complaints` using `complaint_ticket_seq`.
- **API changes:** None.
- **Testing requirements:** Unit & Postgres tests for ticket creation, sequence increment, duplicate prevention, and unauthorized order rejection.
- **Completion criteria:** All Complaint tests pass; 2-minute self-check documented.

---

### Milestone 11: Refund Agent
- **Milestone number:** 11
- **Milestone name:** Refund Agent
- **Objective:** Implement the stateless `RefundAgent` for checking refund status and escalating eligible delayed/failed refunds.
- **Scope:** `RefundRepository`, `RefundAgent(BaseSubAgent)`, backend-enforced escalation eligibility rules.
- **Features:** Check refund status by `refund_id` or `order_id` (including `last_order_id` from context), escalate eligible refunds (`pending`/`processing`/`failed`, not already escalated, SLA breached or failed).
- **Files expected to be created:** `backend/app/repositories/refund_repository.py`, `backend/app/agents/refund_agent.py`, `backend/tests/test_refund_agent.py`.
- **Existing files expected to be modified:** `backend/app/orchestrator/nodes.py`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 09.
- **Functions and classes expected:** `RefundRepository` (`get_by_refund_id`, `get_by_order_id`, `escalate_refund`), `RefundAgent.execute()`.
- **Expected inputs and outputs:** Input: `AgentInput(intent="refund", ...)`. Output: `AgentOutput` with `context_updates.last_refund_id`.
- **Database changes:** Reads/updates `refunds`.
- **API changes:** None.
- **Testing requirements:** Unit & Postgres tests for status check, valid escalation, already-escalated rejection, completed-refund rejection, and multi-turn reference.
- **Completion criteria:** All Refund tests pass; 2-minute self-check documented.

---

### Milestone 12: End-to-End Testing & Hardening
- **Milestone number:** 12
- **Milestone name:** End-to-End Testing & Hardening
- **Objective:** Execute comprehensive unit, integration, and end-to-end scenario tests across all 4 agents, multi-turn flows, and failure modes.
- **Scope:** Full E2E test suite covering all 8+ required scenarios from Master Prompt Section 11, latency verification, and bug fixes.
- **Features:** Automated E2E tests for track, cancel, damaged complaint, refund status, refund escalation, ambiguous fallback, unclear audio, and multi-turn `"it"` follow-up.
- **Files expected to be created:** `backend/tests/test_e2e_scenarios.py`, `docs/API_REFERENCE.md`, `docs/DATABASE_SCHEMA.md`.
- **Existing files expected to be modified:** Any files fixed during QA, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestones 08–11.
- **Functions and classes expected:** E2E test fixtures and scenario runners.
- **Expected inputs and outputs:** Full test suite execution report with zero unaddressed critical defects.
- **Database changes:** None.
- **API changes:** None (verified stable).
- **Testing requirements:** `pytest` full suite + `npm run build` + live API verification where keys are available.
- **Completion criteria:** All tests pass and results are recorded in `12-end-to-end-testing.md`.

---

### Milestone 13: Dockerization & AWS EC2 Deployment
- **Milestone number:** 13
- **Milestone name:** Dockerization & AWS EC2 Deployment
- **Objective:** Containerize the full application (Backend, Frontend/Nginx, PostgreSQL, Redis) and provide a verified AWS EC2 deployment runbook.
- **Scope:** Production `Dockerfile`s, `docker-compose.yml`, Nginx reverse proxy for React + `/api` routing, `docs/DEPLOYMENT_AWS_EC2.md`.
- **Features:** Single-command `docker compose up --build`, automatic DB schema/seed init, healthchecks, non-root containers, EC2 security group & `.env` permissions guide.
- **Files expected to be created:** `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`, `docker-compose.yml`, `docs/DEPLOYMENT_AWS_EC2.md`.
- **Existing files expected to be modified:** `.env.example`, `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 12.
- **Functions and classes expected:** Container orchestration configs.
- **Expected inputs and outputs:** Running multi-container stack reachable via Nginx on port 80.
- **Database changes:** Automated Postgres init in container.
- **API changes:** Nginx proxies `/api/*` to FastAPI `:8000`.
- **Testing requirements:** `docker compose build` and `docker compose up` smoke test (`/health`, session creation, frontend serving).
- **Completion criteria:** Full Docker stack builds and passes smoke tests cleanly.

---

### Milestone 14: Final Validation & Portfolio Handoff
- **Milestone number:** 14
- **Milestone name:** Final Validation & Portfolio Handoff
- **Objective:** Perform final checklist verification against all Master Prompt requirements, update `README.md` and `PROJECT_STATUS.md`, and complete project handoff.
- **Scope:** Root `README.md`, final audit of secrets/Git/tests/docs, `docs/milestones/14-final-validation.md`.
- **Features:** Complete portfolio-ready `README.md`, verified checklist of all 13 validation items from Phase 7.
- **Files expected to be created:** `README.md`, `docs/milestones/14-final-validation.md`.
- **Existing files expected to be modified:** `docs/PROJECT_STATUS.md`.
- **Dependencies:** Milestone 13.
- **Functions and classes expected:** None.
- **Expected inputs and outputs:** Verified production-ready repository.
- **Database changes:** None.
- **API changes:** None.
- **Testing requirements:** Final regression run (`pytest`, `npm run build`, `docker compose config`), secret scan (`git diff` / `git ls-files`).
- **Completion criteria:** All 14 baseline milestones Completed (or explicitly disclosed if external keys unavailable), `PROJECT_STATUS.md` 100% synchronized.

---

## Post-MVP Security Upgrade Phase (Milestones 15–17 — Approved `2026-12-10`)

Appended cleanly without renumbering completed Milestones 01–14 to upgrade mobile-number-only authentication to backend-enforced, typed-only 6-digit OTP verification.

### Milestone 15: OTP Authentication Backend Foundation
- **Objective:** Implement CSPRNG OTP generation, HMAC-SHA256 hashing, swappable dev/prod `OTPDeliveryService` with production mock-block guard, `customers.is_phone_verified`, OTP log redaction, plaintext-free Redis `SessionAuthState`, per-session Redis mutex, and cross-session HMAC rate-limit counters.
- **Dependencies:** Milestone 14.
- **Completion criteria:** All M15 unit/integration tests and all 81 existing backend tests pass (`89 passed`), docs updated, committed & pushed.

### Milestone 16: Backend OTP Auth Flow, Endpoints & Authorization Enforcement
- **Objective:** Implement 2-step OTP flow in stateless `AuthAgent` + `OrchestratorGraph`, typed-only `POST /api/v1/sessions/{id}/auth/otp/verify` & `/resend`, dev-only `GET /api/v1/dev/otp/{id}`, strict anti-enumeration decoy challenges, spoken-OTP refusal, `is_otp_verified` enforcement across all protected agents, backend field stripping on unauthenticated `order.track`, and full security test suite.
- **Dependencies:** Milestone 15.
- **Completion criteria:** All backend unit, E2E, and security tests pass; docs updated, committed & pushed.

### Milestone 17: React 6-Digit OTP Keypad UI & Full E2E Verification
- **Objective:** Implement React 6-digit OTP input component (`OtpVerificationCard.jsx`) with auto-focus, paste, leading-zero preservation, 6-digit validation, resend cooldown UI, localhost-only Dev Mode Mock OTP badge, and end-to-end verification of all 5 live voice+OTP scenarios.
- **Dependencies:** Milestone 16.
- **Completion criteria:** Frontend tests, Vite build, prod npm audit, backend tests, browser checks, and all 5 live scenarios pass; docs synced, committed & pushed.
