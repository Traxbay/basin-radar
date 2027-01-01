# ingest/ndic.py
"""Load a state's exports (wells, monthly production, permits) into the radar's tables.

Column names are matched after lowercasing and spaces to "_": the usual spellings below, and
the dataset's own [columns] (datasets/<name>.toml) on top. ingest/load.py runs all three.
"""

import re
import sys
from collections.abc import Iterable
from difflib import SequenceMatcher
from pathlib import Path

import pandas as pd
from sqlalchemy import Connection, Engine, text

from ingest.dataset import D
from ingest.db import engine_from_env

MATCH_THRESHOLD = 0.8  # name-key similarity to treat two spellings as one operator
LEGAL_SUFFIXES = {"LLC", "INC", "LP", "LTD", "CO", "COMPANY", "CORP", "CORPORATION"}

COLUMN_ALIASES = {
    "api": "api_number",
    "api_no": "api_number",
    "api_number": "api_number",
    "operator": "operator_raw",
    "operator_name": "operator_raw",
    "well": "well_name",
    "well_name": "well_name",
    "county": "county",
    "county_code": "county_code",
    "status": "status",
    "formation": "formation",
    "latitude": "latitude",
    "longitude": "longitude",
    "spud_date": "spud_date",
    "field": "field_name",
    "total_depth_(ft)": "total_depth_ft",
    "td": "total_depth_ft",
    "tvd_(ft)": "tvd_ft",
    "production_month": "production_month",
    "oil_(bbl)": "oil_bbl",
    "gas_(mcf)": "gas_mcf",
    "water_(bbl)": "water_bbl",
    "days_on": "days_on",
    "permit_number": "permit_number",
    "filed_date": "filed_date",
    "approved_date": "approved_date",
    "source_url": "source_url",
}


def normalize(df: pd.DataFrame, ds: dict = D) -> pd.DataFrame:
    """The radar's column names; county codes and names filled in from each other, and
    production months from separate year and month columns, when an export has only one."""
    df = df.rename(columns={c: c.strip().lower().replace(" ", "_") for c in df.columns})
    aliases = COLUMN_ALIASES | ds["columns"]
    df = df.rename(columns={k: v for k, v in aliases.items() if k in df.columns})
    counties = ds["counties"]
    if "county" in df and "county_code" not in df:
        codes = {name.lower(): code for code, name in counties.items()}
        df["county_code"] = df["county"].str.strip().str.lower().map(codes)
        unknown = sorted(set(df.loc[df["county_code"].isna() & df["county"].notna(), "county"]))
        if unknown:  # never guess: add them to the dataset's [counties]
            raise ValueError(f"counties not in the dataset's [counties]: {unknown[:10]}")
    if "county_code" in df and "county" not in df:
        df["county"] = df["county_code"].map(counties)
    if "production_month" not in df and {"year", "month"} <= set(df):
        df["production_month"] = df["year"] + "-" + df["month"].str.zfill(2) + "-01"
    return df


def format_api(raw: str) -> str:
    """Normalize to 33-053-01234-00-00 form. Fail loudly, never guess silently. A 10-digit
    number (state, county, well, as many states publish it) gets the -00-00 of the original
    wellbore."""
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    if len(digits) == 10:
        digits += "0000"
    if len(digits) != 14:
        raise ValueError(f"unexpected API length {len(digits)}: {raw!r}")
    return f"{digits[0:2]}-{digits[2:5]}-{digits[5:10]}-{digits[10:12]}-{digits[12:14]}"


def operator_key(name: str) -> str:
    """'Prairie Ridge Energy, L.L.C.' -> 'PRAIRIE RIDGE ENERGY'."""
    words = re.sub(r"[^A-Z0-9 ]", "", name.upper().replace("&", " AND ")).split()
    while words and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def best_match(key: str, known: dict[str, int]) -> int | None:
    """Operator id whose known name key is most similar to `key`, if close enough."""
    # ponytail: linear scan, fine for hundreds of operators; use pg_trgm if it grows to thousands
    score, op_id = max(
        ((SequenceMatcher(None, key, k).ratio(), i) for k, i in known.items()), default=(0, None)
    )
    return op_id if score >= MATCH_THRESHOLD else None


def resolve_operators(conn: Connection, names: Iterable[str]) -> dict[str, int]:
    """Map each raw spelling to an operators.id, creating operators and recording aliases.

    Pass names most-frequent first: an unmatched spelling becomes the canonical name.
    """
    known: dict[str, int] = {}
    for op_id, canonical, aliases in conn.execute(
        text("SELECT id, canonical_name, aliases FROM operators")
    ):
        for n in [canonical, *aliases]:
            known[operator_key(n)] = op_id

    ids: dict[str, int] = {}
    for raw in names:
        key = operator_key(raw)
        op_id = best_match(key, known)
        if op_id is None:
            op_id = conn.execute(
                text("INSERT INTO operators (canonical_name) VALUES (:n) RETURNING id"), {"n": raw}
            ).scalar_one()
        else:
            conn.execute(
                text("""
                UPDATE operators SET aliases = array_append(aliases, :n)
                WHERE id = :id AND canonical_name <> :n AND NOT (:n = ANY(aliases))
            """),
                {"id": op_id, "n": raw},
            )
        known[key] = ids[raw] = op_id
    return ids


def dates(column: pd.Series) -> pd.Series:
    """Any date format pandas reads (2024-01-31, 01/31/2024, 2024-01) as dates; blank as NULL."""
    return pd.to_datetime(column, format="mixed").dt.date


def load(path: Path, engine: Engine, ds: dict = D) -> int:
    df = normalize(pd.read_csv(path, dtype=str), ds)
    df["api_number"] = df["api_number"].map(format_api)
    if "spud_date" in df:
        df["spud_date"] = dates(df["spud_date"])
    # optional in real exports: absent columns load as NULL instead of failing
    extra = ["field_name", "formation", "total_depth_ft", "tvd_ft", "latitude", "longitude"]
    cols = ["api_number", "well_name", "county_code", "operator_raw", "spud_date", "status", *extra]
    rows = df.reindex(columns=cols).drop_duplicates("api_number")
    rows = rows.astype(object).where(rows.notna(), None)  # NaN/NaT -> NULL

    with engine.begin() as conn:
        op_ids = resolve_operators(conn, rows["operator_raw"].value_counts().index)
        params = [dict(zip(cols, r, strict=True)) for r in rows.itertuples(index=False, name=None)]
        for p in params:
            p["operator_id"] = op_ids.get(p.pop("operator_raw"))
        conn.execute(
            text("""
            INSERT INTO wells
                (api_number, well_name, county_code, state_code, operator_id, spud_date, status,
                 field_name, formation, total_depth_ft, tvd_ft, latitude, longitude)
            VALUES (:api_number, :well_name, :county_code, left(:api_number, 2), :operator_id,
                    :spud_date,
                    :status, :field_name, :formation, CAST(:total_depth_ft AS integer),
                    CAST(:tvd_ft AS integer), CAST(:latitude AS numeric),
                    CAST(:longitude AS numeric))
            ON CONFLICT (api_number) DO UPDATE SET
                well_name = EXCLUDED.well_name, county_code = EXCLUDED.county_code,
                operator_id = EXCLUDED.operator_id, spud_date = EXCLUDED.spud_date,
                status = EXCLUDED.status, field_name = EXCLUDED.field_name,
                formation = EXCLUDED.formation, total_depth_ft = EXCLUDED.total_depth_ft,
                tvd_ft = EXCLUDED.tvd_ft, latitude = EXCLUDED.latitude,
                longitude = EXCLUDED.longitude
        """),
            params,
        )
    return len(params)


def load_production(path: Path, engine: Engine, ds: dict = D) -> int:
    """Upsert monthly production. Wells must be loaded first (foreign key)."""
    df = normalize(pd.read_csv(path, dtype=str), ds)
    df["api_number"] = df["api_number"].map(format_api)
    months = pd.to_datetime(df["production_month"], format="mixed")
    df["production_month"] = months.dt.to_period("M").dt.to_timestamp().dt.date  # the 1st
    cols = ["api_number", "production_month", "oil_bbl", "gas_mcf", "water_bbl", "days_on"]
    rows = df[cols].drop_duplicates(["api_number", "production_month"])
    rows = rows.astype(object).where(rows.notna(), None)
    params = [dict(zip(cols, r, strict=True)) for r in rows.itertuples(index=False, name=None)]
    with engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO production_monthly
                (api_number, production_month, oil_bbl, gas_mcf, water_bbl, days_on)
            VALUES (:api_number, CAST(:production_month AS date), CAST(:oil_bbl AS numeric),
                    CAST(:gas_mcf AS numeric), CAST(:water_bbl AS numeric),
                    CAST(:days_on AS integer))
            ON CONFLICT (api_number, production_month) DO UPDATE SET
                oil_bbl = EXCLUDED.oil_bbl, gas_mcf = EXCLUDED.gas_mcf,
                water_bbl = EXCLUDED.water_bbl, days_on = EXCLUDED.days_on
        """),
            params,
        )
    return len(params)


def load_permits(path: Path, engine: Engine, ds: dict = D) -> int:
    """Upsert drilling permits on permit_number. Wells must be loaded first (foreign key)."""
    df = normalize(pd.read_csv(path, dtype=str), ds)
    df["api_number"] = df["api_number"].map(format_api)
    for c in {"filed_date", "approved_date"} & set(df):
        df[c] = dates(df[c])
    cols = ["permit_number", "api_number", "operator_raw", "filed_date", "approved_date"]
    rows = df.reindex(columns=[*cols, "county", "source_url"]).drop_duplicates("permit_number")
    rows = rows.astype(object).where(rows.notna(), None)
    with engine.begin() as conn:
        op_ids = resolve_operators(conn, rows["operator_raw"].value_counts().index)
        params = [
            dict(zip(rows.columns, r, strict=True)) for r in rows.itertuples(index=False, name=None)
        ]
        for p in params:
            p["operator_id"] = op_ids.get(p.pop("operator_raw"))
        conn.execute(
            text("""
            INSERT INTO permits (permit_number, api_number, operator_id, filed_date,
                                 approved_date, county, source_url)
            VALUES (:permit_number, :api_number, :operator_id, CAST(:filed_date AS date),
                    CAST(:approved_date AS date), :county, :source_url)
            ON CONFLICT (permit_number) DO UPDATE SET
                api_number = EXCLUDED.api_number, operator_id = EXCLUDED.operator_id,
                filed_date = EXCLUDED.filed_date, approved_date = EXCLUDED.approved_date,
                county = EXCLUDED.county, source_url = EXCLUDED.source_url
        """),
            params,
        )
    return len(params)


if __name__ == "__main__":
    loaders = {"wells": load, "production": load_production, "permits": load_permits}
    if len(sys.argv) != 3 or sys.argv[1] not in loaders:
        sys.exit("usage: python -m ingest.ndic wells|production <file.csv>")
    n = loaders[sys.argv[1]](Path(sys.argv[2]), engine_from_env())
    print(f"loaded {n} {sys.argv[1]} rows (existing keys updated)")
