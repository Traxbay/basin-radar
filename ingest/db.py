# ingest/db.py
import os
from functools import cache

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, make_url


@cache  # one connection pool per process, shared by REST and GraphQL
def engine_from_env() -> Engine:
    """Engine for DATABASE_URL (env or .env).

    .env holds a plain postgresql:// URL; tell SQLAlchemy to use psycopg 3, not psycopg2.
    """
    load_dotenv()
    url = make_url(os.environ["DATABASE_URL"]).set(drivername="postgresql+psycopg")
    # pre_ping: a warm Lambda can idle past the moment the server drops pooled connections
    return create_engine(url, pool_pre_ping=True)


@cache
def readonly_engine() -> Engine:
    """Same database as the radar_ro role, for LLM-written SQL.

    The role can only SELECT structured tables, and defaults to read-only transactions with a
    5 s timeout (infra/schema.sql). api/router.run_readonly also sets both per transaction.
    No startup `options`: connection poolers such as Neon's reject them.
    """
    url = engine_from_env().url.set(
        username="radar_ro", password=os.environ.get("READONLY_DB_PASSWORD", "radar_ro")
    )
    return create_engine(url, pool_pre_ping=True)
