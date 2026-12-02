-- 0005: the outbox (work to do outside our database) and the record of what Tally has accepted.

CREATE TABLE outbox (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id  uuid        NOT NULL REFERENCES distributors (id),
    order_id        uuid        NOT NULL REFERENCES orders (id),
    target          text        NOT NULL CHECK (target IN ('tally', 'whatsapp')),
    action          text        NOT NULL CHECK (action IN ('create', 'cancel', 'confirm')),
    payload         jsonb       NOT NULL DEFAULT '{}',
    status          text        NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed', 'dead')),
    attempts        integer     NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    last_error      text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    done_at         timestamptz,
    -- Zero duplicate commits: one outbox row per order, target and action, ever.
    CONSTRAINT uq_outbox_order_target_action UNIQUE (order_id, target, action)
);
CREATE INDEX idx_outbox_due ON outbox (next_attempt_at) WHERE status IN ('pending', 'failed');
CREATE TRIGGER trg_outbox_updated BEFORE UPDATE ON outbox FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Written when Tally (or another target) has accepted the order. One row per order and target, ever.
CREATE TABLE erp_commits (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    order_id       uuid        NOT NULL REFERENCES orders (id),
    target         text        NOT NULL CHECK (target IN ('tally', 'whatsapp')),
    external_id    text        NOT NULL,                    -- Tally voucher number / master id
    committed_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_erp_commits_order_target UNIQUE (order_id, target),
    CONSTRAINT uq_erp_commits_external UNIQUE (distributor_id, target, external_id)
);
