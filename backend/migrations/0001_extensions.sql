-- Extensions the app needs.
-- pg_trgm: fuzzy shop and product name matching (similarity(), trigram indexes).
CREATE EXTENSION IF NOT EXISTS pg_trgm;
