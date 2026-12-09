# Milestone 06: Order Agent (Vertical Slice Core)

## 1. Objective

Implement the first stateless domain sub-agent (`OrderAgent`) and its PostgreSQL repository (`OrderRepository`) as the canonical template for all future sub-agents (`Auth`, `Complaint`, `Refund`), enforcing deterministic cancellation and return-window rules and verifying multi-turn context resolution (`"Cancel it"`) against real PostgreSQL and Redis.

---

## 2. What Was Implemented

- Created `backend/app/repositories/order_repository.py` (`OrderRepository`, `OrderNotFoundError`, `OrderBusinessRuleError`, `normalize_order_id`, `CANCELLABLE_STATUSES`):
  - `get_by_order_id()` and `get_latest_by_customer()` / `list_by_customer()`.
  - `cancel_order()` using `SELECT ... FOR UPDATE` inside a single PostgreSQL transaction, enforcing `status IN ('placed', 'confirmed', 'packed')`, and atomically creating a `pending` `REF-XXXX` refund row when `payment_status == 'paid'`.
  - `request_return()` using `SELECT ... FOR UPDATE`, enforcing `status == 'delivered'` and `NOW() <= delivered_at + return_window_days`.
- Created `backend/app/agents/order_agent.py` (`OrderAgent(BaseSubAgent)`, `format_order_status_for_voice()`, `format_date_for_voice()`):
  - Strictly stateless (zero Redis imports), receiving `AgentInput` and returning `AgentOutput` with `ContextUpdates(last_order_id=..., last_refund_id=...)`.
  - Enforces zero-PII shipping-status-only responses for unauthenticated `order.track` by explicit `order_id`, and customer ownership checks when authenticated.
- Wired `OrderRepository` and `OrderAgent` into `OrchestratorGraph` inside `backend/app/main.py`.
- Created `backend/tests/test_order_agent.py` with 10 unit/integration tests against live Docker PostgreSQL and Redis.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/repositories/order_repository.py` | Order DB repository | Transactional PostgreSQL queries, cancel + refund creation, return-window checks | `OrderRepository`, `OrderNotFoundError`, `OrderBusinessRuleError`, `normalize_order_id()` |
| `backend/app/repositories/__init__.py` | Package exports | Re-exports repository classes | N/A |
| `backend/app/agents/order_agent.py` | Stateless Order Agent | Canonical `BaseSubAgent` template handling `track`, `list`, `cancel`, `return` | `OrderAgent`, `format_order_status_for_voice()`, `format_date_for_voice()` |
| `backend/app/agents/__init__.py` | Package exports | Re-exports `OrderAgent` | N/A |
| `backend/tests/test_order_agent.py` | Order Agent tests | Tests tracking, normalization, ownership, atomic cancel+refund, return rules, multi-turn `"Cancel it"` | 10 tests |

---

## 4. Files Modified

- `backend/app/main.py` — Instantiated `OrderRepository` and `OrderAgent` in `lifespan` and registered `"order": order_agent` in `OrchestratorGraph`.
- `docs/PROJECT_STATUS.md` — Updated Milestone 06 status to `Completed` and progress to `42.86%` (`6/14`).

---

## 5. Function-Level Documentation

- `normalize_order_id(raw: str) -> str`: Normalizes spoken variants (`"1002"`, `"ord 1002"`) to `ORD-1002`.
- `OrderRepository.cancel_order(order_id, customer_id) -> tuple[Order, Optional[Refund]]`: Locks order row, validates cancellable status, marks `cancelled`, and inserts `pending` `REF-XXXX` refund in the same transaction if prepaid.
- `OrderRepository.request_return(order_id, customer_id) -> Order`: Locks order row, verifies `delivered` status and `return_window_days`, and updates status to `return_requested`.
- `OrderAgent.execute(request: AgentInput) -> AgentOutput`: Dispatches `track`, `list`, `cancel`, or `return`, returning voice-ready plain text and `ContextUpdates`.

---

## 6. Classes and Data Models

- `OrderRepository`, `OrderNotFoundError`, `OrderBusinessRuleError` (`backend/app/repositories/order_repository.py`)
- `OrderAgent` (`backend/app/agents/order_agent.py`)

---

## 7. API Documentation

Wired into `OrchestratorGraph` (`order_agent_node`); exposed via `POST /api/v1/sessions/{session_id}/voice` in Milestone 07.

---

## 8. Database Changes

Reads `orders`, updates `orders.status` / `orders.payment_status` / `orders.updated_at`, and inserts `refunds` rows on paid order cancellations.

---

## 9. Data Flow

`OrchestratorGraph (order_agent_node) -> AgentInput -> OrderAgent.execute() -> OrderRepository (PostgreSQL transaction) -> AgentOutput (customer_response + context_updates) -> OrchestratorGraph (persist_session -> Redis)`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| Order Agent & multi-turn tests | `test_order_agent.py` (live Docker Postgres + Redis) | All 10 tests pass | 10 passed | Passed |
| Full backend regression suite | `cd backend && .venv/bin/pytest -v` | All M03–M06 tests pass | `38 passed, 1 skipped in 1.75s` | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 03 (`Order`, `Refund`, `async_sessionmaker`), Milestone 05 (`OrchestratorGraph`, `AgentInput`/`AgentOutput`).
- **Required by:** Milestone 07 (`POST /api/v1/sessions/{session_id}/voice`), Milestone 08 (Vertical Slice E2E), Milestones 09–11 (template for `AuthAgent`, `ComplaintAgent`, `RefundAgent`).

---

## 12. Problems and Solutions

- **AST vs. substring statelessness check:** Checking `"redis" not in file_text` triggered a false failure on a docstring mentioning Redis. **Solution:** Updated `test_order_agent_stateless_no_redis_import` to parse the Python AST and assert zero `import`/`from ... import` references to `redis`.

---

## 2-Minute Explainability Self-Check

1. **Boundary:** `OrderAgent` is completely stateless — it receives `AgentInput` (entities, auth snapshot, and `last_order_id` from `conversation_context`) and never touches Redis.
2. **Auth & PII:** Unauthenticated `order.track` with an explicit `order_id` returns only item name, shipping status, and delivery timing (zero PII). `list`, `cancel`, and `return` require `auth_context.is_authenticated` and verify `order.customer_id == auth_context.customer_id`.
3. **Deterministic Rules:** `OrderRepository` locks the row with `SELECT ... FOR UPDATE` and enforces `placed/confirmed/packed` for cancel (atomically inserting a `pending` `REF-XXXX` row if `paid`) and `delivered` + `delivered_at + return_window_days` for returns.
4. **Multi-Turn:** `OrderAgent` returns `ContextUpdates(last_order_id=..., last_refund_id=...)` so the orchestrator persists `"ORD-..."` to Redis and resolves follow-ups like *"Cancel it"* on the next turn.

---

## 13. Pending Work

None for Milestone 06.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** `OrderRepository` and `OrderAgent` wired into `OrchestratorGraph`; `38 passed, 1 skipped` in full `pytest -v`.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 07 — Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint (`docs/milestones/07-output-tts-pipeline.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `bcc0916`
- **Commit message:** `feat(order): implement PostgreSQL OrderRepository and stateless OrderAgent`
- **Files included:** `backend/app/repositories/*`, `backend/app/agents/*`, `backend/app/main.py`, `backend/tests/test_order_agent.py`, `docs/milestones/06-order-agent.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `pytest -v` (`38 passed, 1 skipped`)
- **Push status:** Pushed to `origin/main`
