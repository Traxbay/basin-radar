"""A second customer, datasets as configuration (ingest/dataset.py, docs/onboarding.md)."""

import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text

from ingest import dataset, ndic
from ingest.db import engine_from_env

SECOND = "tests/fixtures/second-customer/dataset.toml"
# words only North Dakota's data, rules and prompts use
NORTH_DAKOTA = ["North Dakota", "McKenzie", "Bakken", "NDAC", "NDCC", "NDIC", "Aamodt", "Coteau",
                "Williston", "Three Forks", "Burke", "Dunn"]  # fmt: skip


def test_no_prompt_keeps_north_dakota_when_another_dataset_is_chosen():
    env = {**os.environ, "DATASET": SECOND}
    out = subprocess.run([sys.executable, "-m", "ingest.dataset"], env=env, check=True,
                         capture_output=True, text=True).stdout  # fmt: skip
    assert [w for w in NORTH_DAKOTA if w.lower() in out.lower()] == []
    for own in ("Example State", "001 Alder, 003 Birch", "producing in Birch County",
                "Title 99", "Alder Unit 1", "'SXX' = Example State"):  # fmt: skip
        assert own in out


def test_an_export_with_other_column_names_loads_through_the_dataset():
    ds = dataset.load(SECOND)
    engine = engine_from_env()
    try:
        assert ndic.load(Path(ds["data"]["wells"]), engine, ds) == 2
        assert ndic.load_production(Path(ds["data"]["production"]), engine, ds) == 2
        with engine.connect() as c:
            wells = c.execute(text("""
                SELECT w.api_number, w.state_code, w.county_code, w.spud_date, w.status,
                       w.field_name, w.total_depth_ft, o.canonical_name
                FROM wells w JOIN operators o ON o.id = w.operator_id
                WHERE w.api_number LIKE '99-%' ORDER BY 1
            """)).all()  # fmt: skip
            months = c.execute(text("""SELECT production_month, oil_bbl FROM production_monthly
                WHERE api_number = '99-001-00001-00-00' ORDER BY 1""")).all()  # fmt: skip
        assert wells == [
            ("99-001-00001-00-00", "99", "001", date(2021, 3, 15), "Producing", "North Pool",
             9800, "Example Operating LLC"),
            # one operator, whatever the export's capitals
            ("99-003-00002-00-00", "99", "003", date(2022, 11, 2), "Shut In", None, None,
             "Example Operating LLC"),
        ]  # fmt: skip
        assert [(m, float(o)) for m, o in months] == [(date(2024, 3, 1), 1200.5),
                                                       (date(2024, 4, 1), 1100.0)]  # fmt: skip
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM production_monthly WHERE api_number LIKE '99-%'"))
            c.execute(text("DELETE FROM wells WHERE api_number LIKE '99-%'"))
            c.execute(text("DELETE FROM operators WHERE canonical_name ILIKE 'example operating%'"))


def test_a_county_missing_from_the_dataset_stops_the_load(tmp_path):
    ds = dataset.load(SECOND)
    export = tmp_path / "wells.csv"
    export.write_text("API Well Number,Well Name,County Name\n99-005-00003,Cedar Unit 3,Cedar\n")
    with pytest.raises(
        ValueError, match=r"counties not in the dataset's \[counties\]: \['Cedar'\]"
    ):
        ndic.load(export, engine_from_env(), ds)


def test_north_dakota_is_the_default_and_a_dataset_is_named_by_its_file():
    assert dataset.D["name"] == "north-dakota" and dataset.COUNTIES["053"] == "McKenzie"
    assert dataset.load(SECOND)["name"] == "second-customer"  # a dataset.toml: its folder
