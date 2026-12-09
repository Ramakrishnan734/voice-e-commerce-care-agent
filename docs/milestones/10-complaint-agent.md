# Milestone 10: Complaint Agent

## 1. Objective

Implement the stateless `ComplaintAgent` and `ComplaintRepository` for raising and checking e-commerce complaints with PostgreSQL sequence-backed `CMP-XXXX` ticket IDs, duplicate-open-complaint prevention, customer ownership verification, and voice-friendly ticket playback (`"C M P, 1 0 0 1"`).

---

## 2. What Was Implemented

- Created `backend/app/repositories/complaint_repository.py` (`ComplaintRepository`, `ComplaintOrderNotFoundError`, `DuplicateOpenComplaintError`, `ComplaintNotFoundError`, `normalize_ticket_id()`, `normalize_issue_type()`, `format_ticket_for_voice()`):
  - Verifies customer ownership on `orders` before creating a ticket.
  - Prevents duplicate active (`open` / `in_review`) complaints for the same `(order_id, customer_id, issue_type)`.
  - Generates sequential `CMP-XXXX` ticket IDs from PostgreSQL `complaint_ticket_seq`.
  - Supports `get_by_ticket_id()` and `get_latest_by_customer()`.
- Created `backend/app/agents/complaint_agent.py` (`ComplaintAgent(BaseSubAgent)`):
  - Strictly stateless (zero Redis imports).
  - Enforces authentication (defense in depth) and dispatches `raise_ticket` and `ticket_status`.
  - Formats ticket IDs for ElevenLabs TTS via `format_ticket_for_voice()` and returns `ContextUpdates(last_order_id=..., last_ticket_id=...)`.
- Wired `ComplaintRepository` and `ComplaintAgent` into `OrchestratorGraph` in `backend/app/main.py`.
- Created `backend/tests/test_complaint_agent.py` with 8 tests against live Docker PostgreSQL and Redis.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/repositories/complaint_repository.py` | Complaint DB repository | Sequence-backed `CMP-XXXX` creation, duplicate check, ownership lookup | `ComplaintRepository`, `format_ticket_for_voice()`, `normalize_ticket_id()`, `normalize_issue_type()` |
| `backend/app/agents/complaint_agent.py` | Stateless Complaint Agent | Handles `raise_ticket` and `ticket_status` with voice formatting | `ComplaintAgent` |
| `backend/tests/test_complaint_agent.py` | Complaint Agent tests | Tests sequence increment, duplicate prevention, ownership, multi-turn status | 8 tests |

---

## 4. Files Modified

- `backend/app/repositories/__init__.py` — Exported `ComplaintRepository` and helpers.
- `backend/app/agents/__init__.py` — Exported `ComplaintAgent`.
- `backend/app/main.py` — Instantiated `ComplaintRepository` and `ComplaintAgent` and registered `"complaint": complaint_agent` in `OrchestratorGraph`.
- `docs/PROJECT_STATUS.md` — Updated Milestone 10 status to `Completed` and progress to `71.43%` (`10/14`).

---

## 5. Function-Level Documentation

- `format_ticket_for_voice(ticket_id: str) -> str`: Converts `"CMP-1001"` to `"C M P, 1 0 0 1"` for natural voice playback.
- `ComplaintRepository.create_complaint(...) -> Complaint`: Verifies order ownership, checks active duplicates, fetches `nextval('complaint_ticket_seq')`, and inserts `CMP-XXXX`.
- `ComplaintAgent.execute(request: AgentInput) -> AgentOutput`: Dispatches `raise_ticket` and `ticket_status`, returning `last_ticket_id` in `context_updates`.

---

## 6. Classes and Data Models

- `ComplaintRepository`, `ComplaintOrderNotFoundError`, `DuplicateOpenComplaintError`, `ComplaintNotFoundError` (`backend/app/repositories/complaint_repository.py`)
- `ComplaintAgent` (`backend/app/agents/complaint_agent.py`)

---

## 7. API Documentation

Wired into `OrchestratorGraph` (`complaint_agent_node`), exposed via `POST /api/v1/sessions/{session_id}/voice`.

---

## 8. Database Changes

Reads `orders` and reads/inserts `complaints` using `complaint_ticket_seq`.

---

## 9. Data Flow

`Auth Gate -> AuthAgent (if needed) -> complaint_agent_node -> ComplaintAgent.execute() -> ComplaintRepository (PostgreSQL) -> ContextUpdates(last_ticket_id) -> persist_session (Redis)`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Complaint Agent tests | `test_complaint_agent.py` (live Docker Postgres + Redis) | All 8 tests pass | 8 passed | Passed |
| Full backend regression suite | `cd backend && .venv/bin/pytest -v` | All M03–M10 tests pass | `64 passed, 2 skipped in 2.47s` | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 03 (`Complaint`, `complaint_ticket_seq`), Milestone 06 (`OrderAgent` template), Milestone 09 (`AuthAgent`).
- **Required by:** Milestone 12 (E2E Testing & Hardening).

---

## 12. Problems and Solutions

- **Voice readability of alphanumeric ticket IDs:** Raw `"CMP-1002"` can be mispronounced by TTS engines. **Solution:** Added `format_ticket_for_voice()` (`"C M P, 1 0 0 2"`) while preserving canonical `"CMP-1002"` in `structured_data` and Redis `last_ticket_id`.

---

## 2-Minute Explainability Self-Check

1. **Statelessness:** `ComplaintAgent` has zero Redis imports; it reads `customer_id` from `auth_context` and `last_order_id`/`last_ticket_id` from `conversation_context`.
2. **Backend Rules:** `ComplaintRepository` verifies order ownership (`customer_id`), blocks duplicate active (`open`/`in_review`) complaints for the same `(order_id, issue_type)`, and generates `CMP-XXXX` from PostgreSQL `complaint_ticket_seq`.
3. **Voice UX:** Ticket IDs are spoken via `format_ticket_for_voice()` and stored in `last_ticket_id` so follow-ups like *"What is the status of my complaint?"* resolve automatically.

---

## 13. Pending Work

None for Milestone 10.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** `ComplaintRepository` and `ComplaintAgent` wired into `OrchestratorGraph`; `64 passed, 2 skipped` in full `pytest -v`.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 11 — Refund Agent (`docs/milestones/11-refund-agent.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `152d03a`
- **Commit message:** `feat(complaint): implement ComplaintRepository and stateless ComplaintAgent with CMP-XXXX sequence`
- **Files included:** `backend/app/repositories/complaint_repository.py`, `backend/app/agents/complaint_agent.py`, `backend/app/repositories/__init__.py`, `backend/app/agents/__init__.py`, `backend/app/main.py`, `backend/tests/test_complaint_agent.py`, `docs/milestones/10-complaint-agent.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `pytest -v` (`64 passed, 2 skipped`)
- **Push status:** Pushed to `origin/main`
