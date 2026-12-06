-- 0012: nicknames for shops and products. A distributor says "parle" for "Parle-G Carton" or "sharma ji" for
-- "Sharma General Store"; the nickname is stored here, the real name stays in Tally (nothing of Tally is copied).
--
-- When a salesman says a name, pg_trgm finds the nicknames that resemble it (alias_key has a trigram index) and
-- RapidFuzz scores them together with the Tally names (utils/matching.py). `target` is Tally's exact name: if the shop
-- or product is later removed from Tally the nickname simply finds nothing, and the admin can delete it.

CREATE TABLE name_aliases (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    distributor_id  uuid        NOT NULL REFERENCES distributors (id),
    kind            text        NOT NULL CHECK (kind IN ('shop', 'product')),
    alias           text        NOT NULL CHECK (length(alias) BETWEEN 1 AND 100),  -- as the admin typed it
    alias_key       text        NOT NULL CHECK (alias_key <> ''),  -- normalised (utils/matching.normalise), what is searched
    target          text        NOT NULL,  -- the exact Tally name
    created_at      timestamptz NOT NULL DEFAULT now(),
    -- one meaning for a nickname: "parle" cannot point at two products
    UNIQUE (distributor_id, kind, alias_key)
);

CREATE INDEX idx_name_aliases_trgm ON name_aliases USING gin (alias_key gin_trgm_ops);
