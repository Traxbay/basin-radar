import uuid

from sqlalchemy import text

from ingest.db import engine_from_env
from ingest.producer import encode_key
from workers import enrich


def test_handle_retries_outages_and_dead_letters_malformed(monkeypatch):
    sent, slept = [], []
    monkeypatch.setattr(enrich, "send", lambda topic, value, key=None: sent.append(topic))
    doc = {"sha256": "abc", "source": "test", "text": "x"}

    failures = iter([ConnectionError("ollama down"), ConnectionError("still down")])

    def flaky_store(engine, d):
        for err in failures:
            raise err
        return 7, True

    monkeypatch.setattr(enrich, "store", flaky_store)
    assert enrich.handle(None, doc, sleep=slept.append) == "stored"
    assert slept == [2, 4] and sent == ["enriched.documents"]

    sent.clear()
    monkeypatch.setattr(enrich, "store", lambda e, d: d["text"])  # KeyError: no "text"
    assert enrich.handle(None, {"sha256": "abc"}, sleep=slept.append) == "dead"
    assert sent == ["raw.documents.dlq"]
    assert enrich.parse(b"not json") is None
    assert encode_key(None) is None  # dead-letter sends have no key; this crashed the worker


def test_store_is_idempotent(monkeypatch):
    monkeypatch.setattr(enrich, "embed", lambda pieces: [[1.0] + [0.0] * 767 for _ in pieces])
    engine = engine_from_env()
    body = f"test document {uuid.uuid4()} " + "word " * 50
    doc = {"source": "test", "doc_type": "test", "text": body, "sha256": uuid.uuid4().hex}
    try:
        first = enrich.store(engine, doc)
        second = enrich.store(engine, doc)
        assert first[1] is True and second == (first[0], False)
        with engine.connect() as c:
            n = c.execute(
                text("SELECT count(*) FROM chunks WHERE document_id = :d"), {"d": first[0]}
            ).scalar()
        assert n == 1
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM documents WHERE sha256 = :h"), {"h": doc["sha256"]})
