-- 0011: reconciliation runs. A run compares the orders we posted with the Sales Orders that Tally really holds and
-- records what it found: above all whether one order was committed to Tally more than once (duplicate_commits must be 0).
-- Nothing is deleted: every run stays, so the dashboard can say "0 duplicates in N checks".
--
-- The counts are columns (the dashboard reads them); `report` keeps the whole answer, which holds only order numbers
-- and states (BO-1001, 'posted', 'live'): never a shop, a product or an amount.

CREATE TABLE reconciliation_runs (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id    uuid        NOT NULL REFERENCES distributors (id),
    checked_at        timestamptz NOT NULL DEFAULT now(),
    ok                boolean     NOT NULL,
    duplicate_commits int         NOT NULL CHECK (duplicate_commits >= 0),
    tally_orders      int         NOT NULL CHECK (tally_orders >= 0),  -- Sales Orders of ours (BO-...) found in Tally
    our_orders        int         NOT NULL CHECK (our_orders >= 0),    -- orders of the distribution that have a number
    report            jsonb       NOT NULL
);

CREATE INDEX idx_reconciliation_runs_recent ON reconciliation_runs (distributor_id, checked_at DESC);
