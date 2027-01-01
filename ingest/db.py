# ingest/db.py
import os
from functools import cache

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.exc import ProgrammingError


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


# Schema changes made after infra/schema.sql, in order. Each runs once per database, recorded in
# schema_migrations: the API applies pending ones at startup, so a deploy can't run code ahead of
# its tables, and `python -m ingest.db` applies them by hand. Append; never edit or reorder one
# that has shipped. Make each work where the change was already made by hand (IF NOT EXISTS):
# on Neon, 001 finds chat_sessions already created in the console.
MIGRATIONS = [
    (
        "001_chat_sessions",
        """
        -- earlier turns of each conversation, for follow-ups (api/history.py); never the system
        -- prompt. Not granted to radar_ro: model-written SQL must not read conversations.
        CREATE TABLE IF NOT EXISTS chat_sessions (
            session_id TEXT PRIMARY KEY,
            messages   JSONB NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    ),
    (
        "002_traces",
        """
        -- one row per /ask: every model and tool call behind the answer (ingest/trace.py).
        -- Holds people's questions: not granted to radar_ro.
        CREATE TABLE IF NOT EXISTS traces (
            id         TEXT PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            session_id TEXT,
            question   TEXT NOT NULL,
            route      TEXT,                -- NULL: failed before it was routed
            answered   BOOLEAN,
            answer     TEXT,
            error      TEXT,                -- NULL unless the request failed
            latency_ms INTEGER NOT NULL,
            cost_usd   DOUBLE PRECISION NOT NULL,  -- model calls only, estimated from tokens
            steps      JSONB NOT NULL,
            feedback   SMALLINT CHECK (feedback IN (-1, 1))  -- thumbs down / up on the page
        )
        """,
    ),
    (
        "003_api_keys",
        """
        -- API keys (api/keys.py): each caller's own daily quota for /ask and the MCP tools. Only
        -- a key's SHA-256 is kept; the key itself is shown once, when it is made. Neither table
        -- is granted to radar_ro.
        CREATE TABLE IF NOT EXISTS api_keys (
            name       TEXT PRIMARY KEY,
            key_sha256 TEXT NOT NULL UNIQUE,
            per_day    INTEGER NOT NULL CHECK (per_day > 0),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            revoked_at TIMESTAMPTZ
        );
        -- requests per caller per UTC day: a key's name, or 'anonymous' for callers without one
        CREATE TABLE IF NOT EXISTS api_usage (
            caller   TEXT NOT NULL,
            day      DATE NOT NULL,
            requests INTEGER NOT NULL,
            PRIMARY KEY (caller, day)
        )
        """,
    ),
]
MIGRATION_LOCK = 4_207_119  # any fixed number: the advisory-lock key that serializes migrate()


def migrate(engine: Engine) -> list[str]:
    """Apply pending MIGRATIONS in one transaction; return the versions applied.

    Safe to run from several processes at once (a deploy can cold-start several Lambdas): the
    lock makes the others wait, and they then find nothing pending.
    ponytail: one transaction for all; a change that can't run inside one (CREATE INDEX
    CONCURRENTLY on a big table) will need its own step.
    """
    with engine.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
        c.execute(
            text("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version    TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        )
        done = set(c.execute(text("SELECT version FROM schema_migrations")).scalars())
        pending = [(version, sql) for version, sql in MIGRATIONS if version not in done]
        for version, sql in pending:
            c.exec_driver_sql(sql)
            c.execute(text("INSERT INTO schema_migrations (version) VALUES (:v)"), {"v": version})
    return [version for version, _ in pending]


def pending_migrations(engine: Engine) -> list[str]:
    """Versions in MIGRATIONS this database hasn't applied yet (for /readyz)."""
    try:
        with engine.connect() as c:
            done = set(c.execute(text("SELECT version FROM schema_migrations")).scalars())
    except ProgrammingError:  # no schema_migrations table: nothing applied yet
        done = set()
    return [version for version, _ in MIGRATIONS if version not in done]


if __name__ == "__main__":
    print("migrations applied:", ", ".join(migrate(engine_from_env())) or "none pending")
