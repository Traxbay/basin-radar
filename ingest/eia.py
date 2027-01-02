# ingest/eia.py
import os
import sys
from datetime import date

import httpx
from sqlalchemy import Engine, text

from ingest.dataset import D
from ingest.db import engine_from_env

BASE = "https://api.eia.gov/v2/petroleum/crd/crpdn/data/"
# the dataset's state field production of crude oil, thousand barrels per month (North Dakota:
# MCRFPND1; EIA has no Williston-only series, and North Dakota is nearly all Williston output)
SERIES = D["eia"]["series"]


def fetch(months: int = 24) -> list[dict]:
    """Latest `months` of the state's crude production, newest first, as raw EIA records."""
    params = {
        "api_key": os.environ["EIA_API_KEY"],
        "frequency": "monthly",
        "data[0]": "value",
        "facets[series][]": SERIES,  # without this, each month comes twice (also MBBL/D)
        "sort[0][column]": "period",
        "sort[0][direction]": "desc",
        "length": months,
    }
    r = httpx.get(BASE, params=params, timeout=30)
    if r.is_error:  # not raise_for_status(): its message includes the URL, i.e. the API key
        raise RuntimeError(f"EIA API returned HTTP {r.status_code}: {r.text[:300]}")
    return r.json()["response"]["data"]


def to_rows(records: list[dict]) -> list[dict]:
    """EIA records -> rows for eia_crude_production_monthly; skips months with no value."""
    return [
        {
            "area": rec["duoarea"],
            "month": date.fromisoformat(rec["period"] + "-01"),
            "oil": float(rec["value"]),
        }
        for rec in records
        if rec.get("value") is not None
    ]


def load(engine: Engine, records: list[dict]) -> int:
    rows = to_rows(records)
    with engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO eia_crude_production_monthly (area_code, production_month, oil_mbbl)
            VALUES (:area, :month, :oil)
            ON CONFLICT (area_code, production_month) DO UPDATE SET oil_mbbl = EXCLUDED.oil_mbbl
        """),
            rows,
        )
    return len(rows)


if __name__ == "__main__":
    months = int(sys.argv[1]) if len(sys.argv) > 1 else 24
    engine = engine_from_env()  # also loads .env, which holds EIA_API_KEY
    n = load(engine, fetch(months))
    print(f"loaded {n} months of {D['region']} crude production")
