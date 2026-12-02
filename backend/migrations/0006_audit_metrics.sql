-- 0006: audit log (append-only), latency metrics, reconciliation and the noise evaluation harness.

CREATE TABLE turn_metrics (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id    uuid        NOT NULL REFERENCES voice_sessions (id),
    turn_no       integer     NOT NULL CHECK (turn_no > 0),
    speech_end_at timestamptz,
    first_audio_at timestamptz,
    latency_ms    integer     NOT NULL CHECK (latency_ms >= 0),
    source        text        NOT NULL CHECK (source IN ('client', 'server', 'eval')),
    UNIQUE (session_id, turn_no, source)
);

-- Append-only: nothing is ever updated or deleted. A cancel is a new row.
CREATE TABLE audit_log (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at             timestamptz NOT NULL DEFAULT now(),
    distributor_id uuid,                                    -- no foreign keys on purpose: the log must outlive and never block anything
    actor          text        NOT NULL,                    -- user id, 'agent', 'system' or 'connector'
    kind           text        NOT NULL CHECK (kind IN ('turn', 'tool_call', 'tool_result', 'state_change', 'webhook')),
    session_id     uuid,
    order_id       uuid,
    data           jsonb       NOT NULL DEFAULT '{}',
    latency_ms     integer
);
CREATE INDEX idx_audit_log_order ON audit_log (order_id, at) WHERE order_id IS NOT NULL;
CREATE INDEX idx_audit_log_session ON audit_log (session_id, at) WHERE session_id IS NOT NULL;

CREATE FUNCTION audit_log_reject_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only (% is not allowed)', TG_OP USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER trg_audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW EXECUTE FUNCTION audit_log_reject_change();
CREATE TRIGGER trg_audit_log_no_truncate BEFORE TRUNCATE ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION audit_log_reject_change();

CREATE TABLE reconciliation_runs (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    at           timestamptz NOT NULL DEFAULT now(),
    our_posted   integer     NOT NULL,                      -- orders we believe are posted
    tally_found  integer     NOT NULL,                      -- matching vouchers found in Tally
    duplicates   integer     NOT NULL DEFAULT 0,            -- the dashboard shows this and it must stay 0
    unreconciled integer     NOT NULL DEFAULT 0,
    details      jsonb       NOT NULL DEFAULT '{}'
);

CREATE TABLE eval_runs (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    model       text,
    notes       text,
    summary     jsonb       NOT NULL DEFAULT '{}'           -- p50 / p90 per SNR level
);

CREATE TABLE eval_results (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id            uuid        NOT NULL REFERENCES eval_runs (id) ON DELETE CASCADE,
    clip_id           text        NOT NULL,
    snr_db            numeric(5, 1),                        -- NULL = clean audio
    capture_ms        integer,
    turn_latencies_ms integer[]   NOT NULL DEFAULT '{}',
    correct_shop      boolean,
    correct_skus      boolean,
    correct_qty       boolean,
    outcome           text        NOT NULL CHECK (outcome IN ('posted', 'held', 'failed', 'wrong_order', 'timeout'))
);
CREATE INDEX idx_eval_results_run ON eval_results (run_id, snr_db);
