-- 0010: the outbox. One row per job that must happen after an order is saved (today: the WhatsApp confirmation to the
-- retailer). The row is written in the same transaction as the order change, so a saved order always has its job and
-- a job never exists for an order that was not saved. A worker then runs the jobs with retries (services/outbox).
--
-- UNIQUE (order_id, target, action): an order has one job of each kind, so writing it twice is harmless.
-- attempts counts the tries already made, the current one included. A job that was claimed and never finished (the
-- process died) keeps status 'in_progress' with its claimed_at, and is taken again once the lease has run out.
-- Nothing is deleted: a finished job stays as 'done', a failed one as 'dead' (and is parked in dead_letters).
--
-- dead_letters.outbox_id and whatsapp_messages.outbox_id (migrations 0100 and 0101) have no foreign key to this table
-- yet. Adding them needs Developer B's database tests to create an outbox row first, so it is a separate step.

CREATE TABLE outbox (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id  uuid        NOT NULL REFERENCES distributors (id),
    order_id        uuid        NOT NULL REFERENCES orders (id),
    target          text        NOT NULL CHECK (target IN ('tally', 'whatsapp')),
    action          text        NOT NULL CHECK (action IN ('create', 'cancel', 'confirm')),
    payload         jsonb       NOT NULL DEFAULT '{}'::jsonb,   -- may hold a phone number: never logged
    status          text        NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'in_progress', 'done', 'dead')),
    attempts        int         NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts    int         NOT NULL DEFAULT 8 CHECK (max_attempts >= 1),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),         -- a pending job is not run before this time
    claimed_at      timestamptz,                                -- when the current attempt started
    last_error      text,                                       -- a short code of the last failure
    external_id     text,                                       -- e.g. the WhatsApp message id once it was sent
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (order_id, target, action)
);

-- The worker looks for jobs that are due.
CREATE INDEX idx_outbox_due ON outbox (next_attempt_at) WHERE status IN ('pending', 'in_progress');

CREATE TRIGGER trg_outbox_updated BEFORE UPDATE ON outbox FOR EACH ROW EXECUTE FUNCTION set_updated_at();
