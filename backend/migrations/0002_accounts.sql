-- 0002: accounts. A distribution (the business), its people (one admin who registered it, and the salesmen the
-- admin adds) and the login sessions of the browser.
-- Conventions: ids are uuid; times are timestamptz.
-- This replaces the earlier 0002-0009 files (orders, shops, outbox and so on), which came back out until the voice
-- call works: start from an empty database.

-- Keeps updated_at current. Attached to every table that has the column.
CREATE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TABLE distributors (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name       text        NOT NULL CHECK (length(btrim(name)) > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_distributors_updated BEFORE UPDATE ON distributors FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE users (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    email          text        NOT NULL CHECK (email = lower(btrim(email)) AND length(email) > 3),
    password_hash  text        NOT NULL,                    -- Argon2id, never the password itself
    role           text        NOT NULL CHECK (role IN ('admin', 'salesman')),
    active         boolean     NOT NULL DEFAULT true,       -- false: cannot log in
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);
-- One login per email address across all distributions: people log in with the email alone.
CREATE UNIQUE INDEX uq_users_email ON users (email);
CREATE INDEX idx_users_distributor ON users (distributor_id, role);
CREATE TRIGGER trg_users_updated BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- A distribution has exactly one admin for now (the person who registered it).
CREATE UNIQUE INDEX uq_users_one_admin_per_distributor ON users (distributor_id) WHERE role = 'admin';

-- One row per logged-in browser. The cookie holds a random token; only its SHA-256 hash is stored here, so a copy
-- of this table cannot be used to log in. Deleting a row logs that browser out.
CREATE TABLE auth_sessions (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id    uuid        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    token_hash text        NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_auth_sessions_user ON auth_sessions (user_id);
CREATE INDEX idx_auth_sessions_expires ON auth_sessions (expires_at);
