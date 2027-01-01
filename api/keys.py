"""API keys: each caller gets its own daily quota for /ask and the MCP tools (api/mcp.py).

    python -m api.keys create NAME [--per-day N]   # prints the new key, once
    python -m api.keys list                        # every key, with today's requests
    python -m api.keys revoke NAME
    python -m api.keys --cloud ...                 # the same on the live site (NEON_* in .env)

A request with `Authorization: Bearer <key>` counts against that key's quota, and its
conversations are its own (api/main.py). One without a key counts against the quota that every
caller without one shares, the web page included. A key that isn't valid gets 401, never the
shared quota. Only each key's SHA-256 is stored. API Gateway's throttle for the whole site
(infra/terraform) stays in front, as the backstop for bursts.
"""

import argparse
import hashlib
import os
import re
import secrets
import sys
from datetime import UTC, datetime, time, timedelta

from fastapi import HTTPException
from sqlalchemy import Connection, Engine, text

ANONYMOUS = "anonymous"  # the caller name for requests without a key
# At about $0.60 per 1,000 answers, callers without a key spend at most about $0.30 a day,
# well inside the $10 monthly budget (infra/terraform).
# ponytail: one pool for all of them; give each IP address its own share if one hogs it
ANONYMOUS_PER_DAY = 500
TODAY = "(now() AT TIME ZONE 'UTC')::date"


def sha256(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def caller(c: Connection, authorization: str | None) -> tuple[str, int]:
    """(name, requests a day) of whoever sent the request: 401 for a key that isn't valid."""
    if not authorization:
        return ANONYMOUS, ANONYMOUS_PER_DAY
    scheme, _, key = authorization.partition(" ")
    found = c.execute(
        text("SELECT name, per_day FROM api_keys WHERE key_sha256 = :d AND revoked_at IS NULL"),
        {"d": sha256(key.strip())},
    ).first()
    if scheme.lower() != "bearer" or found is None:
        raise HTTPException(
            401, "invalid or revoked API key", headers={"WWW-Authenticate": "Bearer"}
        )
    return found.name, found.per_day


def charge(engine: Engine, authorization: str | None) -> str:
    """Count one request against its caller's quota for today (UTC) and return the caller's
    name: 401 for a key that isn't valid, 429 once the day's quota is used up."""
    with engine.begin() as c:
        name, per_day = caller(c, authorization)
        used = c.execute(
            text(f"""
                INSERT INTO api_usage (caller, day, requests) VALUES (:name, {TODAY}, 1)
                ON CONFLICT (caller, day) DO UPDATE SET requests = api_usage.requests + 1
                RETURNING requests
            """),
            {"name": name},
        ).scalar_one()
    if used > per_day:
        now = datetime.now(UTC)
        midnight = datetime.combine(now.date() + timedelta(days=1), time(), UTC)
        whose = "This API key's" if name != ANONYMOUS else "The shared no-key"
        raise HTTPException(
            429,
            f"{whose} limit of {per_day} requests a day is used up; it resets at 00:00 UTC.",
            headers={"Retry-After": str(int((midnight - now).total_seconds()) + 1)},
        )
    return name


def create(engine: Engine, name: str, per_day: int) -> str:
    """Store a new key's hash and return the key: the only time anyone sees it."""
    key = "br_" + secrets.token_urlsafe(24)
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO api_keys (name, key_sha256, per_day) VALUES (:n, :d, :per_day)"),
            {"n": name, "d": sha256(key), "per_day": per_day},
        )
    return key


def revoke(engine: Engine, name: str) -> bool:
    """Stop a key working from now on; False if no working key has that name."""
    with engine.begin() as c:
        return bool(
            c.execute(
                text("""
                    UPDATE api_keys SET revoked_at = now() WHERE name = :n AND revoked_at IS NULL
                """),
                {"n": name},
            ).rowcount
        )


def main() -> None:
    from ingest.db import engine_from_env, migrate

    ap = argparse.ArgumentParser(description="Basin Radar API keys, in DATABASE_URL's database")
    ap.add_argument("--cloud", action="store_true", help="the live site's database instead")
    sub = ap.add_subparsers(dest="command", required=True)
    made = sub.add_parser("create", help="make a key and print it, once")
    made.add_argument("name", help="letters, digits, _ and -: the customer or app it is for")
    made.add_argument("--per-day", type=int, default=1000, help="requests a day (UTC)")
    sub.add_parser("list", help="every key, with today's requests")
    sub.add_parser("revoke", help="stop a key working").add_argument("name")
    args = ap.parse_args()
    if args.cloud:
        from dotenv import dotenv_values

        os.environ["DATABASE_URL"] = dotenv_values(".env")["NEON_DATABASE_URL"]
    engine = engine_from_env()
    migrate(engine)  # the tables, if the API hasn't started since they were added
    if args.command == "create":
        if not re.fullmatch(r"[\w-]+", args.name) or args.name == ANONYMOUS or args.per_day < 1:
            ap.error(f"name: letters, digits, _ and - (not {ANONYMOUS!r}); --per-day: 1 or more")
        print(create(engine, args.name, args.per_day))
        print("Save this key now: it is not shown again.", file=sys.stderr)
    elif args.command == "list":
        with engine.connect() as c:
            rows = c.execute(
                text(f"""
                    SELECT k.name, k.per_day, coalesce(u.requests, 0), k.created_at::date,
                           k.revoked_at::date
                    FROM api_keys k
                    LEFT JOIN api_usage u ON u.caller = k.name AND u.day = {TODAY}
                    UNION ALL
                    SELECT :a, :a_per_day, coalesce(max(requests), 0), NULL, NULL
                    FROM api_usage WHERE caller = :a AND day = {TODAY}
                """),
                {"a": ANONYMOUS, "a_per_day": ANONYMOUS_PER_DAY},
            ).all()
        print("name | per day | today | created | revoked")
        for row in rows:
            print(" | ".join("-" if v is None else str(v) for v in row))
    elif revoke(engine, args.name):
        print(f"revoked {args.name}")
    else:
        ap.error(f"no key named {args.name!r} that works now")


if __name__ == "__main__":
    main()
