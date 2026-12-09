# Database Schema & Business Rules — PostgreSQL

Canonical reference for the PostgreSQL schema defined in [init.sql](../backend/app/db/init.sql), mirrored by SQLAlchemy 2.0 ORM models in [models.py](../backend/app/db/models.py), and populated idempotently by [seed.py](../backend/app/db/seed.py).

---

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
    customers ||--o{ orders : places
    customers ||--o{ complaints : raises
    customers ||--o{ refunds : receives
    orders ||--o{ complaints : has
    orders ||--o{ refunds : triggers

    customers {
        serial id PK
        varchar customer_code UK
        varchar full_name
        varchar mobile_number UK
        varchar email UK
        timestamptz created_at
    }

    orders {
        serial id PK
        varchar order_id UK
        int customer_id FK
        varchar item_name
        varchar item_category
        numeric amount
        varchar status
        varchar payment_status
        timestamptz order_date
        date estimated_delivery
        timestamptz delivered_at
        int return_window_days
        varchar tracking_number
        timestamptz updated_at
    }

    complaints {
        serial id PK
        varchar ticket_id UK
        varchar order_id FK
        int customer_id FK
        varchar issue_type
        text description
        varchar status
        timestamptz created_at
        timestamptz updated_at
    }

    refunds {
        serial id PK
        varchar refund_id UK
        varchar order_id FK
        int customer_id FK
        numeric amount
        varchar status
        timestamptz initiated_at
        date expected_by
        boolean is_escalated
        timestamptz escalated_at
        text escalation_reason
        timestamptz updated_at
    }
```

---

## 2. Sequences, Constraints & Indexes

- **Sequence:** `complaint_ticket_seq` (`START WITH 1001 INCREMENT BY 1`) generates voice-friendly ticket IDs (`CMP-1001`, `CMP-1002`, ...).
- **CHECK Constraints:**
  - `orders.amount >= 0`
  - `orders.status IN ('placed', 'confirmed', 'packed', 'shipped', 'delivered', 'cancelled', 'return_requested', 'returned')`
  - `orders.payment_status IN ('paid', 'cod_pending', 'refund_pending', 'refunded')`
  - `complaints.issue_type IN ('damaged_item', 'wrong_item', 'missing_item', 'defective', 'other')`
  - `complaints.status IN ('open', 'in_review', 'resolved', 'closed')`
  - `refunds.amount > 0`
  - `refunds.status IN ('pending', 'processing', 'completed', 'failed', 'escalated')`
- **Foreign Keys:** All foreign keys use `ON DELETE RESTRICT`.
- **Indexes:**
  - `idx_orders_customer_order_date` on `orders(customer_id, order_date DESC)`
  - `idx_complaints_customer_created_at` on `complaints(customer_id, created_at DESC)`
  - `idx_complaints_order_issue_type` on `complaints(order_id, issue_type)`
  - `idx_refunds_customer_order` on `refunds(customer_id, order_id)`

---

## 3. Backend-Enforced Business Rules

| Domain | Rule | Enforcement Layer |
|---|---|---|
| **Auth** | Mobile-number-only verification (no OTP, documented MVP scope), normalized 10 digits, 3 failed attempts lock session, masked logs (`******3210`) | `CustomerRepository` + `AuthAgent` + `OrchestratorNodes` |
| **Order Track** | Explicit `order_id` allowed read-only without auth (shipping status only, zero PII); personal listing requires auth + ownership | `OrchestratorNodes` + `OrderAgent` |
| **Order Cancel** | Allowed only if `status IN ('placed', 'confirmed', 'packed')`; locks row (`FOR UPDATE`); atomically inserts `pending` `REF-XXXX` refund if `payment_status == 'paid'` | `OrderRepository.cancel_order()` |
| **Order Return** | Allowed only if `status == 'delivered'` AND `NOW() <= delivered_at + return_window_days` | `OrderRepository.request_return()` |
| **Complaint Raise** | Requires authenticated owner of order; blocks duplicate active (`open`/`in_review`) complaint on `(order_id, issue_type)`; allocates `CMP-XXXX` via `complaint_ticket_seq` | `ComplaintRepository.create_complaint()` |
| **Refund Escalate** | Requires `status IN ('pending', 'processing', 'failed')`, `is_escalated == FALSE`, and SLA breach (`today > expected_by` OR `status == 'failed'` OR pending >= 3 days) | `RefundRepository.escalate_refund()` |

---

## 4. Seeded Mock Dataset (`python -m app.db.seed`)

### Customers

| Code | Name | Mobile | Email |
|---|---|---|---|
| `CUST-101` | Aarav Sharma | `9876543210` | `aarav.sharma@example.com` |
| `CUST-102` | Priya Nair | `9123456789` | `priya.nair@example.com` |
| `CUST-103` | Rohan Verma | `9988776655` | `rohan.verma@example.com` |

### Orders

| Order ID | Owner | Item | Amount | Status | Payment | Demo / Test Scenario |
|---|---|---|---|---|---|---|
| `ORD-1001` | `CUST-101` | Sony WH-1000XM5 Headphones | `24999.00` | `confirmed` | `paid` | Cancellable prepaid order (triggers auto refund) |
| `ORD-1002` | `CUST-101` | Apple Watch Series 10 | `46900.00` | `shipped` | `paid` | Unauthenticated tracking; non-cancellable |
| `ORD-1003` | `CUST-101` | Nike Air Zoom Pegasus 41 | `11895.00` | `delivered` (-2d) | `paid` | Return-eligible & complaint-eligible |
| `ORD-1004` | `CUST-102` | Kindle Paperwhite 16GB | `16999.00` | `delivered` (-15d) | `paid` | Return window expired (7-day window) |
| `ORD-1005` | `CUST-102` | Prestige Electric Kettle 1.5L | `1499.00` | `cancelled` | `refund_pending` | Linked to delayed refund `REF-5001` |
| `ORD-1006` | `CUST-103` | Logitech MX Master 3S Mouse | `8995.00` | `packed` | `cod_pending` | Cancellable COD order (different owner) |

### Complaints & Refunds

- **Complaint `CMP-1001`:** `ORD-1003` (`CUST-101`), `defective`, status `in_review`.
- **Refund `REF-5001`:** `ORD-1005` (`CUST-102`), `1499.00`, `pending`, `expected_by` passed (-2d) -> escalation-eligible.
- **Refund `REF-5002`:** `ORD-1004` (`CUST-102`), `16999.00`, `completed` -> non-escalatable.
