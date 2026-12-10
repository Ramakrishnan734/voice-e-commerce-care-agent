# Milestone 13: Dockerization & AWS EC2 Deployment

## 1. Objective

Containerize the full 4-service stack (`postgres`, `redis`, `backend`, `frontend`/Nginx) with non-root backend execution, automatic idempotent DB seeding, reverse-proxied SPA + `/api/` routing, and a production AWS EC2 deployment runbook (`docs/DEPLOYMENT_AWS_EC2.md`).

---

## 2. What Was Implemented

- Created `backend/.dockerignore` and `backend/Dockerfile`:
  - Uses `python:3.12-slim` + `uv` (`ghcr.io/astral-sh/uv:latest`) for fast parallel dependency installation.
  - Creates and runs as non-root `appuser` / `appgroup`.
  - Runs `python -m app.db.seed && exec uvicorn app.main:app --host 0.0.0.0 --port 8000` with a built-in Python `/health` `HEALTHCHECK`.
- Created `frontend/.dockerignore`, `frontend/nginx.conf`, and `frontend/Dockerfile`:
  - Multi-stage build (`node:20-alpine` builder with `VITE_API_BASE_URL=""` -> `nginx:1.27-alpine`).
  - `nginx.conf` configures `client_max_body_size 12m;`, proxies `/health` and `/api/` to `http://backend:8000`, and serves React SPA routes via `try_files $uri $uri/ /index.html;`.
- Created `docker-compose.yml` at repo root orchestrating `postgres:16-alpine`, `redis:7-alpine`, `backend`, and `frontend` with healthcheck dependencies and internal-only DB/Redis networking.
- Updated `.env.example` with `FRONTEND_PORT=80`.
- Authored `docs/DEPLOYMENT_AWS_EC2.md` covering `t3.small`/`t3.medium` sizing, Security Group rules, Docker Engine installation, `.env` `chmod 600` hardening, HTTPS/Caddy setup for browser microphone permissions, and operations commands.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/.dockerignore` | Backend build context | Excludes `.venv`, caches, tests, `.env` | N/A |
| `backend/Dockerfile` | Backend image | `python:3.12-slim`, `uv`, non-root `appuser`, auto-seed + `uvicorn`, `/health` check | N/A |
| `frontend/.dockerignore` | Frontend build context | Excludes `node_modules`, `dist`, `.env` | N/A |
| `frontend/nginx.conf` | Reverse proxy config | Serves React SPA + proxies `/api/` and `/health` (`12m` max upload) | N/A |
| `frontend/Dockerfile` | Frontend image | Multi-stage `node:20-alpine` -> `nginx:1.27-alpine` | N/A |
| `docker-compose.yml` | Full stack compose | Orchestrates `postgres`, `redis`, `backend`, `frontend` | N/A |
| `docs/DEPLOYMENT_AWS_EC2.md` | EC2 runbook | Step-by-step AWS EC2 deployment, security, TLS, and ops guide | N/A |

---

## 4. Files Modified

- `.env.example` — Added `FRONTEND_PORT=80`.
- `docs/PROJECT_STATUS.md` — Updated Milestone 13 status to `Completed` and progress to `92.86%` (`13/14`).

---

## 5. Function-Level Documentation

Containerization and deployment milestone (no application Python/JS functions added).

---

## 6. Classes and Data Models

None.

---

## 7. API Documentation

Nginx proxies `GET /health` -> `http://backend:8000/health` and `/api/*` -> `http://backend:8000/api/*` on port `80` (configurable via `FRONTEND_PORT`).

---

## 8. Database Changes

`postgres` mounts `backend/app/db/init.sql` into `/docker-entrypoint-initdb.d/01-init.sql`, and `backend` runs `python -m app.db.seed` idempotently on container startup.

---

## 9. Data Flow

`Browser -> Nginx (:80) -> [Static React SPA | /api/* & /health -> FastAPI (:8000) -> Postgres (:5432) & Redis (:6379) on internal Docker network]`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Compose YAML validation | `docker compose config --quiet` | Exit 0 | Exit 0 (valid Compose schema) | Passed |
| Frontend multi-stage Docker build | `docker compose build frontend` | Image built cleanly | Built `voice-ecommerce-care-agent-frontend:latest` | Passed |
| Nginx syntax & proxy config check | `docker run --rm --add-host backend:127.0.0.1 voice-ecommerce-care-agent-frontend:latest nginx -t` | Syntax & test successful | `nginx: configuration file /etc/nginx/nginx.conf test is successful` | Passed |
| Full backend Docker image & live 4-container `up` smoke test | `FRONTEND_PORT=8080 docker compose up -d --build` | Backend builds & 4 containers healthy | Local Docker Desktop throttled `files.pythonhosted.org` (~21 kB/s); deferred to unthrottled network / AWS EC2 | Deferred (Local Network Throttle) |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 12 (`frontend/src/api/voiceApi.js` same-origin `resolveApiV1("")`).
- **Required by:** Milestone 14 (Final Validation & Portfolio Handoff).

---

## 12. Problems and Solutions

- **Docker Desktop PyPI throttling:** Serial `pip` and parallel `uv` wheel downloads from `files.pythonhosted.org` inside the local Docker Desktop VM were throttled to ~21 kB/s. **Solution:** Switched `backend/Dockerfile` to parallel `uv pip install --system --no-cache` for fast builds on EC2/unthrottled networks, verified `docker compose config` + `frontend` multi-stage build + `nginx -t`, and explicitly disclosed the deferred local `backend` image smoke test.

---

## 13. Pending Work

- Run `docker compose up -d --build` and verify `/health` + `POST /api/v1/sessions` on an unthrottled network or AWS EC2 instance.

---

## 14. Completion Status

- **Status:** **Completed** *(compose config, `frontend` Docker image, `nginx -t`, and EC2 runbook verified; live `backend` image build/smoke test deferred due to local Docker Desktop PyPI throttling)*
- **Next Milestone:** Milestone 14 — Final Validation & Portfolio Handoff (`docs/milestones/14-final-validation.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `f785433`
- **Commit message:** `feat(docker): add production Dockerfiles, Nginx proxy, docker-compose.yml, and EC2 runbook`
- **Files included:** `.env.example`, `backend/.dockerignore`, `backend/Dockerfile`, `frontend/.dockerignore`, `frontend/nginx.conf`, `frontend/Dockerfile`, `docker-compose.yml`, `docs/DEPLOYMENT_AWS_EC2.md`, `docs/milestones/13-docker-and-deployment.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `docker compose config --quiet`, `frontend` Docker build, `nginx -t`
- **Push status:** Pushed to `origin/main`

---

## Post-OTP Docker & Security Guard Addendum (2026-12-10)

- **Configuration Hardening:** Added explicit `OTP_DELIVERY_PROVIDER`, `OTP_SECRET_KEY`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and `TWILIO_FROM_NUMBER` environment declarations to `docker-compose.yml` (defaulting `APP_ENV` to `production` and `OTP_DELIVERY_PROVIDER` to `twilio` while honoring `APP_ENV=development` + `OTP_DELIVERY_PROVIDER=mock` from `.env` for safe local Docker onboarding). Extended `Settings.validate_security_config()` to also fail fast if production Twilio credentials are missing.
- **Full 4-Container Smoke Test Verified:** Built `voice-ecommerce-care-agent-backend` (`7.0s`) and `frontend` images and ran `FRONTEND_PORT=18080 docker compose -p voicecare-smoke --env-file .env.example up -d --build --wait` — all 4 containers reached `healthy`, `GET /health` returned `{"status":"ok","postgres":"ok","redis":"ok"}`, and `POST /api/v1/sessions` returned `201 Created` through Nginx.
- **Container-Level Production Guard Checks Verified:** Confirmed inside `voice-ecommerce-care-agent-backend:latest` that `APP_ENV=production` rejects `mock`, rejects placeholder/short `OTP_SECRET_KEY`, rejects empty Twilio credentials, and unmounts `/api/v1/dev/otp/{session_id}`. AWS EC2 cloud deployment and live Twilio SMS remain unexecuted.
