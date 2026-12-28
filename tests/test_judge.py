"""The faithfulness judge: its verdicts, its corrupted answers, and the context it reads."""

from fastapi.testclient import TestClient
from sqlalchemy import text

from api import main, retrieval
from eval import judge
from ingest import ai
from tests.test_trace import ScriptedBedrock


def test_judge_reads_the_verdict_and_nothing_else(monkeypatch):
    reply = 'Checked.\n{"unsupported": ["within 90 days"]}'
    monkeypatch.setattr(judge, "generate", lambda prompt, n, step: reply)
    assert judge.judge("[1] (NDAC) within 30 days", "Within 90 days [1].") == ["within 90 days"]
    for bad in ("Looks faithful to me.", '{"unsupported": "none"}', '{"claims": []}'):
        monkeypatch.setattr(judge, "generate", lambda prompt, n, step, bad=bad: bad)
        assert judge.judge("context", "answer") is None


def test_corrupted_answers_say_something_the_context_does_not():
    context = "[1] (NDCC 38-08) Gas may be flared for one year from 2012 on. Pits must be fenced."
    assert judge.corrupt("Since 2012, one year [1].", context) == (
        "Since 2012, three year [1].", "number")  # fmt: skip
    assert judge.corrupt("Pits must be fenced [1].", context) == (
        "Pits need not be fenced [1].", "requirement")  # fmt: skip
    answer, kind = judge.corrupt("It applies statewide [1].", context)
    assert kind == "invented" and answer.endswith(judge.INVENTED)


def test_a_run_is_judged_on_the_context_its_trace_recorded(monkeypatch):
    monkeypatch.setattr(ai, "PROVIDER", "bedrock")
    monkeypatch.setattr(ai, "bedrock", lambda: ScriptedBedrock())
    chunk = {"id": 1, "document_id": 1, "title": "NDAC 43-02-03", "source_url": None,
             "content": "43-02-03-60.2. Flaring exemption.", "score": 0.81}  # fmt: skip
    monkeypatch.setattr(retrieval, "hybrid", lambda conn, q, vec, k: [chunk])
    q = "How many wells are in the database, and what does section 43-02-03-60.2 say?"
    body = TestClient(main.app).post("/ask", json={"question": q}).json()
    with main.engine.connect() as conn:
        context = judge.traced_context(conn, body["trace_id"])
    assert context.startswith("[1] DATABASE RESULT of this query:\nSELECT count(*)")
    assert context.endswith("[2] (NDAC 43-02-03) 43-02-03-60.2. Flaring exemption.")
    with main.engine.connect() as conn:
        assert judge.traced_context(conn, "0" * 16) is None


def test_calibration_sees_whole_passages_not_the_saved_300_characters():
    rule = "99-99-99-15. Bond. " + "Filler words about bonds. " * 20 + "Under 2000 feet: $25,000."
    with main.engine.connect() as c, c.begin() as tx:
        doc = c.execute(
            text("INSERT INTO documents (source, title, sha256) "
                 "VALUES ('test', 'Test code', 'judge-test') RETURNING id")
        ).scalar()  # fmt: skip
        c.execute(
            text("INSERT INTO chunks (document_id, ordinal, content) VALUES (:d, 0, :c)"),
            {"d": doc, "c": rule},
        )
        gone = "99-99-99-16. Gone."
        cited = [{"n": 1, "kind": "document", "title": "Test code", "snippet": rule[:300]},
                 {"n": 2, "kind": "document", "title": "Gone", "snippet": gone}]  # fmt: skip
        context = judge.labelled_context(cited, c)
        tx.rollback()
    assert context == f"[1] (Test code) {rule}\n\n[2] (Gone) {gone}"


def test_an_agent_answer_is_judged_on_what_its_tools_returned(monkeypatch):
    from tests.test_agent import BOND, ScriptedAgent, ask, use

    monkeypatch.setattr(retrieval, "hybrid", lambda conn, q, vec, k: [BOND])
    answer = [{"text": "A smaller bond under two thousand feet [1]."}]
    bedrock = ScriptedAgent([use("search_regulations", query="43-02-03-15"), answer])
    body = ask(monkeypatch, bedrock, "Is there an exception for shallow wells?")
    with main.engine.connect() as conn:
        context = judge.traced_context(conn, body["trace_id"])
    assert context == f"[1] (NDAC 43-02-03) {BOND['content']}"
