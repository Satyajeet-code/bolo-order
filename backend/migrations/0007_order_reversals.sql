-- 0007: cancelling a posted order. Tally blanks a cancelled order (shop, products and amounts are gone), so our own
-- database keeps the whole order and writes one reversal record. Nothing is deleted: the order's status becomes
-- 'reversed' (the value already allowed by 0003) and its lines stay as they were.

-- SHA-256 of the cancel question the salesman last heard for this order, tied to the voice call that asked it. An
-- order is cancelled only when the question of this call, for this order, was asked: the order that is cancelled is
-- the one he heard named.
ALTER TABLE orders ADD COLUMN cancel_signature text;

CREATE TABLE order_reversals (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    -- One reversal per order: a second cancel of the same order finds this one instead of making another.
    order_id       uuid        NOT NULL UNIQUE REFERENCES orders (id),
    cancelled_by   uuid        NOT NULL REFERENCES users (id),  -- the salesman whose call cancelled it
    number         text        NOT NULL,                        -- the order's number (BO-1001), kept here for the record
    -- Why, in the salesman's words, as the agent passed it on (at most 200 characters). Order content: never logged.
    reason         text        NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_order_reversals_distributor ON order_reversals (distributor_id, created_at DESC);
