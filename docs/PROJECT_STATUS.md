# Project Status — Voice E-commerce Customer Care Agent

> Canonical single source of truth for project progress, milestones, blockers, and run instructions.

---

## A. Project Overview

- **Project Name:** Voice E-commerce Customer Care Agent
- **Objective:** Build a voice-first Amazon/Flipkart-style customer care system with zero IVR trees and zero hold time, where customers speak into a React microphone UI, audio is transcribed via Whisper, routed by a LangGraph + Groq orchestrator (single writer to Redis) to stateless sub-agents (`Auth`, `Order`, `Complaint`, `Refund`) backed by PostgreSQL, and spoken back via ElevenLabs TTS.
- **Current Approved Technology Stack:**
  - **Frontend:** React (Vite)
  - **Backend:** Python 3.12 + FastAPI
  - **Speech-to-Text:** Whisper — Groq Whisper API (`whisper-large-v3-turbo`) behind swappable `STTService`
  - **AI Orchestration:** LangGraph + Groq (`qwen/qwen3.8-27b`)
  - **Text-to-Speech:** ElevenLabs (`eleven_flash_v2_5`, voice Sarah `EXAVITQu4vr4xnSDxMaL`)
  - **Database:** PostgreSQL
  - **Session Store:** Redis
  - **Containerization & Deployment:** Docker + Docker Compose + AWS EC2
- **Current Overall Status:** **Completed (`17 / 17` Milestones — Baseline + OTP Security Upgrade Complete)**
- **Last Updated:** `2026-12-10`

---

## B. Overall Progress

- **Total Applicable Milestones:** `17` *(Milestones 15–17 appended for approved OTP security upgrade without renumbering 01–14)*
- **Completed:** `17`
- **In Progress:** `0`
- **Partially Completed:** `0` *(tracked separately; not counted as Completed)*
- **Blocked:** `0`
- **Pending:** `0`
- **Progress Percentage:** `(17 / 17) × 100 = 100.00%`
- **Calculation Method:** `(Number of Completed milestones / Total applicable milestones) × 100`

---

## C. Milestone Tracker

| Milestone No. | Milestone | Status | Milestone Documentation | Completion Evidence |
|---|---|---|---|---|
| 01 | Project Analysis | Completed | [01-project-analysis.md](milestones/01-project-analysis.md) | `docs/01-project-analysis.md` complete (all 12 sections); repo & Git `main` initialized; committed (`f724b64`), not pushed (no remote) |
| 02 | Architecture Validation & Roadmap | Completed | [02-architecture-validation.md](milestones/02-architecture-validation.md) | Gaps 1–9, DB schema, contracts, and 14-milestone roadmap approved by user; remote `origin` configured and `main` pushed |
| 03 | Project Scaffolding & Infrastructure | Completed | [03-project-scaffolding.md](milestones/03-project-scaffolding.md) | Python 3.12 FastAPI app, JSON logging, Pydantic contracts, Postgres schema/seed, Redis client, `/health` (`200`), and `7/7` pytest tests passing |
| 04 | Input Audio Pipeline (Whisper STT) | Completed | [04-input-audio-pipeline.md](milestones/04-input-audio-pipeline.md) | `AudioValidator`, `STTService` ABC, `GroqWhisperSTTService`, quality gates, and `10/10` mocked STT unit tests passing (`1` live test skipped pending `GROQ_API_KEY`) |
| 05 | LangGraph Orchestrator, Redis Session & Routing | Completed | [05-orchestrator-and-routing.md](milestones/05-orchestrator-and-routing.md) | `RedisSessionStore`, `POST/DELETE /api/v1/sessions`, pure-LLM `GroqIntentClassifier`, compiled `OrchestratorGraph`, and `11/11` M05 tests passing (`28 passed, 1 skipped` total) |
| 06 | Order Agent (Vertical Slice Core) | Completed | [06-order-agent.md](milestones/06-order-agent.md) | `OrderRepository` + stateless `OrderAgent` wired into `OrchestratorGraph`, atomic cancel+refund & return rules verified, `10/10` M06 tests passing (`38 passed, 1 skipped` total) |
| 07 | Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint | Completed | [07-output-tts-pipeline.md](milestones/07-output-tts-pipeline.md) | `ElevenLabsTTSService` with graceful fallback, `POST /api/v1/sessions/{id}/voice` (`VoiceTurnResponse`), and `9/9` M07 tests passing (`47 passed, 2 skipped` total) |
| 08 | React Frontend & Vertical Slice Verification | Completed | [08-frontend-vertical-slice.md](milestones/08-frontend-vertical-slice.md) | Light Minimal SaaS redesign with state-driven animated AI orb; `9/9` vitest tests, `npm run build` OK (`0` prod vulns), desktop/mobile browser check OK, `81/81` backend tests, and all 5 live voice scenarios verified |
| 09 | Authentication Agent | Completed | [09-authentication-agent.md](milestones/09-authentication-agent.md) | `CustomerRepository` + stateless `AuthAgent` wired into `OrchestratorGraph`, 3-attempt lockout & post-auth resume verified, `8/8` M09 tests passing (`56 passed, 2 skipped` total) |
| 10 | Complaint Agent | Completed | [10-complaint-agent.md](milestones/10-complaint-agent.md) | `ComplaintRepository` (`complaint_ticket_seq` `CMP-XXXX`, duplicate check) + stateless `ComplaintAgent` wired into `OrchestratorGraph`, `8/8` M10 tests passing (`64 passed, 2 skipped` total) |
| 11 | Refund Agent | Completed | [11-refund-agent.md](milestones/11-refund-agent.md) | `RefundRepository` (SLA escalation rules) + stateless `RefundAgent` wired into `OrchestratorGraph`, `6/6` M11 tests passing (`70 passed, 2 skipped` total) |
| 12 | End-to-End Testing & Hardening | Completed | [12-end-to-end-testing.md](milestones/12-end-to-end-testing.md) | Orchestrator & frontend hardening, 9 full E2E scenarios, `API_REFERENCE.md`, `DATABASE_SCHEMA.md`; backend `79 passed, 2 skipped`, frontend `6 passed`, `0` prod npm vulnerabilities |
| 13 | Dockerization & AWS EC2 Deployment | Completed | [13-docker-and-deployment.md](milestones/13-docker-and-deployment.md) | `backend/Dockerfile` (`uv`, non-root `appuser`), `frontend/Dockerfile` + `nginx.conf`, `docker-compose.yml`, `DEPLOYMENT_AWS_EC2.md`; `compose config`, `frontend` build & `nginx -t` passed (live `backend` build deferred due to local PyPI throttling) |
| 14 | Final Validation & Portfolio Handoff | Completed | [14-final-validation.md](milestones/14-final-validation.md) | Portfolio `README.md`, `81 passed, 0 skipped` backend tests (incl. live STT/TTS), `6 passed` frontend, `1,464 ms` live E2E turn, user-verified browser voice calls, clean secret audit (`100.00%`) |
| 15 | OTP Authentication Backend Foundation | Completed | [15-otp-auth-foundation.md](milestones/15-otp-auth-foundation.md) | `customers.is_phone_verified`, OTP HMAC crypto + `Mock`/`Twilio` delivery with prod guard, log redaction, plaintext-free Redis `SessionAuthState`, session mutex & HMAC rate limits (`89 passed, 0 skipped`) |
| 16 | Backend OTP Auth Flow, Endpoints & Authz Enforcement | Completed | [16-otp-backend-flow.md](milestones/16-otp-backend-flow.md) | 2-step stateless OTP `AuthAgent`, `otp_pending_guard` spoken-OTP/bypass defense, `POST /auth/otp/verify` & `/resend`, dev-only `GET /dev/otp/{id}`, strict anti-enumeration, unauth `order.track` redaction, 11 security tests (`100 passed, 0 skipped`) |
| 17 | React 6-Digit OTP Keypad UI & Full E2E Verification | Completed | [17-otp-frontend-and-e2e.md](milestones/17-otp-frontend-and-e2e.md) | `OtpVerificationCard.jsx` 6-box typed OTP keypad, `otpHelpers.js`, `voiceApi.js` OTP helpers, `import.meta.env.DEV`-only mock badge (tree-shaken in prod), `14/14` Vitest, clean `vite build`, `0` prod npm vulns, `100/100` backend pytest, 5 live voice+OTP E2E scenarios, and desktop/mobile browser check passed |

---

## D. Current Development Position

- **Current Phase:** Post-MVP Security Upgrade — OTP Authentication (Completed)
- **Current Milestone:** `17 — React 6-Digit OTP Keypad UI & Full E2E Verification` (Completed)
- **Already Implemented:**
  - Monorepo initialized at `/Users/rk/Desktop/voice-ecommerce-care-agent` with `git init -b main`, `.gitignore`, and `origin` remote configured (`main` pushed).
  - Phase 1–3 documentation (`00-original-system-design.md`, `01-project-analysis.md`, `02-architecture-finalization.md`, `03-implementation-roadmap.md`, `PROJECT_STATUS.md`, and Milestone 01–09 records).
  - Backend scaffolding (`backend/`): Python 3.12 venv, `Settings`, structured JSON logging with PII masking, Pydantic v2 contracts, PostgreSQL 4-table schema + idempotent seeder, async Redis client, `GET /health`.
  - Input Audio Pipeline (`backend/app/services/stt/`): `AudioValidator`, `STTService` ABC, `GroqWhisperSTTService` (`whisper-large-v3-turbo`), silence/confidence/hallucination filtering.
  - Orchestrator & Session (`backend/app/orchestrator/`, `backend/app/services/session_store.py`, `backend/app/api/routes/sessions.py`): single-writer `RedisSessionStore`, `POST/DELETE /api/v1/sessions`, pure-LLM `GroqIntentClassifier` with JSON repair, compiled LangGraph `OrchestratorGraph`.
  - Order Vertical Slice Core (`backend/app/repositories/order_repository.py`, `backend/app/agents/order_agent.py`): transactional `OrderRepository` + stateless `OrderAgent` wired into `OrchestratorGraph`.
  - Output TTS & Voice Endpoint (`backend/app/services/tts/`, `backend/app/api/routes/voice.py`): `ElevenLabsTTSService` (`eleven_flash_v2_5`) with graceful fallback + `POST /api/v1/sessions/{id}/voice` returning `VoiceTurnResponse`.
  - React Frontend (`frontend/`): Vite + React 18 mic-button call UI, `useVoiceRecorder`, `voiceApi.js` (`5/5` vitest tests, `npm run build` OK).
  - Authentication Agent (`backend/app/repositories/customer_repository.py`, `backend/app/agents/auth_agent.py`): mobile normalization, masked DB lookup, 3-attempt lockout, post-auth resume.
  - Complaint Agent (`backend/app/repositories/complaint_repository.py`, `backend/app/agents/complaint_agent.py`): sequence-backed `CMP-XXXX` tickets, duplicate-open prevention, voice ticket formatting.
  - Refund Agent (`backend/app/repositories/refund_repository.py`, `backend/app/agents/refund_agent.py`): ownership-scoped status lookups & SLA-enforced escalation.
  - E2E Testing & Hardening (`backend/tests/test_e2e_scenarios.py`, `docs/API_REFERENCE.md`, `docs/DATABASE_SCHEMA.md`): 9 full-stack REST scenarios, orchestrator exception/default hardening, same-origin frontend proxy fix (`79 passed, 2 skipped` backend; `6 passed` frontend; `0` prod npm vulnerabilities).
  - Dockerization & EC2 (`backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`, `docker-compose.yml`, `docs/DEPLOYMENT_AWS_EC2.md`): `docker compose config`, `frontend` image build, and `nginx -t` verified.
  - Final Validation & Handoff (`README.md`, `docs/milestones/14-final-validation.md`): portfolio README, `81 passed, 0 skipped` live-API regression, `1,464 ms` live E2E voice turn, user-verified browser mic-to-speaker calls, clean secret scan.
  - OTP Authentication Foundation (`backend/app/services/otp/`, `customers.is_phone_verified`, `RedisSessionStore` locks/rate-limits, OTP log redaction): `8/8` M15 tests + `81/81` existing tests passing (`89 passed, 0 skipped`).
  - Backend Typed-Only OTP Flow & Security Enforcement (`auth_agent.py`, `nodes.py`, `graph.py`, `api/routes/auth.py`, `api/routes/dev_otp.py`, `order_agent.py`/`complaint_agent.py`/`refund_agent.py`, `test_otp_security.py`): `11/11` security tests + `89/89` existing tests passing (`100 passed, 0 skipped`).
  - React 6-Digit OTP Keypad UI & Full E2E Verification (`OtpVerificationCard.jsx`, `otpHelpers.js`, `voiceApi.js`, `App.jsx`, `App.css`, `sessionContext.js`): `14/14` Vitest tests, clean Vite prod build (dev badge tree-shaken), `0` prod npm vulns, `100/100` backend pytest, 5 live voice + typed-OTP E2E scenarios, and desktop/mobile browser check passed.
- **Remaining in Current Milestone:** None.
- **Immediate Next Action:** Project complete; optionally run `docker compose up -d --build` when deploying to AWS EC2 per [DEPLOYMENT_AWS_EC2.md](DEPLOYMENT_AWS_EC2.md).

---

## E. Completed Milestones Summary

- **Milestone 01 — Project Analysis ([01-project-analysis.md](milestones/01-project-analysis.md)):** Verified local dev toolchain, initialized Git repository on `main`, created `.gitignore`, archived the supplied system design, and completed the 12-section Phase 1 technical analysis.
- **Milestone 02 — Architecture Validation & Roadmap ([02-architecture-validation.md](milestones/02-architecture-validation.md)):** Resolved Gaps 1–9, finalized DB schema, contracts, LangGraph topology, and 14-milestone roadmap; obtained user approval on Groq Whisper STT, read-only `order.track` auth policy, and `VoiceTurnResponse` envelope; configured GitHub `origin` remote.
- **Milestone 03 — Project Scaffolding & Infrastructure ([03-project-scaffolding.md](milestones/03-project-scaffolding.md)):** Scaffolded FastAPI backend on Python 3.12, implemented config/JSON logging/contracts, PostgreSQL 4-table schema + idempotent seed (`3` customers, `6` orders, `1` complaint, `2` refunds), Redis client, Docker Compose dev stack, `/health` endpoint, and verified `7/7` pytest tests.
- **Milestone 04 — Input Audio Pipeline (Whisper STT) ([04-input-audio-pipeline.md](milestones/04-input-audio-pipeline.md)):** Implemented `AudioValidator`, swappable `STTService` ABC, `GroqWhisperSTTService` (`whisper-large-v3-turbo`), post-STT silence/confidence/hallucination filtering, and `10/10` unit tests (`17 passed, 1 skipped` total).
- **Milestone 05 — LangGraph Orchestrator, Redis Session & Routing ([05-orchestrator-and-routing.md](milestones/05-orchestrator-and-routing.md)):** Implemented `RedisSessionStore` (1800s sliding TTL), `POST/DELETE /api/v1/sessions`, pure-LLM `GroqIntentClassifier` with 1-retry JSON repair, compiled LangGraph `OrchestratorGraph` with auth gate & post-auth resume, and `11/11` new tests (`28 passed, 1 skipped` total).
- **Milestone 06 — Order Agent (Vertical Slice Core) ([06-order-agent.md](milestones/06-order-agent.md)):** Implemented transactional `OrderRepository` and stateless `OrderAgent` (`track`, `list`, `cancel`, `return`) wired into `OrchestratorGraph`, verified atomic cancel+refund, return-window rules, and multi-turn `"Cancel it"` (`38 passed, 1 skipped` total).
- **Milestone 07 — Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint ([07-output-tts-pipeline.md](milestones/07-output-tts-pipeline.md)):** Implemented `ElevenLabsTTSService` (`eleven_flash_v2_5`) with graceful text fallback, `VoiceTurnResponse`, and `POST /api/v1/sessions/{id}/voice` completing the backend vertical slice (`47 passed, 2 skipped` total).
- **Milestone 08 — React Frontend & Vertical Slice Verification ([08-frontend-vertical-slice.md](milestones/08-frontend-vertical-slice.md)):** Built Vite + React 18 mic-button UI and redesigned it into a Light Minimal SaaS `VoiceCare` interface with a multi-layer state-driven animated AI orb, `SupportContextStrip`, and `ConversationTranscript` (`9/9` vitest tests, clean Vite build, desktop/mobile browser verified, `81/81` backend tests, all 5 live voice scenarios passed).
- **Milestone 09 — Authentication Agent ([09-authentication-agent.md](milestones/09-authentication-agent.md)):** Implemented `CustomerRepository` and stateless `AuthAgent` with mobile normalization, log masking, 3-attempt lockout, and post-auth `pending_intent` resume (`56 passed, 2 skipped` total).
- **Milestone 10 — Complaint Agent ([10-complaint-agent.md](milestones/10-complaint-agent.md)):** Implemented `ComplaintRepository` (`complaint_ticket_seq` `CMP-XXXX`, duplicate-open prevention) and stateless `ComplaintAgent` wired into `OrchestratorGraph` (`64 passed, 2 skipped` total).
- **Milestone 11 — Refund Agent ([11-refund-agent.md](milestones/11-refund-agent.md)):** Implemented `RefundRepository` (SLA-gated escalation) and stateless `RefundAgent` completing all 4 sub-agents (`70 passed, 2 skipped` total).
- **Milestone 12 — End-to-End Testing & Hardening ([12-end-to-end-testing.md](milestones/12-end-to-end-testing.md)):** Hardened orchestrator defaults/exception recovery and frontend same-origin URL handling; added 9-scenario E2E suite, `API_REFERENCE.md`, and `DATABASE_SCHEMA.md` (`79 passed, 2 skipped` backend; `6 passed` frontend; `0` prod npm vulnerabilities).
- **Milestone 13 — Dockerization & AWS EC2 Deployment ([13-docker-and-deployment.md](milestones/13-docker-and-deployment.md)):** Added production `Dockerfile`s, `nginx.conf`, `docker-compose.yml`, and `DEPLOYMENT_AWS_EC2.md`; verified `docker compose config`, `frontend` image build, and `nginx -t`.
- **Milestone 14 — Final Validation & Portfolio Handoff ([14-final-validation.md](milestones/14-final-validation.md)):** Authored portfolio `README.md`, resolved live ElevenLabs free-tier voice (`9736581`) and Groq active LLM `qwen/qwen3.8-27b` (`95d8198`), verified `81 passed, 0 skipped` backend tests + `1,464 ms` live E2E voice turn + user-verified browser calls, completed secret audit, and finalized project status (`100.00%`).
- **Milestone 15 — OTP Authentication Backend Foundation ([15-otp-auth-foundation.md](milestones/15-otp-auth-foundation.md)):** Implemented `customers.is_phone_verified`, CSPRNG + HMAC-SHA256 OTP crypto, swappable `Mock`/`Twilio` delivery service with fail-fast production guard, OTP log redaction, plaintext-free Redis `SessionAuthState`, per-session Redis mutex, and cross-session HMAC rate-limit counters (`89 passed, 0 skipped`).
- **Milestone 16 — Backend OTP Auth Flow, Endpoints & Authorization Enforcement ([16-otp-backend-flow.md](milestones/16-otp-backend-flow.md)):** Implemented stateless 2-step OTP `AuthAgent`, `otp_pending_guard` blocking spoken OTPs & LLM bypass attempts, `POST /auth/otp/verify` & `/resend`, dev-only `GET /dev/otp/{session_id}`, strict anti-enumeration decoy challenges, backend `order.track` redaction of `tracking_number`/`payment_status` until OTP-verified, and 11 security tests (`100 passed, 0 skipped`).
- **Milestone 17 — React 6-Digit OTP Keypad UI & Full E2E Verification ([17-otp-frontend-and-e2e.md](milestones/17-otp-frontend-and-e2e.md)):** Built `OtpVerificationCard.jsx` (6-box typed OTP keypad with auto-advance, paste preserving leading zeros, resend cooldown, and `import.meta.env.DEV`-only mock badge tree-shaken out of production), wired `App.jsx` keeping voice calls active, hardened spoken-OTP carry-over & `3-3-4` phone masking, and verified `14/14` Vitest, clean Vite build, `0` prod npm vulns, `100/100` backend pytest, 5 live voice+OTP E2E scenarios, and desktop/mobile browser views.

---

## F. Pending Work and Blockers

| Item | Type | Impact | Action Needed |
|---|---|---|---|
| Local `backend` Docker image build & 4-container `up` smoke test | Deferred Optional Verification | Local Docker Desktop throttled `files.pythonhosted.org` (~21 kB/s) | Run `docker compose up -d --build` on AWS EC2 or unthrottled Docker network |

---

## G. Known Issues and Limitations

| Item | Severity | Affected Component | Current Status | Planned Action |
|---|---|---|---|---|
| Mobile-number-only auth (no OTP) | Resolved | Auth Agent, Orchestrator & React UI | Replaced end-to-end by backend-enforced typed-only 6-digit OTP across M15–M17 | None |
| Sequential REST audio latency (~2.2s–4.5s) | Low (Design Constraint) | End-to-End Pipeline | Documented in Gap 7 | Use Groq Turbo/Flash & ElevenLabs Flash v2.5; instrument per-stage `latency_ms` |
| Local dev Postgres mapped to host port `5433` | Low | Local Dev Docker Compose | Resolved | Mapped `voicecare-postgres-dev` to `5433:5432` to avoid colliding with another running container on `5432` |
| Default `python3` is 3.14.7 locally | Low | Backend Environment | Resolved by pinning 3.12 | Use `/opt/homebrew/bin/python3.12` (3.12.14) locally and `python:3.12-slim` in Docker |

---

## H. Architecture and Decision References

- [00-original-system-design.md](00-original-system-design.md) — Verbatim baseline system design
- [01-project-analysis.md](01-project-analysis.md) — Phase 1 complete system analysis
- [02-architecture-finalization.md](02-architecture-finalization.md) — Phase 2 gap resolutions, DB schema, contracts, and LangGraph topology
- [03-implementation-roadmap.md](03-implementation-roadmap.md) — Phase 3 14-milestone roadmap
- [API_REFERENCE.md](API_REFERENCE.md) — Complete REST endpoint and `VoiceTurnResponse` reference
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) — PostgreSQL ER diagram, constraints, business rules, and seeded mock dataset
- [DEPLOYMENT_AWS_EC2.md](DEPLOYMENT_AWS_EC2.md) — Production AWS EC2 Docker Compose deployment runbook
- [README.md](../README.md) — Portfolio project overview, quickstart, and architecture summary

---

## I. How to Run the Current Project

- **1. Start local PostgreSQL (`5433`) & Redis (`6379`):**
  ```bash
  docker compose -f docker-compose.dev.yml up -d
  ```
- **2. Seed PostgreSQL (idempotent):**
  ```bash
  cd backend && PYTHONPATH=. .venv/bin/python -m app.db.seed
  ```
- **3. Run FastAPI server:**
  ```bash
  cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
  ```
- **4. Run test suites:** backend `100 passed, 0 skipped` (with `.env` API keys); frontend `14 passed`:
  ```bash
  cd backend && .venv/bin/pytest -v
  cd frontend && npm install && npm test
  ```
- **4b. Run the frontend (needs backend on :8000):**
  ```bash
  cd frontend && npm run dev   # http://127.0.0.1:5173
  ```
- **5. Verify health endpoint:**
  ```bash
  curl http://127.0.0.1:8000/health
  # Expected: {"status":"ok","postgres":"ok","redis":"ok"}
  ```

- **6. Full-stack production Docker Compose (on AWS EC2 or unthrottled Docker host):**
  ```bash
  cp .env.example .env   # add real GROQ_API_KEY, ELEVENLABS_API_KEY, and DB password
  docker compose up -d --build
  ```

---

## J. Next Steps

1. All 17 milestones are complete (`100.00%`). Follow [DEPLOYMENT_AWS_EC2.md](DEPLOYMENT_AWS_EC2.md) when deploying to AWS EC2.
