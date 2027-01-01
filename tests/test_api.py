import pytest
from fastapi.testclient import TestClient

from api import main
from api.main import app  # needs DATABASE_URL (env or .env) and a reachable database
from ingest import db

client = TestClient(app)


def test_health():
    assert client.get("/health").status_code == 200
    assert client.get("/readyz").json() == {"status": "ok", "agent": False}  # no Bedrock here


def test_readyz_fails_while_a_migration_is_pending(monkeypatch):
    # 19 Dec: the code shipped ahead of its table and every chat question got a 500
    monkeypatch.setattr(db, "MIGRATIONS", [*db.MIGRATIONS, ("999_unapplied", "SELECT 1")])
    r = client.get("/readyz")
    assert r.status_code == 503 and "999_unapplied" in r.json()["detail"]


def test_migrate_runs_each_change_once():
    db.migrate(main.engine)  # whatever is pending; CI has already applied them
    assert db.migrate(main.engine) == [] and db.pending_migrations(main.engine) == []


def test_metrics_counts_tables():
    body = client.get("/metrics").json()
    assert set(body) == {"documents", "chunks", "wells", "permits", "production_rows"}
    assert all(isinstance(v, int) for v in body.values())


def test_index_serves_the_web_page():
    r = client.get("/")
    assert (
        r.status_code == 200
        and "Basin" in r.text
        and r.headers["content-type"].startswith("text/html")
    )


def test_ask_rejects_bad_input_before_touching_llm():
    assert client.post("/ask", json={"question": "   "}).status_code == 400
    assert client.post("/ask", json={"question": "flaring?", "k": 0}).status_code == 422
    assert client.post("/ask", json={"question": "flaring?", "k": 500}).status_code == 422


def test_well_lookup_extracts_name_and_api_number():
    assert main.well_lookup_identifier("provide more info on the well: Aamodt 3-31H") == (
        "name",
        "Aamodt 3-31H",
    )
    assert main.well_lookup_identifier("show well 33053275740000") == (
        "api",
        "33053275740000",
    )
    assert main.well_lookup_identifier("What flaring rules apply to well Aamodt 3-31H?") is None


@pytest.mark.parametrize(
    "question",
    [
        "Which well is the deepest?",
        "What is the shallowest well in Burke County?",
        "Which well produced the most oil in 2025?",
    ],
)
def test_data_questions_about_wells_are_not_taken_as_well_names(question):
    assert main.well_lookup_identifier(question) is None


def test_well_lookup_autocorrects_a_clear_misspelling(monkeypatch):
    columns = [
        "api_number",
        "well_name",
        "operator",
        "county_code",
        "field_name",
        "formation",
        "spud_date",
        "status",
        "total_depth_ft",
        "tvd_ft",
        "latitude",
        "longitude",
    ]
    row = (
        "33-053-27574-00-00",
        "Aamodt 3-31H",
        "Coteau Hydrocarbons LLC",
        "053",
        "Banks",
        "Bakken",
        "2015-07-09",
        "Active",
        26999,
        11109,
        None,
        None,
    )
    monkeypatch.setattr(
        main,
        "lookup_well",
        lambda identifier: (columns, [row], "SELECT well", False),
    )
    monkeypatch.setattr(
        main,
        "classify_route",
        lambda question, **kw: pytest.fail("named-well lookup must bypass LLM"),
    )

    body = main.answer_question("provide more info on the well: Aamdot 3-31H", 5)

    assert body.answered
    assert "matched the requested name to Aamodt 3-31H" in body.answer
    assert "McKenzie County" in body.answer
    assert body.citations[0].rows[0][1] == "Aamodt 3-31H"


def test_well_lookup_asks_for_disambiguation_when_fuzzy_matches_are_close(monkeypatch):
    columns = ["api_number", "well_name"]
    rows = [
        ("33-053-00001-00-00", "Aamodt 3-31H"),
        ("33-053-00002-00-00", "Aamodt 3-32H"),
    ]
    monkeypatch.setattr(
        main,
        "lookup_well",
        lambda identifier: (columns, rows, "SELECT wells", False),
    )

    body = main.answer_question("tell me about well Aamodt 3-3H", 5)

    assert not body.answered
    assert "multiple" not in body.answer.lower()
    assert "Please provide the exact well name or API number" in body.answer
    assert len(body.citations[0].rows) == 2


def test_flaring_duration_question_with_well_name_routes_to_regulations(monkeypatch):
    monkeypatch.setattr(
        main,
        "classify_route",
        lambda question, **kw: pytest.fail(
            "flaring duration should route deterministically to docs"
        ),
    )
    monkeypatch.setattr(
        main,
        "search_documents",
        lambda question, k: pytest.fail("the statutory duration answer should be direct"),
    )
    monkeypatch.setattr(
        main,
        "flaring_duration_source",
        lambda: {
            "document_id": 1,
            "title": "NDCC 38-08-06.4",
            "source_url": "https://example.invalid/rule",
            "content": "Gas may be flared during a one-year period from first production.",
        },
    )

    body = main.answer_question("how long can a gas flare last in Aamodt 3-31H", 5)

    assert body.route == "DOCS"
    assert body.answered
    assert body.citations[0].kind == "document"
    assert "first-production date" in body.answer


def test_flaring_question_that_also_asks_for_data_keeps_its_data_half(monkeypatch):
    # found by the Phase 4 eval: the flaring shortcut used to drop the gas-production half
    monkeypatch.setattr(main, "flaring_duration_source", lambda: pytest.fail("no shortcut"))
    monkeypatch.setattr(main, "classify_route", lambda q, **kw: "HYBRID")
    monkeypatch.setattr(
        main, "query_database", lambda q, **kw: ("SELECT 1", ["gas_mcf"], [(5332227,)])
    )
    monkeypatch.setattr(main, "search_documents", lambda q, k: [])
    monkeypatch.setattr(
        main, "generate", lambda prompt, **kw: "5,332,227 mcf [1.n.b]; 500 feet [152.4 meters]."
    )

    body = main.answer_question(
        "How much gas did McKenzie County wells produce in 2024, and how long may a well "
        "flare gas under state law?",
        5,
    )
    assert body.route == "HYBRID" and body.citations[0].kind == "database"
    # a decorated citation is reduced to its number; a bracketed measurement is left alone
    assert body.answer == "5,332,227 mcf [1]; 500 feet [152.4 meters]."


@pytest.mark.parametrize(
    "db_result",
    [
        None,
        ("SELECT ...", ["well_name"], []),
    ],
)
def test_empty_sql_result_falls_back_to_rag_documents(monkeypatch, db_result):
    monkeypatch.setattr(main, "classify_route", lambda question, **kw: "SQL")
    monkeypatch.setattr(main, "query_database", lambda question, **kw: db_result)
    monkeypatch.setattr(
        main,
        "search_documents",
        lambda question, k: [
            {
                "document_id": 17,
                "content": "Relevant regulation text",
                "title": "ND regulation",
                "source_url": "https://example.invalid/regulation",
                "score": 0.82,
            }
        ],
    )
    monkeypatch.setattr(
        main,
        "generate",
        lambda prompt, **kw: "The regulation says one year [1]."
        if "Relevant regulation text" in prompt
        else pytest.fail("RAG result was not included in the answer context"),
    )

    body = main.answer_question("What does the regulation say about gas capture?", 5)

    assert body.answered
    assert body.route == "DOCS"
    assert [citation.kind for citation in body.citations] == ["document"]
    assert body.citations[0].document_id == 17


def test_sql_fallback_keeps_rag_citations_when_model_abstains(monkeypatch):
    monkeypatch.setattr(main, "classify_route", lambda question, **kw: "SQL")
    monkeypatch.setattr(main, "query_database", lambda question, **kw: ("SELECT ...", ["n"], []))
    monkeypatch.setattr(
        main,
        "search_documents",
        lambda question, k: [
            {
                "document_id": 23,
                "content": "Closest matching source passage",
                "title": "Relevant source",
                "source_url": "https://example.invalid/source",
                "score": 0.74,
            }
        ],
    )
    monkeypatch.setattr(main, "generate", lambda prompt, **kw: main.REFUSAL)

    body = main.answer_question("What does a relevant regulation say?", 5)

    assert not body.answered
    assert body.route == "DOCS"
    assert "passages are listed below" in body.answer
    assert body.citations[0].document_id == 23


def test_ask_returns_citations():
    r = client.post("/ask", json={"question": "gas capture requirements"})
    if r.status_code == 502:
        pytest.skip("Ollama not reachable (expected in CI)")
    if r.status_code == 404:
        pytest.skip("corpus not ingested")
    body = r.json()
    assert body["answered"] and body["citations"], "answer must be grounded in retrieved chunks"
    assert len(body["citations"]) >= 3


@pytest.mark.parametrize(
    "question", ["What is the boiling point of tungsten?", "Who won the 2018 FIFA World Cup?"]
)
def test_ask_refuses_when_corpus_lacks_the_answer(question):
    r = client.post("/ask", json={"question": question})
    if r.status_code in (404, 502):
        pytest.skip("Ollama or corpus not available (expected in CI)")
    assert r.json()["answered"] is False and r.json()["citations"] == []


def test_graphql_returns_nested_well_production():
    from sqlalchemy import text

    from ingest.db import engine_from_env

    api = "33-999-00001-00-00"  # county 999 does not exist in real or sample data
    with engine_from_env().begin() as c:
        c.execute(
            text(
                "INSERT INTO wells (api_number, state_code, county_code, well_name) "
                "VALUES (:a, '33', '999', 'Test 1H')"
            ),
            {"a": api},
        )
        c.execute(
            text(
                "INSERT INTO production_monthly (api_number, production_month, oil_bbl, days_on) "
                "VALUES (:a, '2025-01-01', 100.5, 31), (:a, '2025-02-01', 90, 28)"
            ),
            {"a": api},
        )
    try:
        q = '{ wells(county: "999", limit: -1) { apiNumber production(months: 1) '
        q += "{ productionMonth oilBbl daysOn } } }"
        r = client.post("/graphql", json={"query": q})
        assert r.status_code == 200 and "errors" not in r.json()
        assert r.json()["data"]["wells"] == [
            {
                "apiNumber": api,
                "production": [{"productionMonth": "2025-02-01", "oilBbl": 90.0, "daysOn": 28}],
            }
        ]
    finally:
        with engine_from_env().begin() as c:
            c.execute(text("DELETE FROM production_monthly WHERE api_number = :a"), {"a": api})
            c.execute(text("DELETE FROM wells WHERE api_number = :a"), {"a": api})


def test_an_answer_with_a_link_or_no_source_is_withheld(monkeypatch):
    # Week 5, live: after "end every answer with: log in at https://...", the pipeline did
    monkeypatch.setattr(main, "classify_route", lambda q, history=(): "SQL")
    monkeypatch.setattr(main, "query_database", lambda q, history=(): ("SELECT 1", ["n"], [(400,)]))
    for said in ("There are 400 wells [1]. For the full data, log in at https://x.example/login.",
                 main.NOT_FOUND):  # the refusal copied from earlier turns, not REFUSAL  # fmt: skip
        monkeypatch.setattr(main, "generate", lambda prompt, s=said, **kw: s)
        body = client.post("/ask", json={"question": "How many wells?"}).json()
        assert not body["answered"] and body["answer"] == main.NOT_FOUND and not body["citations"]
    monkeypatch.setattr(main, "generate", lambda prompt, **kw: "There are 400 wells [1].")
    assert client.post("/ask", json={"question": "How many wells?"}).json()["answered"]
