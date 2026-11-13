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
    return create_engine(url)


@cache
def readonly_engine() -> Engine:
    """Same database as the radar_ro role, for LLM-written SQL.

    Three layers: the role can only SELECT structured tables; every transaction is read-only;
    and a 5 s statement timeout stops runaway queries.
    """
    url = engine_from_env().url.set(
        username="radar_ro", password=os.environ.get("READONLY_DB_PASSWORD", "radar_ro")
    )
    options = "-c default_transaction_read_only=on -c statement_timeout=5000"
    return create_engine(url, connect_args={"options": options})
