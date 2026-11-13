# ingest/ndic.py
import os
import re
import sys
from collections.abc import Iterable
from difflib import SequenceMatcher
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import Connection, Engine, create_engine, make_url, text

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
    "spud_date": "spud_date",
}


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns={c: c.strip().lower().replace(" ", "_") for c in df.columns})
    return df.rename(columns={k: v for k, v in COLUMN_ALIASES.items() if k in df.columns})


def format_api(raw: str) -> str:
    """Normalize to 33-053-01234-00-00 form. Fail loudly, never guess silently."""
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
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


def load(path: Path, engine: Engine) -> int:
    df = normalize(pd.read_csv(path, dtype=str))
    df["api_number"] = df["api_number"].map(format_api)
    df["spud_date"] = pd.to_datetime(df["spud_date"]).dt.date
    cols = ["api_number", "well_name", "county_code", "operator_raw", "spud_date", "status"]
    rows = df[cols].drop_duplicates("api_number")
    rows = rows.astype(object).where(rows.notna(), None)  # NaN/NaT -> NULL

    with engine.begin() as conn:
        op_ids = resolve_operators(conn, rows["operator_raw"].value_counts().index)
        params = [
            {
                "api": api,
                "name": name,
                "county": county,
                "op": op_ids.get(op),
                "spud": spud,
                "status": status,
            }
            for api, name, county, op, spud, status in rows.itertuples(index=False, name=None)
        ]
        conn.execute(
            text("""
            INSERT INTO wells
                (api_number, well_name, county_code, state_code, operator_id, spud_date, status)
            VALUES (:api, :name, :county, '33', :op, :spud, :status)
            ON CONFLICT (api_number) DO UPDATE SET
                well_name = EXCLUDED.well_name, county_code = EXCLUDED.county_code,
                operator_id = EXCLUDED.operator_id, spud_date = EXCLUDED.spud_date,
                status = EXCLUDED.status
        """),
            params,
        )
    return len(params)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m ingest.ndic <wells.csv>")
    load_dotenv()
    # .env holds a plain postgresql:// URL; tell SQLAlchemy to use psycopg 3, not psycopg2
    url = make_url(os.environ["DATABASE_URL"]).set(drivername="postgresql+psycopg")
    n = load(Path(sys.argv[1]), create_engine(url))
    print(f"loaded {n} wells (existing api_numbers updated)")
