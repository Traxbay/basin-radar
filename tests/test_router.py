import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from api import main
from api.router import clean_sql, data_question, run_readonly
from ingest.db import readonly_engine


def test_clean_sql_accepts_one_select_and_strips_fences():
    q = "How many wells did Red River drill?"
    raw = "```sql\nSELECT count(*) FROM wells w WHERE name ILIKE '%red river%';\n```"
    assert clean_sql(raw, q) == "SELECT count(*) FROM wells w WHERE name ILIKE '%red river%'"


@pytest.mark.parametrize(
    "raw",
    [
        "DELETE FROM wells",
        "SELECT 1; DROP TABLE wells",
        "Here is the query: SELECT 1",
        "SELECT * FROM operators WHERE canonical_name ILIKE '%dakota%'",  # invented filter
    ],
)
def test_clean_sql_rejects(raw):
    with pytest.raises(ValueError):
        clean_sql(raw, "Which county has the most active wells?")


@pytest.mark.parametrize(
    ("question", "data_part"),
    [
        (
            "Which county has the most active wells, and what do the rules say about flaring?",
            "Which county has the most active wells?",
        ),
        (
            "What is the flaring deadline, and how much gas did Badlands produce in 2024?",
            "how much gas did Badlands produce in 2024?",
        ),
        (
            "Total oil and gas from Stark County in 2021?",
            "Total oil and gas from Stark County in 2021?",
        ),
    ],
)
def test_data_question_keeps_only_the_data_clauses(question, data_part):
    assert data_question(question) == data_part


def test_readonly_role_can_read_but_not_write_or_see_documents():
    assert run_readonly("SELECT count(*) AS n FROM wells")[0] == ["n"]
    # DELETE is stopped by the read-only transaction; chunks by the role's missing grant
    for sql in ("DELETE FROM wells", "SELECT count(*) FROM chunks"):
        with pytest.raises(DBAPIError), readonly_engine().begin() as c:
            c.execute(text(sql))


def test_database_result_survives_a_model_refusal(monkeypatch):
    """The 8B model sometimes refuses despite valid rows; the rows must still reach the user."""
    monkeypatch.setattr(main, "classify_route", lambda q: "SQL")
    monkeypatch.setattr(main, "query_database", lambda q: ("SELECT 2 AS n", ["n"], [(2,)]))
    monkeypatch.setattr(main, "generate", lambda prompt: main.REFUSAL)
    body = TestClient(main.app).post("/ask", json={"question": "how many?"}).json()
    assert body["answered"] and body["route"] == "SQL" and "2" in body["answer"]
    assert body["citations"][0]["kind"] == "database"
    assert body["citations"][0]["snippet"] == "SELECT 2 AS n"


def test_ask_answers_from_the_database_live():
    r = TestClient(main.app).post(
        "/ask", json={"question": "How many wells did Red River Oil drill in 2020?"}
    )
    if r.status_code == 502:
        pytest.skip("Ollama not reachable (expected in CI)")
    body = r.json()
    if body["route"] != "SQL" or not body["answered"]:
        pytest.fail(f"expected a database answer, got {body}")
    assert any(c["kind"] == "database" for c in body["citations"])
