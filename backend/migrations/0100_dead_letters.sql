-- 0100: dead letters. An outbox job that failed for good (a permanent error, or the last attempt failed) is parked
-- here so an admin can see it, get alerted about it, and send it again. Nothing is ever deleted: a retry only sets
-- retried_at / retried_by.
-- Developer B's number range is 0100-0199.
--
-- outbox_id has no foreign key yet: the outbox table is not in the migrations at the moment. When A adds it, add the
-- constraint in a NEW migration, never by editing this one:
--     ALTER TABLE dead_letters ADD CONSTRAINT fk_dead_letters_outbox FOREIGN KEY (outbox_id) REFERENCES outbox (id);

CREATE TABLE IF NOT EXISTS dead_letters (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    outbox_id      uuid        NOT NULL UNIQUE,   -- one dead letter per outbox job
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    order_id       uuid        NOT NULL REFERENCES orders (id),
    target         text        NOT NULL,          -- 'tally' | 'whatsapp'
    action         text        NOT NULL,          -- 'create' | 'cancel' | 'confirm'
    attempts       int         NOT NULL,
    final_error    text        NOT NULL,          -- short, cut to 500 characters by the service
    moved_at       timestamptz NOT NULL DEFAULT now(),
    alerted_at     timestamptz,                   -- when the DEAD_LETTER alert line was written
    retried_at     timestamptz,
    retried_by     uuid REFERENCES users (id)
);

-- The ops page lists a distribution's dead letters, newest first.
CREATE INDEX IF NOT EXISTS idx_dead_letters_distributor_moved ON dead_letters (distributor_id, moved_at DESC);
