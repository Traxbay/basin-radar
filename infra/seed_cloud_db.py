# infra/seed_cloud_db.py
"""Create and load the cloud database (Neon) for the hosted radar.

    python -m infra.seed_cloud_db

Reads NEON_DATABASE_URL from .env and needs AWS credentials for Bedrock (profile
basin-radar). Safe to re-run: the schema is created only once, loaders upsert, and
documents are stored idempotently by sha256.

- schema: infra/schema.sql with the embedding column sized for Bedrock Titan (1024)
- radar_ro: the read-only role for LLM-written SQL is created with a random password,
  saved to .env as NEON_READONLY_DB_PASSWORD (never printed)
- wells, production, permits: data/sample CSVs through the normal loaders
- EIA statewide figures and regulation text: copied from the local database; the text is
  re-chunked and re-embedded with Titan, since local vectors are 768-d nomic ones
"""

import os
import secrets
from pathlib import Path

from dotenv import dotenv_values, set_key

ENV = Path(".env")
settings = dotenv_values(ENV)
LOCAL_URL = settings["DATABASE_URL"]
# Everything below talks to the cloud database through the normal code paths.
os.environ["DATABASE_URL"] = settings["NEON_DATABASE_URL"]
os.environ["AI_PROVIDER"] = "bedrock"
os.environ.setdefault("AWS_PROFILE", "basin-radar")

from sqlalchemy import create_engine, make_url, text  # noqa: E402

from ingest import ai, ndic  # noqa: E402
from ingest.db import engine_from_env  # noqa: E402
from workers.enrich import store  # noqa: E402

SAMPLE = Path("data/sample")


def readonly_password() -> str:
    """radar_ro's cloud password: random, saved to .env, never printed.

    The schema's local-dev password 'radar_ro' must never reach an internet-facing database
    (Neon rejects it anyway as insecure).
    """
    # Its own name: READONLY_DB_PASSWORD is what the app reads, and locally that must stay the
    # local database's password. The deployment maps this value onto it in the cloud.
    password = settings.get("NEON_READONLY_DB_PASSWORD")
    if not password:
        # token_urlsafe is [A-Za-z0-9_-] (safe inside a SQL literal); the suffix guarantees
        # the upper/lower/digit/special mix that Neon's password check asks for
        password = secrets.token_urlsafe(24) + "-Rr7"
        set_key(ENV, "NEON_READONLY_DB_PASSWORD", password)
    os.environ["READONLY_DB_PASSWORD"] = password  # this process talks to Neon only
    return password


# keep in step with infra/schema.sql
CHAT_SESSIONS_DDL = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    messages   JSONB NOT NULL,             -- api/history.py; never includes the system prompt
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def create_schema(engine, password: str) -> None:
    with engine.begin() as c:
        if c.execute(text("SELECT to_regclass('public.chunks')")).scalar():
            c.exec_driver_sql(f"ALTER ROLE radar_ro PASSWORD '{password}'")
            c.exec_driver_sql("ALTER ROLE radar_ro SET default_transaction_read_only = on")
            c.exec_driver_sql("ALTER ROLE radar_ro SET statement_timeout = '5s'")
            # added after the first deploy: a plain rerun of this script brings it in
            c.exec_driver_sql(CHAT_SESSIONS_DDL)
            print(
                "schema: already present; radar_ro password, read-only defaults and "
                "chat_sessions refreshed"
            )
            return
        sql = Path("infra/schema.sql").read_text(encoding="utf-8")
        sql = sql.replace("vector(768)", f"vector({ai.EMBED_DIM})")
        sql = sql.replace("PASSWORD 'radar_ro'", f"PASSWORD '{password}'")
        c.exec_driver_sql(sql)
    print(f"schema: created (embedding vector({ai.EMBED_DIM}), radar_ro with random password)")


def load_structured(engine) -> None:
    print("wells:", ndic.load(SAMPLE / "wells.csv", engine))
    print("production rows:", ndic.load_production(SAMPLE / "production_monthly.csv", engine))
    print("permits:", ndic.load_permits(SAMPLE / "permits.csv", engine))
    local = create_engine(make_url(LOCAL_URL).set(drivername="postgresql+psycopg"))
    with local.connect() as src:
        rows = (
            src.execute(
                text(
                    "SELECT area_code, production_month, oil_mbbl FROM eia_crude_production_monthly"
                )
            )
            .mappings()
            .all()
        )
    with engine.begin() as c:
        c.execute(
            text("""
            INSERT INTO eia_crude_production_monthly (area_code, production_month, oil_mbbl)
            VALUES (:area_code, :production_month, :oil_mbbl)
            ON CONFLICT (area_code, production_month) DO UPDATE SET oil_mbbl = EXCLUDED.oil_mbbl
        """),
            [dict(r) for r in rows],
        )
    print("EIA months:", len(rows))


def load_documents(engine) -> None:
    local = create_engine(make_url(LOCAL_URL).set(drivername="postgresql+psycopg"))
    with local.connect() as src:
        docs = (
            src.execute(
                text("""
            SELECT source, doc_type, title, source_url, raw_text AS text, sha256
            FROM documents ORDER BY id
        """)
            )
            .mappings()
            .all()
        )
    for doc in docs:
        doc_id, created = store(engine, dict(doc))  # chunks + Titan embeddings
        print(f"document {doc['title']!r}: {'stored' if created else 'already present'}")


if __name__ == "__main__":
    engine = engine_from_env()
    print("cloud database:", engine.url.host)
    create_schema(engine, readonly_password())
    load_structured(engine)
    load_documents(engine)
    with engine.connect() as c:
        counts = c.execute(
            text("""
            SELECT (SELECT count(*) FROM wells), (SELECT count(*) FROM production_monthly),
                   (SELECT count(*) FROM permits), (SELECT count(*) FROM documents),
                   (SELECT count(*) FROM chunks)
        """)
        ).one()
    print("wells | production | permits | documents | chunks:", counts)
