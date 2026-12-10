# VoiceCare — Voice E-commerce Customer Care Agent

A voice-first customer support system in the style of Amazon or Flipkart care, with **no IVR menu trees and no hold queue**. The customer speaks into a browser microphone, Groq Whisper transcribes the clip, a LangGraph + Groq LLM orchestrator routes the request to a stateless domain sub-agent backed by PostgreSQL, sensitive actions are protected by **backend-enforced typed 6-digit OTP verification**, and ElevenLabs speaks the response back while driving a state-reactive Light Minimal SaaS AI voice orb.

## Why VoiceCare? (Problem & Solution)

- **The Problem:** Traditional phone support traps customers in rigid IVR menus (*"Press 1 for orders, press 2 for refunds..."*), while naive LLM chatbots cannot safely execute real account mutations—they hallucinate data, fail under concurrent writes, or expose credentials if users are asked to speak OTP codes aloud.
- **The Solution:** VoiceCare combines natural spoken interaction with **deterministic backend enforcement**. Groq LLM handles intent classification and pronoun resolution (*"Cancel it"*, *"Escalate it"*), while FastAPI, LangGraph, Redis, and PostgreSQL enforce typed 6-digit HMAC OTP verification, anti-enumeration decoys, IDOR ownership checks, and row-locked transactions.

```mermaid
flowchart LR
    User["Customer Mic & Speaker"] <--> React["React 18 UI (VoiceOrb + 6-Digit OTP Keypad)"]
    React <--> API["FastAPI REST API (/voice, /auth/otp/verify, /resend)"]
    API --> STT["Groq Whisper STT (whisper-large-v3-turbo)"]
    STT --> Orch["LangGraph + Groq LLM (qwen/qwen3.8-27b - Single Redis Writer)"]
    API -.->|"Typed 6-Digit OTP"| Orch
    Orch <--> Redis[("Redis 7 (Sessions, Mutex, Rate Limits)")]
    Orch --> Agents["Stateless Sub-Agents (Auth, Order, Complaint, Refund)"]
    Agents <--> PG[("PostgreSQL 16 (Row-Locked Transactions)")]
    Orch --> TTS["ElevenLabs TTS (eleven_flash_v2_5 + Fallback)"]
    TTS --> React
```

> [!NOTE]
> **Project Status:** All **17 / 17** engineering milestones and the **5-Phase Comprehensive QA Audit** (`167/171` passed, `0` failed, `4` honestly blocked) are implemented and locally verified (`111/111` backend tests, `24/24` frontend tests, live Groq/ElevenLabs voice+OTP E2E, controlled local `20`-user concurrency benchmark with mocked external APIs, and local 4-container Docker Compose verification). **Cloud deployment on AWS EC2, public HTTPS/TLS, and live Twilio SMS delivery have not been executed yet.**

---

## What It Can Do

| Customer Interaction | System Behavior |
|---|---|
| *"Where is my order ORD-1002?"* | Read-only tracking without login: returns item and shipping status only; backend strips `tracking_number` and `payment_status` until OTP-verified |
| *"Cancel my order ORD-1001"* | Gates behind authentication (`requires_auth`) -> customer speaks registered mobile -> uniform anti-enumeration prompt (`otp_required`) -> customer enters 6-digit OTP in the React keypad -> backend verifies HMAC OTP and **auto-resumes** cancellation (creating a pending `REF-XXXX` refund atomically for prepaid orders) |
| Speaking an OTP code while verification is pending | Deterministically blocked by `otp_pending_guard` (`spoken_otp_not_allowed`); spoken OTPs and LLM prompt-injection bypasses are never accepted |
| *"Cancel it"* | Resolves `last_order_id` from Redis session state across multi-turn dialogue |
| *"My shoes arrived damaged"* | Raises a PostgreSQL sequence-backed `CMP-XXXX` ticket and reads it out voice-friendly (*"C M P, 1 0 0 2"*); duplicate open tickets for the same `(order_id, issue_type)` are blocked |
| *"Escalate my refund"* | Escalates only when past expected date, failed, or pending >= 3 days; completed or already-escalated refunds are rejected |
| *"I need help"* (twice) | Asks a targeted clarifying question, then lists supported services and offers a human agent |
| Silence, noise, or TTS outage | Silence/hallucinations filtered before the LLM runs (leaving history untouched); TTS outages return HTTP 200 with `tts_fallback: true` so the transcript renders cleanly |

---

## Architecture & Security Decisions

- **Single writer to Redis:** Only the LangGraph orchestrator reads and writes `SessionState` (`session:{id}` with 30-minute sliding TTL, serialized via a per-session Redis mutex `lock:session:{id}`). Sub-agents receive immutable `AgentInput` and return `AgentOutput` with `context_updates`. AST tests enforce zero Redis imports in `agents/` and `repositories/`.
- **Pure-LLM intent routing (advisory only):** Groq `qwen/qwen3.8-27b` classifies intent and extracts entities with one JSON-repair retry and a `0.70` confidence threshold. All authorization and business rules are enforced deterministically by backend Python code and PostgreSQL — never trusted to LLM prompts.
- **Typed-only 6-digit OTP authentication:**
  - Cryptographically secure 6-digit codes (`secrets.randbelow`, string-preserved leading zeros) hashed with a per-challenge 128-bit salt and keyed HMAC-SHA256 (`hmac.compare_digest`), bound to `(session_id, customer_id, salt)`. No plaintext OTP or raw 10-digit phone number is stored in Redis or logs.
  - **Strict anti-enumeration:** Unregistered and unverified (`is_phone_verified = FALSE`) numbers receive the exact same `otp_required` prompt and an unmatchable decoy challenge (`is_decoy=True`, no SMS sent, no dev OTP exposed).
  - **Brute-force & replay defense:** 180s OTP expiry, single-use consumption, 3 verification attempts per challenge, 30s resend cooldown, max 2 resends per call (rotating salt/hash), and cross-session HMAC-keyed send/failure rate limiting in Redis.
  - **Production fail-fast guards:** When `APP_ENV=production`, startup raises `RuntimeError` if `OTP_DELIVERY_PROVIDER=mock`, if `OTP_SECRET_KEY` is missing/placeholder/`<32` characters, or if `TWILIO_ACCOUNT_SID`/`TWILIO_AUTH_TOKEN`/`TWILIO_FROM_NUMBER` are empty. `GET /api/v1/dev/otp/{session_id}` is unmounted in production, and the `"Dev Mode Mock OTP"` badge is tree-shaken out of production Vite builds.
- **Transactional backend business rules:** Order cancellation (with atomic refund creation), returns (7-day delivered window), duplicate complaint prevention, and refund SLA escalation run in PostgreSQL repositories using `SELECT ... FOR UPDATE` row locks and strict `customer_id` ownership scoping.
- **REST request-response audio:** One audio clip per turn returning a structured `VoiceTurnResponse` envelope (`audio_base64`, `transcript`, `response_text`, `intent`, `agent`, `status`, `structured_data`, `tts_fallback`, and per-stage `latency_ms`).

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | React 18 + Vite, `MediaRecorder`, Web Audio API orb reactivity, Light Minimal SaaS CSS |
| Backend API | Python 3.12 + FastAPI, Pydantic v2, structured JSON logging with PII/OTP redaction |
| Speech-to-Text | Groq Whisper API (`whisper-large-v3-turbo`) behind swappable `STTService` |
| AI Orchestration | LangGraph `StateGraph` + Groq (`qwen/qwen3.8-27b`) |
| Text-to-Speech | ElevenLabs (`eleven_flash_v2_5`, voice Sarah `EXAVITQu4vr4xnSDxMaL`) behind `TTSService` |
| OTP Delivery | Swappable `OTPDeliveryService`: `MockOTPDeliveryService` (dev/test only) & `TwilioSMSOTPDeliveryService` (prod) |
| Data & Sessions | PostgreSQL 16 (SQLAlchemy 2.0 async + `asyncpg`), Redis 7 |
| Containerization | Docker + Docker Compose (4 services), Nginx reverse proxy, AWS EC2 runbook |

---

## REST API Overview

Full request/response schemas and error codes are documented in [docs/API_REFERENCE.md](docs/API_REFERENCE.md).

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Live PostgreSQL (`SELECT 1`) and Redis (`PING`) health check |
| `POST` | `/api/v1/sessions` | Start a new call session in Redis (`201 Created`, 1800s sliding TTL) |
| `DELETE` | `/api/v1/sessions/{session_id}` | End call, delete Redis session, and clear any local dev mock OTP |
| `POST` | `/api/v1/sessions/{session_id}/voice` | Upload full audio clip (`multipart/form-data`, `audio`) -> returns `VoiceTurnResponse` |
| `POST` | `/api/v1/sessions/{session_id}/auth/otp/verify` | Submit typed 6-digit OTP JSON `{"otp": "004912"}` -> verifies & auto-resumes pending intent |
| `POST` | `/api/v1/sessions/{session_id}/auth/otp/resend` | Rotate and resend OTP subject to 30s cooldown, max 2 resends, and cross-session limits |
| `GET` | `/api/v1/dev/otp/{session_id}` | **Dev/test + mock provider only** (unmounted in production): returns active mock OTP |

---

## Environment Variables

Copy [.env.example](.env.example) to `.env`. Never commit `.env`.

### Required for Live Voice & Production

| Variable | Local Dev Default | Production Requirement | Description |
|---|---|---|---|
| `APP_ENV` | `development` | `production` | Controls fail-fast security guards and dev endpoint mounting |
| `GROQ_API_KEY` | *(required for live STT/LLM)* | Required | Groq API key for Whisper STT and `qwen/qwen3.8-27b` intent routing |
| `ELEVENLABS_API_KEY` | *(optional; falls back to text)* | Required for audio | ElevenLabs API key for `eleven_flash_v2_5` TTS |
| `POSTGRES_PASSWORD` | `voicecare_dev_password` | Strong random secret | PostgreSQL password (also embedded in `DATABASE_URL`) |
| `OTP_DELIVERY_PROVIDER` | `mock` | `twilio` *(mock forbidden)* | OTP provider (`mock` allowed only in `development`/`test`) |
| `OTP_SECRET_KEY` | placeholder *(ephemeral dev key)* | `>= 32` random chars | HMAC-SHA256 key for OTP & rate-limit hashing (`openssl rand -hex 32`) |
| `TWILIO_ACCOUNT_SID` | *(empty)* | Required (`twilio`) | Twilio Account SID for SMS OTP delivery |
| `TWILIO_AUTH_TOKEN` | *(empty)* | Required (`twilio`) | Twilio Auth Token (redacted from logs) |
| `TWILIO_FROM_NUMBER` | *(empty)* | Required (`twilio`) | Twilio sender phone number (E.164, e.g. `+15005550006`) |

### Optional Tuning & Infrastructure Variables

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://voicecare:...@localhost:5433/voicecare_db` | Async SQLAlchemy connection string (auto-overridden inside `docker-compose.yml`) |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection string (auto-overridden inside `docker-compose.yml`) |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173,http://localhost,http://127.0.0.1` | Comma-separated allowed browser origins |
| `FRONTEND_PORT` | `80` | Host port exposed by Nginx in `docker-compose.yml` |
| `REQUIRE_AUTH_FOR_ORDER_TRACK_BY_ID` | `false` | Set `true` to require OTP even for explicit `order_id` tracking |
| `OTP_LENGTH` / `OTP_TTL_SECONDS` | `6` / `180` | Digit length and expiry window (seconds) |
| `OTP_MAX_VERIFY_ATTEMPTS` | `3` | Max wrong OTP entries before session lockout |
| `OTP_RESEND_COOLDOWN_SECONDS` / `OTP_MAX_RESENDS` | `30` / `2` | Minimum resend interval and per-call resend cap |
| `OTP_RATE_LIMIT_WINDOW_SECONDS` / `OTP_MAX_SENDS_PER_WINDOW` / `OTP_MAX_FAILURES_PER_WINDOW` | `900` / `5` / `5` | Cross-session sliding window rate limits per hashed mobile number |
| `SESSION_TTL_SECONDS` / `SESSION_AUTH_TTL_SECONDS` / `MAX_HISTORY_MESSAGES` | `1800` / `900` / `10` | Session TTL, OTP-verified auth window, and rolling history cap |
| `GROQ_WHISPER_MODEL` / `GROQ_LLM_MODEL` | `whisper-large-v3-turbo` / `qwen/qwen3.8-27b` | Groq STT and routing LLM models |
| `ELEVENLABS_VOICE_ID` / `ELEVENLABS_MODEL_ID` | `EXAVITQu4vr4xnSDxMaL` / `eleven_flash_v2_5` | ElevenLabs voice (Sarah) and low-latency TTS model |

---

## Run Locally

**Prerequisites:** Python 3.12, Node 20+, Docker Desktop / Docker Engine.

### Option A — Native Dev Servers (Recommended for Local Demo with Visual Mock OTP Badge)

```bash
# 1. Start PostgreSQL (host port 5433) and Redis (6379)
docker compose -f docker-compose.dev.yml up -d --wait

# 2. Configure environment and start FastAPI backend
cp .env.example .env                       # add GROQ_API_KEY and ELEVENLABS_API_KEY for live voice
cd backend
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
PYTHONPATH=. .venv/bin/python -m app.db.seed
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# 3. Start React Vite dev server (new terminal)
cd frontend && npm install && npm run dev  # http://127.0.0.1:5173
```

Because Vite runs with `import.meta.env.DEV === true` and `.env.example` uses `APP_ENV=development` + `OTP_DELIVERY_PROVIDER=mock`, the **Dev Mode Mock OTP** badge with one-click `Fill` appears automatically inside the 6-digit keypad.

### Option B — Full 4-Container Local Docker Compose

```bash
cp .env.example .env                       # keeps APP_ENV=development & OTP_DELIVERY_PROVIDER=mock for local use
docker compose up -d --build               # serves app at http://localhost (override port with FRONTEND_PORT=8080)
```

> [!NOTE]
> The `frontend` container serves a **production** Vite bundle via Nginx, so the `"Dev Mode Mock OTP"` UI badge is intentionally stripped at build time. When running local Docker with `APP_ENV=development`, you can still retrieve active mock codes via `curl http://localhost/api/v1/dev/otp/<session_id>`. For production (`APP_ENV=production`), follow [docs/DEPLOYMENT_AWS_EC2.md](docs/DEPLOYMENT_AWS_EC2.md) and configure Twilio + a strong `OTP_SECRET_KEY`.

---

## Interactive Demo Walkthrough

Seeded demo customers (all `is_phone_verified = TRUE`; see [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md#4-seeded-mock-dataset-python--m-appdbseed)):
- **Aarav Sharma (`9876543210`):** `ORD-1001` (confirmed, paid), `ORD-1002` (shipped, paid), `ORD-1003` (delivered 2d ago, paid)
- **Priya Nair (`9123456789`):** `ORD-1004` (delivered 15d ago), `ORD-1005` (cancelled), `REF-5001` (pending, past SLA — escalation-eligible)
- **Rohan Verma (`9988776655`):** `ORD-1006` (packed, COD — tests cross-customer IDOR protection)

Suggested 5-scenario live demo at `http://127.0.0.1:5173`:
1. **Unauthenticated order track:** Click **Start Call**, tap the mic, and say *"Where is my order ORD-1002?"* -> returns status without login (and without exposing `tracking_number` or `payment_status`).
2. **Typed-OTP order cancellation + auto-resume:** Say *"Cancel my order ORD-1001"* -> assistant asks for mobile -> say *"9876543210"* -> the 6-digit OTP keypad opens with the localhost **Dev Mode Mock OTP** badge -> type/paste/fill the 6-digit code and click **Verify Code** -> backend verifies OTP, cancels `ORD-1001`, and creates a pending `REF-XXXX` refund in one resumed turn.
3. **Damaged-item complaint:** In the same verified call, say *"My order ORD-1003 arrived damaged"* -> creates a `CMP-XXXX` ticket and reads it digit by digit.
4. **End call:** Click **End Call** -> deletes Redis session and clears any mock OTP.
5. **Spoken-OTP defense & refund escalation:** Click **Start New Call**, say *"Check refund REF-5001"*, say *"9123456789"*, optionally try speaking *"1 2 3 4 5 6"* to see the spoken-OTP block in action, then enter the 6-digit code in the keypad and say *"Escalate it"*.

---

## Tests & Verification

```bash
# Backend unit, integration, security, and E2E suite (requires dev Postgres + Redis)
cd backend && .venv/bin/pytest -v

# Frontend unit tests, production build, and dependency audit
cd frontend && npm test && npm run build && npm audit --omit=dev
```

- **Backend:** **`111 passed, 0 skipped`** (includes unit tests, PostgreSQL/Redis integration tests, 9 full REST E2E scenarios, 11 dedicated OTP security & threat tests in `tests/test_otp_security.py`, 11 comprehensive QA concurrency/resilience/security regression tests in `tests/test_qa_audit.py`, and live Groq Whisper + ElevenLabs TTS smoke tests when keys are present in `.env`).
- **Frontend:** **`24 passed`** (`voiceApi`, `checkHealth`, `pickSupportedMimeType`, `sessionContext`, `otpHelpers`, and 10 QA regression tests in `src/api/qaAudit.test.js`), clean production Vite bundle (`Dev Mode Mock OTP` verified dead-code eliminated), and **`0` production npm vulnerabilities**.
- **Local Docker Verification:** `docker compose --env-file .env.example up -d --build --wait` verified all 4 containers healthy with `/health` (`200`) and `POST /api/v1/sessions` (`201`) through Nginx; production fail-fast guards verified directly inside the built backend image (`mock`, placeholder secret, and missing Twilio credentials all rejected at startup; `/api/v1/dev/otp/{session_id}` unmounted).

---

## Project Layout

```text
backend/app/
  api/routes/       health.py, sessions.py, voice.py, auth.py, dev_otp.py (dev/test only)
  orchestrator/     intent_classifier.py (Groq), nodes.py (otp_pending_guard, auth gate, fallback, persist), graph.py (LangGraph)
  agents/           auth_agent.py, order_agent.py, complaint_agent.py, refund_agent.py  (stateless)
  repositories/     customer, order, complaint, refund                                  (PostgreSQL + row-locked rules)
  services/
    otp/            crypto.py (CSPRNG + HMAC), base.py, mock_delivery.py, twilio_delivery.py, factory.py
    stt/            audio_validator.py, groq_whisper.py
    tts/            elevenlabs_tts.py
    session_store.py (Redis single-writer, session lock, HMAC rate limits), redis_client.py
  contracts/        agent_contracts.py, session_contracts.py, stt_contracts.py, voice_contracts.py
  core/             config.py (startup security guards), logging.py (JSON + PII/OTP redaction)
  db/               init.sql, models.py, seed.py
frontend/src/
  App.jsx, App.css, styles/tokens.css
  api/              voiceApi.js, voiceApi.test.js, qaAudit.test.js
  hooks/            useVoiceRecorder.js
  utils/            otpHelpers.js, sessionContext.js
  components/       Header.jsx, VoiceOrb.jsx, CallControls.jsx, OtpVerificationCard.jsx,
                    SupportContextStrip.jsx, ConversationTranscript.jsx
docs/               architecture analysis & finalization, ARCHITECTURE_EXPLAINED.md,
                    PORTFOLIO_DEMO_GUIDE.md, INTERVIEW_PREPARATION.md, PORTFOLIO_READINESS_REPORT.md,
                    API_REFERENCE.md, DATABASE_SCHEMA.md, DEPLOYMENT_AWS_EC2.md,
                    QA_TEST_REPORT.md, PROJECT_STATUS.md, and milestones/01..17
```

---

## Documentation

- [Architecture Explained & Mermaid Diagrams](docs/ARCHITECTURE_EXPLAINED.md)
- [5–7 Minute Portfolio Demo Guide](docs/PORTFOLIO_DEMO_GUIDE.md)
- [Technical Interview Preparation Guide](docs/INTERVIEW_PREPARATION.md)
- [Portfolio Readiness Report & Resume Copy](docs/PORTFOLIO_READINESS_REPORT.md)
- [Project Status & 17-Milestone Tracker](docs/PROJECT_STATUS.md)
- [Architecture Analysis (Phase 1)](docs/01-project-analysis.md) & [Architecture Finalization (Gaps 1–9)](docs/02-architecture-finalization.md)
- [Implementation Roadmap](docs/03-implementation-roadmap.md)
- [REST API Reference](docs/API_REFERENCE.md)
- [Database Schema & Business Rules](docs/DATABASE_SCHEMA.md)
- [AWS EC2 Deployment Runbook](docs/DEPLOYMENT_AWS_EC2.md)
- [Comprehensive QA Audit Report](docs/QA_TEST_REPORT.md)

---

## Known Limitations

- **Cloud deployment not yet executed:** AWS EC2 provisioning, HTTPS/TLS termination, and live Twilio SMS delivery have not been executed or verified against a live cloud environment (Twilio is unit-tested via `httpx.MockTransport`).
- **Sequential REST voice pipeline:** Each turn runs upload -> Whisper STT -> Groq LLM -> DB -> ElevenLabs TTS sequentially without WebSocket streaming or barge-in (~1.5s–2.2s observed locally with live APIs).
- **No Alembic schema migrations yet:** Schema initializes via `init.sql` + SQLAlchemy `create_all`; existing persisted Postgres volumes created prior to Milestone 15 require adding `customers.is_phone_verified`.
- **Seeded mock commerce data & single-host Compose topology:** No live payment gateway or carrier webhook integration, and no multi-node HA failover.
- **Session bearer & local mock OTP scope:** Active call endpoints rely on UUIDv4 `session_id` bearer semantics over TLS; local `MockOTPDeliveryService` stores codes in single-process memory (strictly disabled in production).
