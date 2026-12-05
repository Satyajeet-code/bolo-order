-- 0005: posting an order. The number it gets, the proof that it was read back, and when Tally took it.
-- The number is Tally's voucher number. It is given when the order is first sent, kept for every retry of that order
-- (a retry looks the number up in Tally first, so it cannot make a second order), and never given to another order.

-- Where the next number comes from, one counter per distribution. The first order is BO-1001.
ALTER TABLE distributors ADD COLUMN order_seq bigint NOT NULL DEFAULT 1000;

ALTER TABLE orders
    ADD COLUMN number             text,
    -- SHA-256 of the read-back sentence the salesman last heard for this draft. An order is posted only when the
    -- sentence of the order as it is now gives the same value, so what is posted is what was read back.
    ADD COLUMN readback_signature text,
    ADD COLUMN posted_at          timestamptz,
    ADD COLUMN tally_master_id    text;

-- A number belongs to one order of one distribution. (Tally keeps a used number forever, even after a cancel.)
CREATE UNIQUE INDEX uq_orders_number ON orders (distributor_id, number) WHERE number IS NOT NULL;
