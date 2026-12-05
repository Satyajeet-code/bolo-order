-- 0006: approvals. When an order does not fit the shop's credit limit, only the owner (the distribution's admin) can
-- let it through. The salesman's call asks; the owner decides on his own page; the model never decides.
-- An order waiting for the decision is 'pending_approval' (frozen: its items cannot change). Approved: it becomes
-- 'approved' and is posted to Tally. Rejected or expired: it goes back to 'draft' so the salesman can change it.

CREATE TABLE approvals (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    order_id       uuid        NOT NULL REFERENCES orders (id),
    requested_by   uuid        NOT NULL REFERENCES users (id),  -- the salesman whose call asked
    reason         text        NOT NULL CHECK (reason IN ('credit_limit')),
    status         text        NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    -- What the owner is shown, as it was when the order was held (the numbers the agent worked from).
    credit_limit   double precision NOT NULL,
    credit_used    double precision NOT NULL,   -- the shop's balance plus its pending orders in Tally
    order_total    double precision NOT NULL,
    decided_by     uuid        REFERENCES users (id),
    decided_at     timestamptz,
    expires_at     timestamptz NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    -- A decision has a decider and a time; an open or expired approval has neither.
    CHECK ((status IN ('approved', 'rejected')) = (decided_by IS NOT NULL AND decided_at IS NOT NULL))
);

-- An order has at most one open approval: asking again returns it instead of making a second.
CREATE UNIQUE INDEX uq_approvals_one_pending_per_order ON approvals (order_id) WHERE status = 'pending';

-- The owner's list: this distribution's open approvals, oldest first.
CREATE INDEX idx_approvals_pending ON approvals (distributor_id, created_at) WHERE status = 'pending';

CREATE TRIGGER trg_approvals_updated BEFORE UPDATE ON approvals FOR EACH ROW EXECUTE FUNCTION set_updated_at();
