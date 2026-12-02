-- 0002: tenants (distributors), people (users) and the Windows connector devices.
-- Conventions: ids are uuid; money is integer paise; times are timestamptz.

-- Keeps updated_at current. Attached to every table that has the column.
CREATE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TABLE distributors (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name               text        NOT NULL,
    tally_company_name text        NOT NULL,
    order_seq          bigint      NOT NULL DEFAULT 1042,   -- last used order number; next order is BO-1043
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_distributors_updated BEFORE UPDATE ON distributors FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE users (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    name           text        NOT NULL,
    role           text        NOT NULL CHECK (role IN ('salesman', 'owner', 'approver', 'clerk', 'admin')),
    phone          text        NOT NULL,                    -- E.164, e.g. +919876543210
    pin_hash       text,                                    -- never the PIN itself
    active         boolean     NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (distributor_id, phone)
);
CREATE TRIGGER trg_users_updated BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- One row per Bolo Connector installed on the Windows PC that runs TallyPrime.
CREATE TABLE connector_devices (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    name           text        NOT NULL,
    key_hash       text        NOT NULL UNIQUE,             -- hash of the device key, never the key
    tally_version  text,
    last_seen_at   timestamptz,
    revoked_at     timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_connector_devices_distributor ON connector_devices (distributor_id);
