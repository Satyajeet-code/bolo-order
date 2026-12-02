-- 0003: master data imported from Tally (shops = party ledgers, products = stock items), their spoken-name
-- aliases (matched with pg_trgm + RapidFuzz), schemes, and the last live Tally reads.

CREATE TABLE shops (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id     uuid        NOT NULL REFERENCES distributors (id),
    tally_ledger_name  text        NOT NULL,
    display_name       text        NOT NULL,
    area               text,
    credit_limit_paise bigint      NOT NULL DEFAULT 0 CHECK (credit_limit_paise >= 0),
    whatsapp_e164      text,                                -- the retailer's number
    whatsapp_opt_in_at timestamptz,                         -- set only when the retailer agreed to messages
    opt_in_source      text,
    active             boolean     NOT NULL DEFAULT true,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (distributor_id, tally_ledger_name)
);
CREATE TRIGGER trg_shops_updated BEFORE UPDATE ON shops FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE shop_aliases (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    shop_id        uuid        NOT NULL REFERENCES shops (id) ON DELETE CASCADE,
    alias          text        NOT NULL,                    -- stored normalised (lower case, no punctuation) by the code
    script         text        NOT NULL DEFAULT 'latin' CHECK (script IN ('latin', 'devanagari')),
    language       text        NOT NULL DEFAULT 'hinglish',
    source         text        NOT NULL DEFAULT 'import' CHECK (source IN ('import', 'manual', 'learned')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (shop_id, alias)
);
CREATE INDEX idx_shop_aliases_trgm ON shop_aliases USING gin (alias gin_trgm_ops);
CREATE INDEX idx_shop_aliases_distributor ON shop_aliases (distributor_id);

CREATE TABLE products (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id        uuid        NOT NULL REFERENCES distributors (id),
    tally_stock_item_name text        NOT NULL,             -- one Tally stock item = one SKU = one sellable pack
    brand                 text,
    pack_size_value       numeric(12, 3) CHECK (pack_size_value > 0),
    pack_size_unit        text        CHECK (pack_size_unit IN ('g', 'kg', 'ml', 'l', 'pcs')),
    units_per_case        integer     CHECK (units_per_case > 0),
    price_paise           bigint      NOT NULL CHECK (price_paise >= 0),
    gst_rate_bp           integer     NOT NULL DEFAULT 0 CHECK (gst_rate_bp BETWEEN 0 AND 10000),  -- 1800 = 18%
    substitute_group      text,                             -- products in one group may replace each other
    active                boolean     NOT NULL DEFAULT true,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (distributor_id, tally_stock_item_name)
);
CREATE INDEX idx_products_substitute ON products (distributor_id, substitute_group) WHERE substitute_group IS NOT NULL;
CREATE TRIGGER trg_products_updated BEFORE UPDATE ON products FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE product_aliases (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    product_id     uuid        NOT NULL REFERENCES products (id) ON DELETE CASCADE,
    alias          text        NOT NULL,
    script         text        NOT NULL DEFAULT 'latin' CHECK (script IN ('latin', 'devanagari')),
    language       text        NOT NULL DEFAULT 'hinglish',
    source         text        NOT NULL DEFAULT 'import' CHECK (source IN ('import', 'manual', 'learned')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (product_id, alias)
);
CREATE INDEX idx_product_aliases_trgm ON product_aliases USING gin (alias gin_trgm_ops);
CREATE INDEX idx_product_aliases_distributor ON product_aliases (distributor_id);

-- P1: a scheme belongs to one product or to a substitute group.
CREATE TABLE schemes (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id   uuid        NOT NULL REFERENCES distributors (id),
    product_id       uuid        REFERENCES products (id),
    substitute_group text,
    min_qty          integer     NOT NULL CHECK (min_qty > 0),
    rule             jsonb       NOT NULL,                  -- e.g. {"type": "free_packets", "free": 1}
    valid_from       date        NOT NULL,
    valid_to         date        NOT NULL,
    active           boolean     NOT NULL DEFAULT true,
    created_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((product_id IS NOT NULL) <> (substitute_group IS NOT NULL)),
    CHECK (valid_to >= valid_from)
);
CREATE INDEX idx_schemes_lookup ON schemes (distributor_id, product_id, valid_from, valid_to);

-- The last live read from Tally. Used only as a marked-stale fallback when Tally cannot be reached.
CREATE TABLE tally_snapshots (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    distributor_id uuid        NOT NULL REFERENCES distributors (id),
    kind           text        NOT NULL CHECK (kind IN ('stock', 'outstanding', 'pending_so')),
    key            text        NOT NULL,                    -- stock item name or ledger name
    value          jsonb       NOT NULL,
    taken_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (distributor_id, kind, key)
);
