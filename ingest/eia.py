# ingest/eia.py
import os
import sys
from datetime import date

import httpx
from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, make_url, text

BASE = "https://api.eia.gov/v2/petroleum/crd/crpdn/data/"
AREA = "SND"  # North Dakota; EIA has no Williston-only series, ND is ~all Williston output
SERIES = "MCRFPND1"  # ND field production of crude oil, thousand barrels per month


def fetch_north_dakota(months: int = 24) -> list[dict]:
    """Latest `months` of ND crude production, newest first, as raw EIA records."""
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
    load_dotenv()
    months = int(sys.argv[1]) if len(sys.argv) > 1 else 24
    url = make_url(os.environ["DATABASE_URL"]).set(drivername="postgresql+psycopg")
    n = load(create_engine(url), fetch_north_dakota(months))
    print(f"loaded {n} months of North Dakota crude production")
