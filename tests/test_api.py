import pytest
from fastapi.testclient import TestClient

from api.main import app  # needs DATABASE_URL (env or .env) and a reachable database

client = TestClient(app)


def test_health():
    assert client.get("/health").status_code == 200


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
