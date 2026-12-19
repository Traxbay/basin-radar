CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;   -- fuzzy operator name matching

-- ---------- Entity resolution ----------
CREATE TABLE operators (
    id             BIGSERIAL PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    parent_id      BIGINT REFERENCES operators(id),
    aliases        TEXT[] NOT NULL DEFAULT '{}'
);
CREATE INDEX operators_alias_trgm ON operators USING gin (canonical_name gin_trgm_ops);

-- ---------- Wells & permits ----------
CREATE TABLE wells (
    api_number  TEXT PRIMARY KEY,           -- e.g. 33-053-01234-00-00
    state_code  TEXT NOT NULL,
    county_code TEXT NOT NULL,
    well_name   TEXT,
    operator_id BIGINT REFERENCES operators(id),
    spud_date   DATE,
    status      TEXT,
    field_name     TEXT,                    -- NDIC oil field, e.g. Sanish
    formation      TEXT,                    -- target: Bakken | Three Forks
    total_depth_ft INTEGER,                 -- measured depth along the wellbore (incl. lateral)
    tvd_ft         INTEGER,                 -- true vertical depth of the target zone
    latitude       NUMERIC(8,5),
    longitude      NUMERIC(8,5)
);
CREATE INDEX wells_county ON wells (state_code, county_code);

CREATE TABLE permits (
    id             BIGSERIAL PRIMARY KEY,
    permit_number  TEXT UNIQUE,                -- NDIC permit no.; makes reloads idempotent
    api_number     TEXT REFERENCES wells(api_number),
    operator_id    BIGINT REFERENCES operators(id),
    filed_date     DATE,
    approved_date  DATE,
    county         TEXT,
    source_url     TEXT
);

-- ---------- Production (units explicit in column names) ----------
CREATE TABLE production_monthly (
    api_number        TEXT NOT NULL REFERENCES wells(api_number),
    production_month  DATE NOT NULL,
    oil_bbl           NUMERIC(14,2),
    gas_mcf           NUMERIC(16,2),
    water_bbl         NUMERIC(14,2),
    days_on           INTEGER,
    PRIMARY KEY (api_number, production_month)
);
CREATE INDEX prod_month_idx ON production_monthly (production_month);

-- State/basin totals from the EIA API (not per well)
CREATE TABLE IF NOT EXISTS eia_crude_production_monthly (
    area_code        TEXT NOT NULL,             -- EIA duoarea, e.g. SND = North Dakota
    production_month DATE NOT NULL,
    oil_mbbl         NUMERIC(14,2) NOT NULL,    -- thousand barrels produced in the month
    PRIMARY KEY (area_code, production_month)
);

-- ---------- Documents & chunks ----------
CREATE TABLE documents (
    id           BIGSERIAL PRIMARY KEY,
    source       TEXT NOT NULL,             -- ndic | eia | viirs | rss
    doc_type     TEXT,                       -- regulation | permit | news | report
    title        TEXT,
    source_url   TEXT,
    published_at DATE,
    raw_text     TEXT,
    sha256       TEXT UNIQUE NOT NULL,       -- idempotent ingestion
    ingested_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE chunks (
    id          BIGSERIAL PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal     INTEGER NOT NULL,
    content     TEXT NOT NULL,
    token_count INTEGER,
    embedding   vector(768)
);
CREATE INDEX chunks_embedding_idx
    ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_document_idx ON chunks (document_id);
-- ---------- Chat history: earlier turns of each conversation, for follow-ups ----------
-- Not granted to radar_ro: model-written SQL must not read other people's conversations.
-- ponytail: no expiry; delete rows with old updated_at if the table grows
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    messages   JSONB NOT NULL,             -- api/history.py; never includes the system prompt
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- Read-only login for LLM-generated SQL (Phase 4) ----------
-- Model-written queries never run as the owner: this role can only SELECT the structured tables.
DO $$ BEGIN
    CREATE ROLE radar_ro LOGIN PASSWORD 'radar_ro';  -- local dev password; override in prod
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
GRANT SELECT ON operators, wells, permits, production_monthly, eia_crude_production_monthly
    TO radar_ro;
-- defaults for every radar_ro session, whatever the client or pooler does
ALTER ROLE radar_ro SET default_transaction_read_only = on;
ALTER ROLE radar_ro SET statement_timeout = '5s';
