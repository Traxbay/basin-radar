# ingest/ndic.py
import os
import sys
from pathlib import Path
import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, make_url, text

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


def load(path: Path, engine: Engine) -> int:
    df = normalize(pd.read_csv(path, dtype=str))
    df["api_number"] = df["api_number"].map(format_api)
    rows = df[["api_number", "well_name", "county"]].drop_duplicates("api_number")
    rows = rows.astype(object).where(rows.notna(), None)  # NaN -> NULL, not float 'NaN'
    params = [
        {"api": api, "name": name, "county": county}
        for api, name, county in rows.itertuples(index=False, name=None)
    ]

    with engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO wells (api_number, well_name, county_code, state_code)
            VALUES (:api, :name, :county, '33')
            ON CONFLICT (api_number) DO NOTHING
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
    print(f"processed {n} wells (existing api_numbers skipped)")
