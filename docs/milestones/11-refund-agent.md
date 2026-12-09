# Milestone 11: Refund Agent

## 1. Objective

Implement the stateless `RefundAgent` and `RefundRepository` for checking refund status and escalating eligible delayed or failed refunds under deterministic backend SLA rules, completing all 4 domain sub-agents (`Auth`, `Order`, `Complaint`, `Refund`).

---

## 2. What Was Implemented

- Created `backend/app/repositories/refund_repository.py` (`RefundRepository`, `RefundNotFoundError`, `RefundBusinessRuleError`, `normalize_refund_id()`):
  - `get_by_refund_id()`, `get_by_order_id()`, and `get_latest_by_customer()` enforcing `customer_id` ownership.
  - `escalate_refund()` using `SELECT ... FOR UPDATE` inside a PostgreSQL transaction, enforcing:
    - Rejects already-escalated (`refund_already_escalated`) and completed (`refund_already_completed`) refunds.
    - Requires `status IN ('pending', 'processing', 'failed')`.
    - Enforces SLA eligibility: `today > expected_by` OR `status == 'failed'` OR `(now - initiated_at) >= 3 days` (else `refund_within_sla`).
    - Updates `status='escalated'`, `is_escalated=True`, `escalated_at`, `escalation_reason`, and `updated_at`.
- Created `backend/app/agents/refund_agent.py` (`RefundAgent(BaseSubAgent)`):
  - Strictly stateless (zero Redis imports).
  - Enforces authentication (defense in depth) and dispatches `check_status` and `escalate` with multi-turn `last_refund_id` / `last_order_id` context resolution.
- Wired `RefundRepository` and `RefundAgent` into `OrchestratorGraph` in `backend/app/main.py` (all 4 sub-agents now active).
- Created `backend/tests/test_refund_agent.py` with 6 tests against live Docker PostgreSQL and Redis.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/repositories/refund_repository.py` | Refund DB repository | Ownership-scoped lookups and SLA-gated escalation transactions | `RefundRepository`, `RefundNotFoundError`, `RefundBusinessRuleError`, `normalize_refund_id()` |
| `backend/app/agents/refund_agent.py` | Stateless Refund Agent | Handles `check_status` and `escalate` with context updates | `RefundAgent` |
| `backend/tests/test_refund_agent.py` | Refund Agent tests | Tests lookups, SLA escalations, rejections, multi-turn `"Escalate it"` | 6 tests |

---

## 4. Files Modified

- `backend/app/repositories/__init__.py` — Exported `RefundRepository` and helpers.
- `backend/app/agents/__init__.py` — Exported `RefundAgent`.
- `backend/app/main.py` — Instantiated `RefundRepository` and `RefundAgent` and registered `"refund": refund_agent` in `OrchestratorGraph`.
- `docs/PROJECT_STATUS.md` — Updated Milestone 11 status to `Completed` and progress to `78.57%` (`11/14`).

---

## 5. Function-Level Documentation

- `normalize_refund_id(raw: str) -> str`: Normalizes spoken/typed variants (`"5001"`, `"ref 5001"`) to `"REF-5001"`.
- `RefundRepository.escalate_refund(...) -> Refund`: Locks row, validates status and SLA breach, updates `refunds` to `escalated`.
- `RefundAgent.execute(request: AgentInput) -> AgentOutput`: Dispatches `check_status` and `escalate`, returning `last_order_id` and `last_refund_id` in `context_updates`.

---

## 6. Classes and Data Models

- `RefundRepository`, `RefundNotFoundError`, `RefundBusinessRuleError` (`backend/app/repositories/refund_repository.py`)
- `RefundAgent` (`backend/app/agents/refund_agent.py`)

---

## 7. API Documentation

Wired into `OrchestratorGraph` (`refund_agent_node`), exposed via `POST /api/v1/sessions/{session_id}/voice`.

---

## 8. Database Changes

Reads and updates `refunds` table.

---

## 9. Data Flow

`Auth Gate -> AuthAgent (if needed) -> refund_agent_node -> RefundAgent.execute() -> RefundRepository (PostgreSQL) -> ContextUpdates(last_refund_id) -> persist_session (Redis)`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Refund Agent tests | `test_refund_agent.py` (live Docker Postgres + Redis) | All 6 tests pass | 6 passed | Passed |
| Full backend regression suite | `cd backend && .venv/bin/pytest -v` | All M03–M11 tests pass | `70 passed, 2 skipped in 2.66s` | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 03 (`Refund`), Milestone 06 (`OrderAgent` template & `format_date_for_voice`), Milestone 09 (`AuthAgent`).
- **Required by:** Milestone 12 (End-to-End Testing & Hardening).

---

## 12. Problems and Solutions

- **Avoiding stale calendar assumptions in SLA escalation tests:** Testing `expected_by` SLA rules with hardcoded dates would break over time. **Solution:** Generated temporary refund test fixtures relative to `datetime.now(timezone.utc)` (`initiated_days_ago`, `expected_offset_days`) and cleaned them up in `finally` blocks.

---

## 2-Minute Explainability Self-Check

1. **Statelessness:** `RefundAgent` has zero Redis imports; it resolves `refund_id` or `order_id` from `extracted_entities` or `conversation_context` (`last_refund_id` / `last_order_id`).
2. **Backend SLA Rules:** `RefundRepository.escalate_refund()` locks the row with `SELECT ... FOR UPDATE`, rejects completed or already-escalated refunds, and only escalates `pending`/`processing`/`failed` refunds when `expected_by` has passed, `status == 'failed'`, or pending >= 3 days.
3. **Multi-Turn:** `check_status` stores `last_refund_id` in Redis so a follow-up *"Escalate it"* executes directly on that refund.

---

## 13. Pending Work

None for Milestone 11.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** All 4 sub-agents (`auth`, `order`, `complaint`, `refund`) wired into `OrchestratorGraph`; `70 passed, 2 skipped` in full `pytest -v`.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 12 — End-to-End Testing & Hardening (`docs/milestones/12-end-to-end-testing.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `pending`
- **Commit message:** `feat(refund): implement RefundRepository and stateless RefundAgent with SLA escalation rules`
- **Files included:** `backend/app/repositories/refund_repository.py`, `backend/app/agents/refund_agent.py`, `backend/app/repositories/__init__.py`, `backend/app/agents/__init__.py`, `backend/app/main.py`, `backend/tests/test_refund_agent.py`, `docs/milestones/11-refund-agent.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `pytest -v` (`70 passed, 2 skipped`)
- **Push status:** Pushed to `origin/main`
