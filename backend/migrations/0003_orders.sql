-- 0003: orders. The draft a salesman builds during one voice call, and (later) what is posted to Tally.
-- Conventions: ids are uuid; times are timestamptz; money is a float (rupees and paise), added with the order lines.
-- The shop is kept by its Tally ledger name: shops and products are read live from Tally, never copied here.

CREATE TABLE orders (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id  uuid        NOT NULL REFERENCES distributors (id),
    salesman_id     uuid        NOT NULL REFERENCES users (id),
    -- The voice call that is building this order (the session_id of VoiceSessionService).
    session_id      uuid        NOT NULL,
    shop_name       text        NOT NULL CHECK (length(btrim(shop_name)) > 0),  -- the Tally customer ledger, exact
    status          text        NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'validated', 'pending_approval', 'approved', 'posting', 'posted',
                                      'failed', 'reversed')),
    -- One key per draft (a UUIDv7). The posting of the order is sent with it, so repeating the post is safe.
    idempotency_key uuid        NOT NULL UNIQUE,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- A voice call has at most one open draft: start_order called again in the same call finds it instead of making a second.
CREATE UNIQUE INDEX uq_orders_one_draft_per_session ON orders (session_id) WHERE status = 'draft';

-- Looks for another order of the same shop that is still alive (the duplicate warning of start_order).
CREATE INDEX idx_orders_shop_recent ON orders (distributor_id, lower(shop_name), created_at DESC);

CREATE TRIGGER trg_orders_updated BEFORE UPDATE ON orders FOR EACH ROW EXECUTE FUNCTION set_updated_at();
