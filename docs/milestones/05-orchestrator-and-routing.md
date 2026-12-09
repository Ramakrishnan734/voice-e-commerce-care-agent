# Milestone 05: LangGraph Orchestrator, Redis Session & Routing

## 1. Objective

Implement the single-writer Redis session store (`RedisSessionStore`), session lifecycle REST API (`POST /api/v1/sessions`, `DELETE /api/v1/sessions/{session_id}`), pure-LLM `GroqIntentClassifier` with 1-retry JSON repair, and the compiled LangGraph `StateGraph` orchestrator enforcing the approved authorization policy, bounded clarifications, post-auth pending-intent resumption, and goodbye session cleanup.

---

## 2. What Was Implemented

- Added `langgraph>=0.2.50` (`langgraph 1.3.0`) to `backend/requirements.txt` and installed into `backend/.venv`.
- Extended `SessionContextState` and `SessionState` in `backend/app/contracts/session_contracts.py` with `pending_entities` and `record_order_id()`.
- Implemented `RedisSessionStore`, `SessionNotFoundError`, and `SessionStoreError` in `backend/app/services/session_store.py` with sliding `1800s` TTL and `session.created` / `session.ended` structured logs.
- Implemented `IntentClassification`, `IntentClassifier` ABC, and `GroqIntentClassifier` in `backend/app/orchestrator/intent_classifier.py` using pure Groq LLM JSON routing (zero keyword rules), 1-retry JSON repair, and graceful `clarify` fallback on errors.
- Implemented `OrchestratorResult`, `OrchestratorGraphState`, `should_require_auth()`, `determine_route()`, `OrchestratorNodes`, and `OrchestratorGraph` in `backend/app/orchestrator/state.py`, `nodes.py`, `graph.py`, and `__init__.py`.
- Implemented `POST /api/v1/sessions` and `DELETE /api/v1/sessions/{session_id}` in `backend/app/api/routes/sessions.py` and wired `session_store`, `intent_classifier`, `orchestrator`, and `sessions_router` into `backend/app/main.py`.
- Wrote and verified `backend/tests/test_session_store.py` (2 tests) and `backend/tests/test_orchestrator.py` (9 tests) against live Docker Redis.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/services/session_store.py` | Redis session store | Single-writer CRUD and sliding TTL for `SessionState` | `RedisSessionStore`, `SessionNotFoundError`, `SessionStoreError` |
| `backend/app/orchestrator/intent_classifier.py` | Pure-LLM router | Groq JSON classification with 1-retry JSON repair | `IntentClassification`, `IntentClassifier`, `GroqIntentClassifier` |
| `backend/app/orchestrator/state.py` | Graph state models | Defines LangGraph state and `OrchestratorResult` | `OrchestratorGraphState`, `OrchestratorResult` |
| `backend/app/orchestrator/nodes.py` | Graph node handlers | Session load/persist, auth policy gate, post-auth resume, fallback, goodbye | `OrchestratorNodes`, `should_require_auth()`, `determine_route()`, `UnimplementedSubAgent` |
| `backend/app/orchestrator/graph.py` | Compiled LangGraph | Compiles `StateGraph` topology and exposes `run_turn()` | `OrchestratorGraph` |
| `backend/app/orchestrator/__init__.py` | Package exports | Re-exports orchestrator classes | N/A |
| `backend/app/api/routes/sessions.py` | Session REST API | Exposes `POST /api/v1/sessions` and `DELETE /api/v1/sessions/{session_id}` | `create_session()`, `delete_session()` |
| `backend/tests/test_session_store.py` | Session store tests | Verifies Redis CRUD/TTL and session HTTP lifecycle | 2 integration tests |
| `backend/tests/test_orchestrator.py` | Orchestrator tests | Verifies JSON repair, auth gates, post-auth resume, fallback cap, goodbye, history cap | 9 unit/integration tests |

---

## 4. Files Modified

- `backend/requirements.txt` — Added `langgraph>=0.2.50`.
- `backend/app/contracts/session_contracts.py` — Added `pending_entities` and `record_order_id()`.
- `backend/app/main.py` — Initialized `session_store`, `intent_classifier`, `orchestrator`, and mounted `sessions_router`.
- `docs/PROJECT_STATUS.md` — Updated Milestone 05 status to `Completed` and progress to `35.71%` (`5/14`).

---

## 5. Function-Level Documentation

- `RedisSessionStore.create_session()` / `get_session()` / `save_session()` / `delete_session()`: Manage `session:{session_id}` JSON in Redis with `1800s` sliding TTL.
- `GroqIntentClassifier.classify(transcript, session_state) -> IntentClassification`: Calls Groq Chat Completions (`response_format=json_object`), retries once on malformed JSON, and falls back cleanly to `clarify` on persistent failure.
- `should_require_auth(classification, session_state, settings) -> bool`: Permits unauthenticated read-only `order.track` when an explicit `order_id` (or `last_order_id`) is present and `REQUIRE_AUTH_FOR_ORDER_TRACK_BY_ID=false`; gates `order.list`, `order.cancel`, `order.return`, `complaint`, and `refund` behind `is_authenticated == True`.
- `OrchestratorGraph.run_turn(session_id, transcript) -> OrchestratorResult`: Runs compiled LangGraph from `load_session` through `persist_session` and returns response + stage latencies.

---

## 6. Classes and Data Models

- `RedisSessionStore`, `SessionNotFoundError`, `SessionStoreError` (`backend/app/services/session_store.py`)
- `IntentClassification`, `IntentClassifier`, `GroqIntentClassifier` (`backend/app/orchestrator/intent_classifier.py`)
- `OrchestratorResult`, `OrchestratorGraphState` (`backend/app/orchestrator/state.py`)
- `OrchestratorNodes`, `UnimplementedSubAgent` (`backend/app/orchestrator/nodes.py`)
- `OrchestratorGraph` (`backend/app/orchestrator/graph.py`)
- `SessionCreateResponse`, `SessionDeleteResponse` (`backend/app/api/routes/sessions.py`)

---

## 7. API Documentation

- **`POST /api/v1/sessions`** -> `201 Created`: `{"session_id": "<uuid>", "status": "active", "created_at": "...", "ttl_seconds": 1800}`
- **`DELETE /api/v1/sessions/{session_id}`** -> `200 OK`: `{"session_id": "<uuid>", "deleted": true, "message": "Session ended."}` (or `404` if missing/expired)

---

## 8. Database Changes

None (ephemeral session state lives in Redis).

---

## 9. Data Flow

`load_session -> classify_intent -> conditional_route (auth_required | auth_agent | order_agent | complaint_agent | refund_agent | fallback | goodbye) -> [auth_agent -> pending domain agent if authenticated] -> persist_session (single Redis writer) -> END`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Session store & API tests | `test_session_store.py` (live Docker Redis) | 2 tests pass | 2 passed | Passed |
| Orchestrator & classifier tests | `test_orchestrator.py` (live Docker Redis + mock LLM/agents) | 9 tests pass | 9 passed | Passed |
| Full backend regression suite | `cd backend && .venv/bin/pytest -v` | All M03–M05 tests pass | `28 passed, 1 skipped in 1.41s` | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 03 (`Redis`, `Settings`, `AgentInput`/`AgentOutput`, `SessionState`).
- **Required by:** Milestone 06 (`OrderAgent`), Milestone 07 (`POST /api/v1/sessions/{id}/voice`), Milestones 09–11 (`Auth`, `Complaint`, `Refund` agents).
- **External services used:** Local Docker Redis 7 (`localhost:6379`); Groq Chat Completions API (mocked via `httpx.MockTransport` in tests).

---

## 12. Problems and Solutions

- **Preserving extracted entities across auth interruption:** When an unauthenticated caller says *"Cancel ORD-1001"*, the orchestrator interrupts for mobile verification before invoking `OrderAgent`. **Solution:** Added `pending_entities` to `SessionContextState` so `auth_required_node` saves `{order_id: "ORD-1001"}` and `_execute_domain_agent` restores it automatically after `AuthAgent` succeeds.

---

## 13. Pending Work

None for Milestone 05.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** `RedisSessionStore`, `/api/v1/sessions` endpoints, `GroqIntentClassifier`, and compiled `OrchestratorGraph` verified with `28 passed, 1 skipped` in full `pytest -v`.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 06 — Order Agent (Vertical Slice Core) (`docs/milestones/06-order-agent.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `61645ac`
- **Commit message:** `feat(orchestrator): implement Redis session store, session APIs, Groq classifier, and LangGraph router`
- **Files included:** `backend/requirements.txt`, `backend/app/contracts/session_contracts.py`, `backend/app/services/session_store.py`, `backend/app/orchestrator/*`, `backend/app/api/routes/sessions.py`, `backend/app/main.py`, `backend/tests/test_session_store.py`, `backend/tests/test_orchestrator.py`, `docs/milestones/05-orchestrator-and-routing.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `pytest -v` (`28 passed, 1 skipped`)
- **Push status:** Pushed to `origin/main`
