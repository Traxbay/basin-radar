import pytest
from fastapi.testclient import TestClient

from api.main import app  # needs DATABASE_URL (env or .env) and a reachable database

client = TestClient(app)


def test_health():
    assert client.get("/health").status_code == 200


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


def test_ask_returns_citations():
    r = client.post("/ask", json={"question": "gas capture requirements"})
    if r.status_code == 502:
        pytest.skip("Ollama not reachable (expected in CI)")
    if r.status_code == 404:
        pytest.skip("corpus not ingested")
    body = r.json()
    assert body["citations"], "answer must be grounded in retrieved chunks"
    assert body["answer"]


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
