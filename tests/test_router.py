import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from api import main, router
from api.router import clean_sql, data_question, invented_filters, run_readonly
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
    ("sql", "question", "invented"),
    [
        (  # the real failure: "deepest well" padded with a county and a formation
            "SELECT * FROM wells w WHERE w.county_code = '061' AND w.formation = 'Bakken'",
            "deepest well",
            ["061", "Bakken"],
        ),
        (  # county code accepted when the question names the county
            "SELECT * FROM wells w WHERE w.county_code = '061' AND w.formation = 'Three Forks'",
            "What is the deepest Three Forks well in Mountrail County?",
            [],
        ),
        (  # "plugged" covers 'Plugged & Abandoned'
            "SELECT count(*) FROM wells w WHERE w.status = 'Plugged & Abandoned'",
            "how many plugged wells are there?",
            [],
        ),
        (
            "SELECT * FROM permits pe WHERE pe.county = 'McKenzie'",
            "permits filed in McKenzie County in 2024",
            [],
        ),
        (
            "SELECT * FROM operators o WHERE o.canonical_name ILIKE '%continental%'",
            "Which county has the most active wells?",
            ["continental"],
        ),
    ],
)
def test_invented_filters(sql, question, invented):
    assert invented_filters(sql, question) == invented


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


def test_readonly_queries_run_read_only_with_a_timeout():
    # the guards run_readonly sets per transaction, visible from inside the same transaction
    cols, rows = run_readonly(
        "SELECT current_setting('transaction_read_only') AS ro, "
        "current_setting('statement_timeout') AS timeout, current_user AS who"
    )
    assert rows == [("on", "5s", "radar_ro")]


def test_readonly_role_can_read_but_not_write_or_see_documents():
    assert run_readonly("SELECT count(*) AS n FROM wells")[0] == ["n"]
    # DELETE is stopped by the read-only transaction; chunks by the role's missing grant
    for sql in ("DELETE FROM wells", "SELECT count(*) FROM chunks"):
        with pytest.raises(DBAPIError), readonly_engine().begin() as c:
            c.execute(text(sql))


def test_refused_database_rows_are_shown_but_not_claimed_as_the_answer(monkeypatch):
    """A refusal may mean the SQL answered a different question: show rows, answered=False."""
    monkeypatch.setattr(main, "classify_route", lambda q, **kw: "SQL")
    monkeypatch.setattr(main, "query_database", lambda q, **kw: ("SELECT 2 AS n", ["n"], [(2,)]))
    monkeypatch.setattr(main, "generate", lambda prompt, **kw: main.REFUSAL)
    body = TestClient(main.app).post("/ask", json={"question": "how many?"}).json()
    assert not body["answered"] and body["route"] == "SQL" and "2" in body["answer"]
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


def test_sql_filters_may_name_what_the_conversation_named(monkeypatch):
    """A follow-up's "that operator" was named in an earlier answer (found by the Week 3 eval).
    A name only the question this step was given has doesn't count: the agent words that."""
    sql = ("SELECT count(*) AS wells FROM wells w JOIN operators o ON o.id = w.operator_id "
           "WHERE o.canonical_name ILIKE '%williston%'")  # fmt: skip
    monkeypatch.setattr(router, "generate", lambda prompt, **kw: sql)
    asked = {"role": "user", "content": "Which operator has the most wells in Dunn County?"}
    named = {"role": "assistant", "content": "Williston Basin Exploration LP has the most [1]."}
    follow_up = {"role": "user", "content": "How many wells does that operator have in total?"}
    reworded = "How many wells does Williston Basin Exploration LP have?"
    assert router.query_database(reworded, history=[asked, named, follow_up])[0] == sql
    assert router.query_database(reworded, history=[asked, follow_up]) is None
