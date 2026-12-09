# Milestone 12: End-to-End Testing & Hardening

## 1. Objective

Harden the orchestrator and frontend client against production edge cases, implement a comprehensive 9-scenario end-to-end REST test suite exercising all 4 real sub-agents against live PostgreSQL and Redis, and author canonical API and database reference documentation.

---

## 2. What Was Implemented

- **Backend Orchestrator Hardening (`backend/app/orchestrator/nodes.py`):**
  - Added `_default_sub_action(intent, entities)` so an unset `sub_action` from the LLM defaults cleanly per domain (`order -> track`, `complaint -> ticket_status` if `ticket_id` else `raise_ticket`, `refund -> check_status`, `auth -> verify_mobile`) across both `auth_required_node` and `_execute_domain_agent`.
  - Wrapped sub-agent execution in `auth_agent_node` and `_execute_domain_agent` with defensive exception guards logging `agent.error` and returning a voice-safe `AgentOutput(status="error", code="agent_internal_error")` instead of crashing with HTTP `500`.
- **Frontend Production Proxy Hardening (`frontend/src/api/voiceApi.js`):**
  - Added `resolveApiV1()` using nullish coalescing (`??`) so `VITE_API_BASE_URL=""` resolves to same-origin `"/api/v1"` behind Nginx in Docker production while defaulting to `"http://127.0.0.1:8000/api/v1"` in local dev.
- **Full 9-Scenario E2E Suite (`backend/tests/test_e2e_scenarios.py`):**
  - Verified all 8+ core scenarios plus hardening edge cases over FastAPI REST endpoints against real Docker PostgreSQL + Redis + compiled LangGraph + all 4 real sub-agents:
    1. Order tracking (`ORD-1002`) unauthenticated, zero PII, base64 MP3, `<5000ms` latency.
    2. Auth gate -> mobile verify -> auto-resume paid order cancel -> atomic pending refund.
    3. Damaged-item complaint -> voice-formatted `C M P, ...` ticket -> follow-up status -> duplicate block.
    4. Refund status check via auth resume (`REF-5001`).
    5. Multi-turn refund escalation (`"Escalate it"`) + re-escalation rejection.
    6. Ambiguous clarification cap (2 turns -> service menu + human agent offer + reset) & `out_of_scope`.
    7. Unclear audio (`unclear_audio`), STT outage (`stt_error`) without polluting Redis history, and `tts_fallback=true`.
    8. Multi-turn `"Cancel it"`, delivered return eligibility, and `goodbye` deleting Redis session (`404` after).
    9. Sub-agent unexpected exception graceful HTTP `200` recovery + `sub_action=None` complaint default.
- **Reference Documentation:**
  - Created `docs/API_REFERENCE.md` and `docs/DATABASE_SCHEMA.md`.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/tests/test_e2e_scenarios.py` | Full E2E suite | Tests all 4 real agents over HTTP + Postgres + Redis | 9 E2E scenario tests |
| `docs/API_REFERENCE.md` | REST API spec | Complete endpoint docs, `VoiceTurnResponse` schema, curl examples | N/A |
| `docs/DATABASE_SCHEMA.md` | DB schema spec | Mermaid ER diagram, constraints, indexes, rules, seeded mock dataset | N/A |

---

## 4. Files Modified

- `backend/app/orchestrator/nodes.py` — Added `_default_sub_action()` and defensive `try/except` around sub-agent execution.
- `frontend/src/api/voiceApi.js` — Added `resolveApiV1()` supporting same-origin `""` base URL for Nginx.
- `frontend/src/api/voiceApi.test.js` — Added `resolveApiV1` unit test.
- `docs/PROJECT_STATUS.md` — Updated Milestone 12 status to `Completed` and progress to `85.71%` (`12/14`).

---

## 5. Function-Level Documentation

- `_default_sub_action(intent, entities) -> str`: Domain-aware fallback sub-action selection when LLM omits `sub_action`.
- `resolveApiV1(baseUrl) -> str`: Resolves `VITE_API_BASE_URL` cleanly for both same-origin Docker Nginx (`"" -> "/api/v1"`) and local dev (`undefined -> "http://127.0.0.1:8000/api/v1"`).

---

## 6. Classes and Data Models

No schema breaking changes (all existing contracts verified stable).

---

## 7. API Documentation

Published in [docs/API_REFERENCE.md](../API_REFERENCE.md).

---

## 8. Database Changes

None (schema and seed dataset documented in [docs/DATABASE_SCHEMA.md](../DATABASE_SCHEMA.md)).

---

## 9. Data Flow

End-to-end REST audio flow verified across all 4 agents (`Auth`, `Order`, `Complaint`, `Refund`), fallback paths, and session cleanup.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Full backend suite (9 test files) | `cd backend && .venv/bin/pytest -v` | All unit, integration & E2E tests pass | `79 passed, 2 skipped in 3.13s` | Passed |
| Frontend unit tests | `cd frontend && npm test` | All 6 vitest tests pass | `6 passed in 250ms` | Passed |
| Frontend production build | `cd frontend && npm run build` | Clean bundle build | `dist/assets/index-*.js 147.75 kB (48.01 kB gzip)` | Passed |
| Frontend production dependency audit | `cd frontend && npm audit --omit=dev` | Zero production vulnerabilities | `found 0 vulnerabilities` | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestones 08–11.
- **Required by:** Milestone 13 (Dockerization & AWS EC2 Deployment).

---

## 12. Problems and Solutions

- **Default `sub_action` bug on auth resume:** Previously `auth_required_node` fell back to `"track"` whenever `classification.sub_action` was `None`, which would misroute an unauthenticated complaint if the LLM omitted `sub_action`. **Solution:** Added domain-aware `_default_sub_action(intent, entities)` and verified in Scenario 9.
- **Same-origin Nginx base URL bug:** Previously `VITE_API_BASE_URL || "http://127.0.0.1:8000"` ignored an explicit empty string `""`. **Solution:** Switched to nullish coalescing (`??`) in `resolveApiV1()`.
- **Frontend `npm audit` clarification:** Verified `npm audit --omit=dev` reports **0 vulnerabilities** in production runtime dependencies (`react`, `react-dom`); the 6 dev-only advisories affect only the local dev server toolchain (`vite`/`vitest`).

---

## 13. Pending Work

- Live external API smoke tests (`test_groq_whisper_live_smoke`, `test_elevenlabs_tts_live_smoke`) and live browser mic check remain pending user `.env` credentials (`GROQ_API_KEY`, `ELEVENLABS_API_KEY`).

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** `79 passed, 2 skipped` backend tests, `6 passed` frontend tests, clean Vite build, `0` prod npm vulnerabilities, `API_REFERENCE.md` and `DATABASE_SCHEMA.md` complete.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 13 — Dockerization & AWS EC2 Deployment (`docs/milestones/13-docker-and-deployment.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `583d468`
- **Commit message:** `test(e2e): add full 9-scenario E2E suite, hardening fixes, API reference, and DB schema docs`
- **Files included:** `backend/app/orchestrator/nodes.py`, `backend/tests/test_e2e_scenarios.py`, `frontend/src/api/voiceApi.js`, `frontend/src/api/voiceApi.test.js`, `docs/API_REFERENCE.md`, `docs/DATABASE_SCHEMA.md`, `docs/milestones/12-end-to-end-testing.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** backend `pytest -v` (`79 passed, 2 skipped`), frontend `npm test` (`6 passed`), `npm run build`, `npm audit --omit=dev` (`0 vulnerabilities`)
- **Push status:** Pushed to `origin/main`
