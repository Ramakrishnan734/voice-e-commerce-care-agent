# Milestone 03: Project Scaffolding & Infrastructure

## 1. Objective

Establish the Python 3.12 FastAPI backend skeleton, centralized Pydantic settings, structured JSON logging with PII masking, PostgreSQL 4-table schema and idempotent mock data seeder, async Redis client, Docker Compose local dev services, Pydantic v2 agent/session contracts, and the `/health` endpoint.

---

## 2. What Was Implemented

- Created `.env.example` with safe placeholder values covering FastAPI, PostgreSQL, Redis, auth policy, Groq Whisper STT, Groq LLM, and ElevenLabs TTS.
- Created `docker-compose.dev.yml` running `postgres:16-alpine` (`voicecare-postgres-dev` on host port `5433`) and `redis:7-alpine` (`voicecare-redis-dev` on host port `6379`) with healthchecks and automatic `init.sql` mounting.
- Scaffolded the Python `3.12.14` monorepo backend (`backend/pyproject.toml`, `backend/requirements.txt`, and package `__init__.py` modules).
- Implemented `Settings` and `get_settings()` in `backend/app/core/config.py`.
- Implemented structured JSON logging (`JsonFormatter`, `configure_logging()`, `mask_mobile_number()`, `sanitize_log_text()`, `sanitize_log_payload()`, and `contextvars` for `request_id`/`session_id`) in `backend/app/core/logging.py`.
- Implemented standardized Pydantic v2 sub-agent and Redis session contracts in `backend/app/contracts/agent_contracts.py` and `backend/app/contracts/session_contracts.py`.
- Implemented the 4-table PostgreSQL schema (`customers`, `orders`, `complaints`, `refunds` + `complaint_ticket_seq`) in `backend/app/db/init.sql`, SQLAlchemy 2.0 ORM models in `backend/app/db/models.py`, async session/health utilities in `backend/app/db/session.py`, and idempotent relative-date seeder in `backend/app/db/seed.py`.
- Implemented async Redis client utilities (`create_redis_client()`, `check_redis_health()`, `close_redis_client()`) in `backend/app/services/redis_client.py`.
- Implemented `GET /health` in `backend/app/api/routes/health.py` and `create_app()` with lifespan, CORS, and `X-Request-ID` middleware in `backend/app/main.py`.
- Wrote and verified 7 pytest tests in `backend/tests/test_health.py` plus a live `uvicorn` `/health` smoke test.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `.env.example` | Environment template | Documents all required env vars with safe defaults | N/A |
| `docker-compose.dev.yml` | Local dev services | Runs PostgreSQL 16 and Redis 7 with healthchecks | `postgres`, `redis` |
| `backend/pyproject.toml` | Python project config | Pins Python 3.12 and configures pytest asyncio mode | N/A |
| `backend/requirements.txt` | Backend dependencies | Pins FastAPI, Uvicorn, Pydantic v2, SQLAlchemy, asyncpg, Redis, pytest | N/A |
| `backend/app/core/config.py` | Configuration | Loads typed settings from `.env` and environment | `Settings`, `get_settings()` |
| `backend/app/core/logging.py` | Observability | Single-line JSON logging with `request_id`/`session_id` and PII masking | `JsonFormatter`, `configure_logging()`, `mask_mobile_number()`, `sanitize_log_text()`, `sanitize_log_payload()` |
| `backend/app/contracts/agent_contracts.py` | Sub-agent contract | Standardized I/O models and abstract base class for all 4 agents | `AgentInput`, `AgentOutput`, `ContextUpdates`, `AgentError`, `ExtractedEntities`, `AuthContext`, `BaseSubAgent` |
| `backend/app/contracts/session_contracts.py` | Redis session schema | Typed `SessionState` with rolling history and snapshot helpers | `SessionState`, `SessionAuthState`, `SessionContextState` |
| `backend/app/db/init.sql` | PostgreSQL DDL | Defines `complaint_ticket_seq`, 4 tables, CHECK constraints, and indexes | `customers`, `orders`, `complaints`, `refunds` |
| `backend/app/db/models.py` | ORM models | SQLAlchemy 2.0 declarative models mirroring `init.sql` | `Base`, `Customer`, `Order`, `Complaint`, `Refund`, `complaint_ticket_seq` |
| `backend/app/db/session.py` | DB session & health | Async engine/session factory and `SELECT 1` healthcheck | `create_engine_and_session_factory()`, `get_db_session()`, `check_postgres_health()` |
| `backend/app/db/seed.py` | Database seeder | Idempotently seeds 3 customers, 6 orders, 1 complaint, 2 refunds | `seed_database()` |
| `backend/app/services/redis_client.py` | Redis client | Async Redis connection factory, ping healthcheck, and cleanup | `create_redis_client()`, `check_redis_health()`, `close_redis_client()` |
| `backend/app/api/routes/health.py` | Health endpoint | Exposes `GET /health` checking PostgreSQL and Redis | `HealthResponse`, `health_check()` |
| `backend/app/main.py` | FastAPI entrypoint | App factory, lifespan DB/Redis setup, CORS, request correlation middleware | `create_app()`, `app` |
| `backend/tests/conftest.py` | Pytest fixtures | Provides `async_client` bound to app lifespan | `async_client()` |
| `backend/tests/test_health.py` | M03 test suite | Tests `/health`, degraded 503s, DB schema/seed, Redis TTL, PII masking, contracts | 7 test functions |

---

## 4. Files Modified

- `docs/PROJECT_STATUS.md` — Updated Milestone 03 status to `Completed`, progress to `21.43%` (`3/14`), and added verified local run/test commands.

---

## 5. Function-Level Documentation

- `get_settings() -> Settings`: Returns cached `Settings` instance loaded from root `.env` / `backend/.env` and environment variables.
- `configure_logging(log_level: str) -> None`: Configures root logger to emit single-line JSON via `JsonFormatter`.
- `mask_mobile_number(value: str) -> str`: Strips non-digits and optional leading `91` country code, returning `******XXXX` (or `****` if fewer than 4 digits).
- `create_engine_and_session_factory(database_url: str) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]`: Creates loop-safe async SQLAlchemy engine and session maker inside FastAPI lifespan or script entrypoint.
- `seed_database(database_url: Optional[str] = None) -> dict[str, int]`: Ensures schema via `init.sql`, idempotently inserts mock records using relative UTC dates, advances `complaint_ticket_seq`, and returns table counts.
- `health_check(request: Request) -> JSONResponse`: Runs `check_postgres_health` and `check_redis_health`, returning HTTP `200` when both succeed or HTTP `503` when either fails.

---

## 6. Classes and Data Models

- `Settings` (`backend/app/core/config.py`)
- `JsonFormatter` (`backend/app/core/logging.py`)
- `ExtractedEntities`, `AuthContext`, `ConversationTurn`, `ConversationContextSnapshot`, `AuthUpdate`, `ContextUpdates`, `AgentError`, `AgentInput`, `AgentOutput`, `BaseSubAgent` (`backend/app/contracts/agent_contracts.py`)
- `SessionAuthState`, `SessionContextState`, `SessionState` (`backend/app/contracts/session_contracts.py`)
- `Base`, `Customer`, `Order`, `Complaint`, `Refund` (`backend/app/db/models.py`)
- `HealthResponse` (`backend/app/api/routes/health.py`)

---

## 7. API Documentation

- **`GET /health`**
  - **200 OK:** `{"status": "ok", "postgres": "ok", "redis": "ok"}`
  - **503 Service Unavailable:** `{"status": "degraded", "postgres": "ok|error", "redis": "ok|error"}`
  - **Headers:** Returns `X-Request-ID` correlation header on every response.

---

## 8. Database Changes

- Created sequence `complaint_ticket_seq` (`START WITH 1001`).
- Created tables `customers`, `orders`, `complaints`, `refunds` with `CHECK` constraints, `ON DELETE RESTRICT` foreign keys, and query indexes.
- Seeded idempotently: `3` customers (`CUST-101`..`CUST-103`), `6` orders (`ORD-1001`..`ORD-1006`), `1` complaint (`CMP-1001`), and `2` refunds (`REF-5001`, `REF-5002`) with relative UTC timestamps.

---

## 9. Data Flow

`HTTP Client -> FastAPI request_context_middleware (X-Request-ID) -> GET /health -> check_postgres_health (SELECT 1) + check_redis_health (PING) -> JSONResponse (200 or 503)`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Docker Compose dev stack | `docker compose -f docker-compose.dev.yml up -d && docker compose -f docker-compose.dev.yml ps` | Both containers `healthy` | `voicecare-postgres-dev` (port `5433`) and `voicecare-redis-dev` (port `6379`) both `healthy` | Passed |
| Idempotent DB seed (x2) | `cd backend && PYTHONPATH=. .venv/bin/python -m app.db.seed && PYTHONPATH=. .venv/bin/python -m app.db.seed` | Same counts both runs | Both runs printed `Seed complete: {'customers': 3, 'orders': 6, 'complaints': 1, 'refunds': 2}` | Passed |
| Pytest suite | `cd backend && .venv/bin/pytest -v` | All 7 tests pass | `7 passed in 0.17s` (0 failures, 0 skipped) | Passed |
| Live `uvicorn` `/health` | Spawn `uvicorn app.main:app` and `GET http://127.0.0.1:8000/health` | HTTP `200` `{"status": "ok", "postgres": "ok", "redis": "ok"}` | `STATUS: 200`, `BODY: {'status': 'ok', 'postgres': 'ok', 'redis': 'ok'}` | Passed |
| Secret hygiene check | `git status` | `.env` and `backend/.venv/` excluded | Verified untracked/ignored cleanly | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 02 (`docs/02-architecture-finalization.md`, `docs/03-implementation-roadmap.md`).
- **Required by:** Milestone 04 (Whisper STT), Milestone 05 (LangGraph Orchestrator), and all subsequent milestones.
- **External services used:** Local Docker PostgreSQL 16 (`localhost:5433`) and Redis 7 (`localhost:6379`).
- **Required environment variables:** Local defaults work out-of-the-box; `GROQ_API_KEY` and `ELEVENLABS_API_KEY` will be required for live API calls starting in M04/M05/M07.

---

## 12. Problems and Solutions

- **Host port `5432` collision:** Another project's running Docker container (`queuefree-backend-postgres-1`) already occupied host port `5432`. **Solution:** Mapped `voicecare-postgres-dev` to host port `5433:5432` in `docker-compose.dev.yml`, `.env.example`, and `backend/app/core/config.py`, keeping internal container port `5432` unchanged so production Docker networking (M13) is unaffected.

---

## 13. Pending Work

None for Milestone 03.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** Docker Compose Postgres + Redis healthy, idempotent seeder verified twice, `7 passed` in `pytest -v`, and live `uvicorn` `/health` verified `200 OK`.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 04 — Input Audio Pipeline (Whisper STT) (`docs/milestones/04-input-audio-pipeline.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `pending`
- **Commit message:** `feat(infra): scaffold FastAPI backend, PostgreSQL schema/seed, Redis healthcheck, and contracts`
- **Files included:** `.env.example`, `docker-compose.dev.yml`, `backend/...`, `docs/milestones/03-project-scaffolding.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `seed.py` (x2), `pytest -v` (7/7 passed), live `uvicorn` `/health` smoke test
- **Push status:** Pushed to `origin/main`
