-- PostgreSQL schema for Voice E-commerce Customer Care Agent
-- Matches docs/02-architecture-finalization.md Section C.3

CREATE SEQUENCE IF NOT EXISTS complaint_ticket_seq
    START WITH 1001
    INCREMENT BY 1;

CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    customer_code VARCHAR(20) UNIQUE NOT NULL,
    full_name VARCHAR(120) NOT NULL,
    mobile_number VARCHAR(15) UNIQUE NOT NULL,
    email VARCHAR(255) UNIQUE NOT NULL,
    is_phone_verified BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE customers
    ADD COLUMN IF NOT EXISTS is_phone_verified BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    order_id VARCHAR(20) UNIQUE NOT NULL,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT,
    item_name VARCHAR(200) NOT NULL,
    item_category VARCHAR(80) NOT NULL,
    amount NUMERIC(10, 2) NOT NULL CHECK (amount >= 0),
    status VARCHAR(30) NOT NULL CHECK (
        status IN (
            'placed',
            'confirmed',
            'packed',
            'shipped',
            'delivered',
            'cancelled',
            'return_requested',
            'returned'
        )
    ),
    payment_status VARCHAR(20) NOT NULL CHECK (
        payment_status IN ('paid', 'cod_pending', 'refund_pending', 'refunded')
    ),
    order_date TIMESTAMPTZ NOT NULL,
    estimated_delivery DATE,
    delivered_at TIMESTAMPTZ,
    return_window_days INTEGER NOT NULL DEFAULT 7,
    tracking_number VARCHAR(50),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_orders_customer_order_date
    ON orders (customer_id, order_date DESC);

CREATE TABLE IF NOT EXISTS complaints (
    id SERIAL PRIMARY KEY,
    ticket_id VARCHAR(20) UNIQUE NOT NULL,
    order_id VARCHAR(20) NOT NULL REFERENCES orders(order_id) ON DELETE RESTRICT,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT,
    issue_type VARCHAR(40) NOT NULL CHECK (
        issue_type IN ('damaged_item', 'wrong_item', 'missing_item', 'defective', 'other')
    ),
    description TEXT NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'open' CHECK (
        status IN ('open', 'in_review', 'resolved', 'closed')
    ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_complaints_customer_created_at
    ON complaints (customer_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_complaints_order_issue_type
    ON complaints (order_id, issue_type);

CREATE TABLE IF NOT EXISTS refunds (
    id SERIAL PRIMARY KEY,
    refund_id VARCHAR(20) UNIQUE NOT NULL,
    order_id VARCHAR(20) NOT NULL REFERENCES orders(order_id) ON DELETE RESTRICT,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT,
    amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
    status VARCHAR(30) NOT NULL CHECK (
        status IN ('pending', 'processing', 'completed', 'failed', 'escalated')
    ),
    initiated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expected_by DATE,
    is_escalated BOOLEAN NOT NULL DEFAULT FALSE,
    escalated_at TIMESTAMPTZ,
    escalation_reason TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_refunds_customer_order
    ON refunds (customer_id, order_id);
