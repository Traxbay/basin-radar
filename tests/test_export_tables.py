import csv

from sqlalchemy import create_engine, text

from batch.export_tables import _cell, export


def test_cell_encodes_nulls_and_arrays():
    assert _cell(None) == ""
    assert _cell(["A Co.", 'B "Co"']) == '["A Co.", "B \\"Co\\""]'
    assert _cell(12.5) == 12.5


def test_export_writes_header_and_rows(tmp_path):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE wells (api_number TEXT, well_name TEXT)"))
        conn.execute(text("INSERT INTO wells VALUES ('33-053-01234-00-00', 'Smith, 1H')"))
        conn.execute(text("INSERT INTO wells VALUES ('x', NULL)"))

    assert export(engine, tmp_path, ["wells"]) == {"wells": 2}
    with open(tmp_path / "wells.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows == [
        ["api_number", "well_name"],
        ["33-053-01234-00-00", "Smith, 1H"],
        ["x", ""],
    ]
