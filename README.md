# Voice E-commerce Customer Care Agent

A voice-first customer support system in the style of Amazon or Flipkart care, with **no IVR menu and no hold queue**. The customer speaks into a browser microphone. The audio is transcribed, a LangGraph orchestrator classifies the intent with an LLM and sends the request to a stateless domain agent backed by PostgreSQL, and the reply is spoken back.

```text
Mic -> React -> FastAPI -> Groq Whisper STT -> LangGraph + Groq LLM -> {Auth | Order | Complaint | Refund} agent -> PostgreSQL
                                                   ^            |
                                                   +-- Redis ---+   (orchestrator is the only Redis writer)
                                                                -> ElevenLabs TTS -> JSON (audio_base64) -> browser speaker
```

---

## What it can do

| Customer says | What happens |
|---|---|
| "Where is my order ORD-1002?" | Read-only tracking without login: shipping status only, no personal data |
| "Cancel my order ORD-1001" | Asks for the registered mobile number, verifies it, then resumes the cancel in the same turn. A prepaid order gets a pending refund (`REF-XXXX`) created in the same database transaction |
| "Cancel it" | Uses `last_order_id` from the Redis session to resolve what "it" means |
| "My shoes arrived damaged" | Raises a `CMP-XXXX` ticket (from a Postgres sequence) and reads it out as "C M P, 1 0 0 2". A second open complaint for the same issue is blocked |
| "Escalate my refund" | Escalates only when the refund is past its expected date, has failed, or has been pending for 3+ days. Completed or already-escalated refunds are rejected |
| "I need help" (twice) | Asks a clarifying question, then lists the available services and offers a human agent |
| Silence or background noise | Filtered before the LLM runs, with a spoken retry prompt. Session history is left untouched |

---

## Architecture decisions

- **One writer to Redis.** Only the LangGraph orchestrator reads and writes `SessionState`. Sub-agents receive an immutable `AgentInput` and return an `AgentOutput` containing `context_updates`. A test parses each agent's imports to confirm no agent imports Redis.
- **Routing is done purely by the LLM.** There are no keyword rules. The classifier retries once to repair malformed JSON, then falls back to a clarifying question. Anything below 0.70 confidence goes to the fallback path.
- **Business rules live in the backend.** Cancel, return, complaint and escalation rules are enforced in repositories using `SELECT ... FOR UPDATE` row locks, not in prompts.
- **One call is one session.** Sessions have a sliding 30-minute TTL and are deleted on goodbye or end-call.
- **REST, not streaming.** Each turn uploads one audio clip and gets back one JSON envelope (`VoiceTurnResponse`): `audio_base64`, `transcript`, `response_text`, `intent`, `agent`, `status`, `tts_fallback` and per-stage `latency_ms`.
- **Each external service has a fallback.** STT failures return a retry prompt. TTS failures return HTTP 200 with `tts_fallback: true` so the UI shows text. Unexpected agent exceptions return a spoken apology instead of an HTTP 500.

> [!WARNING]
> **Authentication is weak on purpose.** Callers are verified only by their spoken registered mobile number, with no OTP. The safeguards are number normalisation, a lockout after 3 failed attempts per session, masked logs (`******3210`), and customer-ownership checks on every change. The production upgrade path would be SMS OTP plus signed session tokens plus rate limiting.

---

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | React 18 + Vite, `MediaRecorder` |
| API | FastAPI (Python 3.12), Pydantic v2 |
| Speech-to-text | Groq Whisper API `whisper-large-v3-turbo`, behind a swappable `STTService` |
| Orchestration | LangGraph `StateGraph` + Groq `llama-3.3-70b-versatile` |
| Text-to-speech | ElevenLabs `eleven_flash_v2_5`, behind a swappable `TTSService` |
| Data | PostgreSQL 16 (SQLAlchemy 2.0 async + asyncpg), Redis 7 |
| Deployment | Docker Compose (4 services), Nginx reverse proxy, AWS EC2 |

---

## Run locally

**Prerequisites:** Python 3.12, Node 20+, Docker.

```bash
# 1. Postgres (host port 5433) and Redis (6379)
docker compose -f docker-compose.dev.yml up -d

# 2. Backend
cp .env.example .env                       # add GROQ_API_KEY and ELEVENLABS_API_KEY for live voice
cd backend
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
PYTHONPATH=. .venv/bin/python -m app.db.seed
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# 3. Frontend (new terminal)
cd frontend && npm install && npm run dev  # http://127.0.0.1:5173
```

Demo accounts and test scenarios come from the seed data. See [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md#4-seeded-mock-dataset-python--m-appdbseed). Example: say *"Cancel ORD-1001"*, then give *9876543210* when asked.

### Full stack in Docker

```bash
cp .env.example .env && chmod 600 .env     # set real keys and a strong POSTGRES_PASSWORD
docker compose up -d --build               # http://localhost
```

For a cloud deployment, see [docs/DEPLOYMENT_AWS_EC2.md](docs/DEPLOYMENT_AWS_EC2.md). Browsers only allow microphone access over HTTPS or on localhost.

---

## Tests

```bash
cd backend && .venv/bin/pytest -v   # needs the dev Postgres + Redis running
cd frontend && npm test
```

- **Backend:** 79 passed, 2 skipped. The two skipped tests are live Groq and ElevenLabs smoke tests, which run automatically once API keys are in `.env`. The suite includes unit tests, integration tests against real Postgres and Redis, and 9 end-to-end REST scenarios covering all four agents.
- **Frontend:** 6 passed. `npm audit --omit=dev` reports 0 vulnerabilities.

---

## Project layout

```text
backend/app/
  api/routes/       health, sessions, voice
  orchestrator/     intent_classifier (Groq), nodes (auth gate, fallback, persist), graph (LangGraph)
  agents/           auth_agent, order_agent, complaint_agent, refund_agent   (stateless)
  repositories/     customer, order, complaint, refund                        (PostgreSQL + business rules)
  services/         stt/ (Groq Whisper), tts/ (ElevenLabs), session_store (Redis), redis_client
  contracts/        AgentInput/AgentOutput, SessionState, STT and voice envelopes
  db/               init.sql, models.py, seed.py
frontend/src/       App.jsx, hooks/useVoiceRecorder.js, api/voiceApi.js
docs/               architecture, roadmap, API reference, DB schema, EC2 runbook, per-milestone records
```

## Documentation

- [Project status and milestone tracker](docs/PROJECT_STATUS.md)
- [Architecture decisions (gaps 1–9)](docs/02-architecture-finalization.md)
- [REST API reference](docs/API_REFERENCE.md)
- [Database schema and business rules](docs/DATABASE_SCHEMA.md)
- [AWS EC2 deployment](docs/DEPLOYMENT_AWS_EC2.md)

## Known limitations

- Authentication uses the mobile number only, with no OTP (see the warning above).
- Each turn runs STT, LLM and TTS in sequence over REST, with no streaming. The target is about 2.2 s at p50 and under 5 s at p95. Actual latency has not been measured because no live API keys were used during development.
- All order, complaint and refund data is seeded mock data. There is no real payment or logistics integration.
- The stack runs on a single host with Docker Compose. There is no high-availability setup.
