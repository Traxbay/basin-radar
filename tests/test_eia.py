from datetime import date

from ingest.eia import to_rows


def test_to_rows_parses_period_and_value_and_skips_missing():
    records = [
        {"period": "2026-08", "duoarea": "SND", "value": "36092"},
        {"period": "2026-07", "duoarea": "SND", "value": None},
    ]
    assert to_rows(records) == [{"area": "SND", "month": date(2026, 8, 1), "oil": 36092.0}]
