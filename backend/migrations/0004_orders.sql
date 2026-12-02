-- 0004: voice sessions, orders, order lines and owner approvals.

-- One row per voice call. Named voice_sessions so it never clashes with ADK's own "sessions" table.
CREATE TABLE voice_sessions (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id   uuid        NOT NULL REFERENCES distributors (id),
    salesman_id      uuid        NOT NULL REFERENCES users (id),
    started_at       timestamptz NOT NULL DEFAULT now(),
    ended_at         timestamptz,
    capture_ms       integer     CHECK (capture_ms >= 0),   -- first word -> "posted" / "held for approval"; approval wait excluded
    approval_wait_ms integer     CHECK (approval_wait_ms >= 0),
    turns            integer     NOT NULL DEFAULT 0,
    tokens_in        bigint      NOT NULL DEFAULT 0,
    tokens_out       bigint      NOT NULL DEFAULT 0,
    cost_paise       bigint      NOT NULL DEFAULT 0
);
CREATE INDEX idx_voice_sessions_salesman ON voice_sessions (salesman_id, started_at DESC);

CREATE TABLE orders (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id  uuid        NOT NULL REFERENCES distributors (id),
    number          text,                                   -- BO-1043: given when the order is validated; also the Tally voucher number
    shop_id         uuid        NOT NULL REFERENCES shops (id),
    salesman_id     uuid        NOT NULL REFERENCES users (id),
    status          text        NOT NULL DEFAULT 'draft' CHECK (status IN (
                        'draft', 'validated', 'pending_approval', 'approved', 'posting',
                        'posted', 'failed', 'rejected', 'expired', 'cancelled')),
    idempotency_key uuid        NOT NULL,                   -- UUIDv7 made once per draft
    total_paise     bigint      NOT NULL DEFAULT 0 CHECK (total_paise >= 0),
    session_id      uuid        REFERENCES voice_sessions (id),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    posted_at       timestamptz,
    CONSTRAINT uq_orders_idempotency_key UNIQUE (idempotency_key),
    CONSTRAINT uq_orders_number UNIQUE (distributor_id, number)
);
CREATE INDEX idx_orders_shop_created ON orders (shop_id, created_at DESC);   -- the "same shop in the last 30 minutes" check
CREATE INDEX idx_orders_status ON orders (distributor_id, status);
CREATE TRIGGER trg_orders_updated BEFORE UPDATE ON orders FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE order_lines (
    order_id          uuid        NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    line_no           integer     NOT NULL CHECK (line_no > 0),
    product_id        uuid        NOT NULL REFERENCES products (id),
    packets           integer     NOT NULL CHECK (packets > 0),
    unit_price_paise  bigint      NOT NULL CHECK (unit_price_paise >= 0),
    line_total_paise  bigint      NOT NULL CHECK (line_total_paise = packets * unit_price_paise),
    is_substitute_for uuid        REFERENCES products (id),
    PRIMARY KEY (order_id, line_no)
);
CREATE INDEX idx_order_lines_product ON order_lines (product_id);

CREATE TABLE approvals (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    order_id       uuid        NOT NULL REFERENCES orders (id),
    reason         text        NOT NULL CHECK (reason IN ('credit_limit', 'price_override')),
    assignee_id    uuid        REFERENCES users (id),
    status         text        NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    decided_by     uuid        REFERENCES users (id),
    decided_at     timestamptz,
    note           text,
    expires_at     timestamptz NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    CHECK (status IN ('pending', 'expired') OR (decided_at IS NOT NULL AND decided_by IS NOT NULL))
);
-- An order can wait on one open approval per reason, never two.
CREATE UNIQUE INDEX uq_approvals_open ON approvals (order_id, reason) WHERE status = 'pending';
CREATE INDEX idx_approvals_inbox ON approvals (assignee_id, status, expires_at);
