# Milestone 09: Authentication Agent

## 1. Objective

Implement the stateless `AuthAgent` and `CustomerRepository` (mobile-number verification without OTP, documented as an intentional MVP scope limitation per Gap 2) with spoken mobile normalization, automatic log masking, a 3-attempt per-session lockout, and automatic post-auth resumption of protected actions in `OrchestratorGraph`.

---

## 2. What Was Implemented

- Created `backend/app/repositories/customer_repository.py` (`CustomerRepository`, `normalize_mobile_number()`):
  - Normalizes formatted (`+91 98765-43210`, `09876543210`, `091...`) and spoken digit words (`"nine eight seven..."`) into 10-digit mobile numbers.
  - Queries PostgreSQL `customers` by normalized mobile number and logs `db.query` with `mask_mobile_number()` (`******3210`) — never logging raw mobile numbers.
- Created `backend/app/agents/auth_agent.py` (`AuthAgent(BaseSubAgent)`):
  - Strictly stateless (zero Redis imports).
  - Returns `AuthUpdate` in `context_updates` for the single-writer orchestrator.
  - Enforces a 3-attempt lockout (`max_failed_attempts=3`) per session without burning attempts when no digits are detected (`needs_input`).
- Updated `backend/app/orchestrator/nodes.py`:
  - Added lockout guard in `auth_required_node` so locked sessions cannot re-prompt for verification.
  - Reset `clarification_count = 0` on successful authentication in `auth_agent_node`.
- Wired `CustomerRepository` and `AuthAgent` into `OrchestratorGraph` in `backend/app/main.py`.
- Created `backend/tests/test_auth_agent.py` with 8 tests against live Docker PostgreSQL and Redis.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/repositories/customer_repository.py` | Customer DB repository | Mobile normalization & masked PostgreSQL customer lookup | `CustomerRepository`, `normalize_mobile_number()` |
| `backend/app/agents/auth_agent.py` | Stateless Auth Agent | Verifies registered mobile number, enforces 3-attempt cap, returns `AuthUpdate` | `AuthAgent` |
| `backend/tests/test_auth_agent.py` | Auth Agent tests | Tests normalization, verification, 3-attempt lockout, post-auth resume, statelessness | 8 tests |

---

## 4. Files Modified

- `backend/app/repositories/__init__.py` — Exported `CustomerRepository`, `normalize_mobile_number`.
- `backend/app/agents/__init__.py` — Exported `AuthAgent`.
- `backend/app/orchestrator/nodes.py` — Added `auth_locked` guard in `auth_required_node` and `clarification_count` reset in `auth_agent_node`.
- `backend/app/main.py` — Instantiated `CustomerRepository` and `AuthAgent` and registered `"auth": auth_agent` in `OrchestratorGraph`.
- `docs/PROJECT_STATUS.md` — Updated Milestone 09 status to `Completed` and progress to `64.29%` (`9/14`).

---

## 5. Function-Level Documentation

- `normalize_mobile_number(raw) -> Optional[str]`: Strips `+91`/`0` prefixes, spaces, and punctuation (or converts spoken digit words) to a 10-digit string.
- `CustomerRepository.get_by_mobile(mobile_number) -> Optional[Customer]`: Queries `customers` by normalized mobile and logs only `******XXXX`.
- `AuthAgent.execute(request: AgentInput) -> AgentOutput`: Verifies identity, increments `failed_attempts` on unknown numbers, locks at 3 failures (`auth_locked`), and returns `AuthUpdate` on success.

---

## 6. Classes and Data Models

- `CustomerRepository` (`backend/app/repositories/customer_repository.py`)
- `AuthAgent` (`backend/app/agents/auth_agent.py`)

---

## 7. API Documentation

Wired into `OrchestratorGraph` (`auth_agent_node`); invoked automatically on protected intents (`order.list`, `order.cancel`, `order.return`, `complaint`, `refund`) or explicit verification turns via `POST /api/v1/sessions/{session_id}/voice`.

---

## 8. Database Changes

Reads `customers` table.

---

## 9. Data Flow

`Protected Intent (unauthenticated) -> auth_required_node (saves pending_intent + pending_entities) -> Caller speaks mobile -> auth_agent_node -> AuthAgent.execute() -> CustomerRepository (PostgreSQL) -> AuthUpdate -> OrchestratorGraph resumes pending_intent -> persist_session (Redis)`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Auth Agent & post-auth resume tests | `test_auth_agent.py` (live Docker Postgres + Redis) | All 8 tests pass | 8 passed | Passed |
| Full backend regression suite | `cd backend && .venv/bin/pytest -v` | All M03–M09 tests pass | `56 passed, 2 skipped in 2.19s` | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 03 (`Customer` ORM), Milestone 05 (`OrchestratorGraph`, `AuthUpdate`), Milestone 06 (`OrderAgent` template & post-auth resume target).
- **Required by:** Milestones 10 (`ComplaintAgent`) and 11 (`RefundAgent`).

---

## 12. Problems and Solutions

- **Intentional Scope Limitation (No OTP):** Mobile-number-only verification without SMS OTP is documented as an explicit MVP scope decision (Gap 2) — guarded by normalization, 3-attempt per-session lockout, log masking (`******3210`), and backend `customer_id` ownership checks on all mutations.

---

## 2-Minute Explainability Self-Check

1. **Statelessness:** `AuthAgent` has zero Redis imports; it reads `failed_attempts` from `request.auth_context` and returns `AuthUpdate` in `context_updates` for `persist_session_node`.
2. **Normalization & Privacy:** `normalize_mobile_number()` strips `+91`/leading `0`/formatting and handles spoken digit words; `CustomerRepository` logs only `mask_mobile_number()`.
3. **Lockout & Resume:** 3 consecutive failed lookups set `failed_attempts=3` (`auth_locked`), blocking further verification or protected prompts in that session. On success, `OrchestratorGraph` immediately resumes `pending_intent` (`order.list`, `order.cancel`, etc.) in the same turn.

---

## 13. Pending Work

None for Milestone 09.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** `CustomerRepository` and `AuthAgent` wired into `OrchestratorGraph`; `56 passed, 2 skipped` in full `pytest -v`.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 10 — Complaint Agent (`docs/milestones/10-complaint-agent.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `pending`
- **Commit message:** `feat(auth): implement CustomerRepository and stateless AuthAgent with lockout and post-auth resume`
- **Files included:** `backend/app/repositories/customer_repository.py`, `backend/app/agents/auth_agent.py`, `backend/app/repositories/__init__.py`, `backend/app/agents/__init__.py`, `backend/app/orchestrator/nodes.py`, `backend/app/main.py`, `backend/tests/test_auth_agent.py`, `docs/milestones/09-authentication-agent.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `pytest -v` (`56 passed, 2 skipped`)
- **Push status:** Pushed to `origin/main`
