"""Export the structured Postgres tables to CSV for the Databricks bronze layer (Phase 5).

    python -m batch.export_tables            # writes data/processed/<table>.csv

NULL becomes an empty field; array columns (operators.aliases) become a JSON list.
"""

import csv
import json
import sys
from pathlib import Path

from sqlalchemy import Engine, text

from ingest.db import engine_from_env

TABLES = [
    "operators",
    "wells",
    "permits",
    "production_monthly",
    "eia_crude_production_monthly",
]
OUT_DIR = Path("data/processed")


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return json.dumps(value)
    return value


def export(engine: Engine, out_dir: Path = OUT_DIR, tables: list[str] = TABLES) -> dict[str, int]:
    """Write one CSV per table; return the row count of each."""
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    with engine.connect() as conn:
        for table in tables:  # names come from TABLES, never from user input
            result = conn.execute(text(f"SELECT * FROM {table}"))
            with open(out_dir / f"{table}.csv", "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(result.keys())
                n = 0
                for row in result:
                    writer.writerow([_cell(v) for v in row])
                    n += 1
            counts[table] = n
    return counts


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT_DIR
    for table, n in export(engine_from_env(), out).items():
        print(f"{table}: {n} rows -> {out / (table + '.csv')}")
