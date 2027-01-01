"""Traces: each /ask saves its model and tool calls; feedback and /stats read them back."""

import io
import json
import time
import uuid

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from api import main, retrieval, router
from ingest import ai, trace

client = TestClient(main.app)


class ScriptedBedrock:
    """Answers the radar's three prompts in turn, with token counts like Bedrock's."""

    def converse(self, **kw):
        prompt = kw["messages"][-1]["content"][-1]["text"]
        if prompt.startswith("Classify the question"):
            reply = "HYBRID"
        elif prompt.startswith("Write ONE PostgreSQL SELECT"):
            reply = "SELECT count(*) AS wells FROM wells"
        else:
            reply = "The database holds the wells counted in [1]."
        return {
            "output": {"message": {"content": [{"text": reply}]}},
            "usage": {"inputTokens": 1000, "outputTokens": 10},
        }

    def invoke_model(self, **kw):
        body = {"embedding": [0.1] * ai.EMBED_DIM, "inputTextTokenCount": 12}
        return {"body": io.BytesIO(json.dumps(body).encode())}


def saved(**where) -> dict:
    (column, value), = where.items()  # fmt: skip
    with main.engine.connect() as c:
        row = c.execute(text(f"SELECT * FROM traces WHERE {column} = :v"), {"v": value})
        return dict(row.mappings().one())


def test_ask_traces_every_model_and_tool_call(monkeypatch):
    monkeypatch.setattr(ai, "PROVIDER", "bedrock")
    monkeypatch.setattr(ai, "bedrock", lambda: ScriptedBedrock())
    chunk = {"id": 1, "document_id": 1, "title": "NDAC 43-02-03", "source_url": None,
             "content": "43-02-03-60.2. Flaring exemption.", "score": 0.81}  # fmt: skip
    monkeypatch.setattr(retrieval, "hybrid", lambda conn, q, vec, k: [chunk])
    question = "How many wells are in the database, and what does section 43-02-03-60.2 say?"
    body = client.post("/ask", json={"question": question}).json()
    assert body["answered"] and body["trace_id"]

    t = saved(id=body["trace_id"])
    assert (t["question"], t["route"], t["answered"]) == (question, "HYBRID", True)
    assert t["error"] is None
    steps = t["steps"]
    assert [s["step"] for s in steps] == [
        "route", "sql", "run_sql", "embed", "search_documents", "answer"
    ]  # fmt: skip
    assert steps[0]["input"][0] == {"role": "system", "content": router.SYSTEM_PROMPT}
    assert steps[2]["input"] == {"sql": "SELECT count(*) AS wells FROM wells"}
    assert steps[3]["model"] == ai.BEDROCK_EMBED_MODEL and steps[3]["input_tokens"] == 12
    assert steps[4]["output"] == [{"title": "NDAC 43-02-03", "score": 0.81,
                                   "text": "43-02-03-60.2. Flaring exemption."}]  # fmt: skip
    # three Qwen3 calls of 1000 in / 10 out tokens, one 12-token Titan embedding
    qwen_in, qwen_out = trace.PRICES[ai.BEDROCK_MODEL]
    titan = trace.PRICES[ai.BEDROCK_EMBED_MODEL][0]
    expected = (3 * (1000 * qwen_in + 10 * qwen_out) + 12 * titan) / 1e6
    assert t["cost_usd"] == pytest.approx(expected)
    assert all(s["ms"] >= 0 for s in steps) and t["latency_ms"] >= sum(s["ms"] for s in steps)
    assert "4. embed  model" in trace.show(t)

    ok = client.post("/feedback", json={"trace_id": t["id"], "rating": -1})
    assert ok.status_code == 204 and saved(id=t["id"])["feedback"] == -1
    assert client.post("/feedback", json={"trace_id": "0" * 16, "rating": 1}).status_code == 404
    assert client.post("/feedback", json={"trace_id": t["id"], "rating": 5}).status_code == 422

    routes = {r["route"]: r for r in client.get("/stats").json()["routes"]}
    assert routes["HYBRID"]["thumbs_down"] >= 1 and routes["HYBRID"]["cost_per_1000_usd"] > 0
    assert routes["all"]["requests"] >= routes["HYBRID"]["requests"] >= 1
    assert routes["HYBRID"]["p95_ms"] >= routes["HYBRID"]["p50_ms"] >= 0


def test_a_failed_request_is_traced_with_the_step_that_failed(monkeypatch):
    class DeniedBedrock:  # what the $10 budget action does to the Lambda
        def converse(self, **kw):
            error = {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}
            raise ClientError(error, "Converse")

    monkeypatch.setattr(ai, "PROVIDER", "bedrock")
    monkeypatch.setattr(ai, "bedrock", lambda: DeniedBedrock())
    session = uuid.uuid4().hex
    question = "Which county produced the most oil in 2024?"
    r = client.post("/ask", json={"question": question, "session_id": session})
    assert r.status_code == 502

    t = saved(session_id=session)
    assert t["route"] is None and t["answered"] is None
    assert t["error"].startswith("502: model service unavailable: Bedrock unavailable:")
    assert [(s["step"], s["output"][:7]) for s in t["steps"]] == [("route", "failed:")]
    assert "AccessDeniedException" in t["steps"][0]["output"]


def test_a_trace_that_cannot_be_saved_never_fails_the_request():
    unreachable = create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none")
    with trace.Trace(unreachable, "How many wells?") as t:
        trace.tool("lookup_well", time.perf_counter(), {"value": "x"}, "no match")
    trace.tool("lookup_well", time.perf_counter(), {"value": "y"}, "")  # no trace open: dropped
    assert not t.saved and [s["input"] for s in t.steps] == [{"value": "x"}]


@pytest.mark.parametrize("table", ["traces", "chat_sessions", "api_keys", "api_usage"])
def test_model_written_sql_cannot_read_conversations_traces_or_keys(table):
    with pytest.raises(DBAPIError, match="permission denied"):
        router.run_readonly(f"SELECT * FROM {table}")


def test_thumbs_down_answers_become_eval_test_cases():
    run = uuid.uuid4().hex[:8]
    rows = [  # (id, session, minutes ago, question, route, answered, error, feedback)
        (f"{run}a", None, 9, f"{run} How deep is Aamodt 3-31H?", "SQL", True, None, -1),
        (f"{run}b", run, 8, f"{run} Which well is the deepest?", "SQL", True, None, None),
        (f"{run}c", run, 7, f"{run} Who operates it?", None, None, "502: down", None),
        (f"{run}d", run, 6, f"{run} When was it spudded?", "DOCS", False, None, -1),
    ]
    with main.engine.begin() as c:
        for id_, session, ago, q, route, answered, error, feedback in rows:
            c.execute(text("""INSERT INTO traces (id, created_at, session_id, question, route,
                    answered, error, latency_ms, cost_usd, steps, feedback)
                VALUES (:id, now() - make_interval(mins => :ago), :s, :q, :r, :a, :e, 1, 0,
                    '[]', :f)"""),
                {"id": id_, "ago": ago, "s": session, "q": q, "r": route, "a": answered,
                 "e": error, "f": feedback})  # fmt: skip
        cases = [case for case in trace.test_cases(c) if run in json.dumps(case)]
    assert cases == [
        {"style": "feedback", "q": f"{run} How deep is Aamodt 3-31H?", "route": "SQL",
         "answerable": True, "sources": []},
        {"about": f"thumbs down, trace {run}d", "turns": [  # the failed turn isn't in history
            {"q": f"{run} Which well is the deepest?", "route": "SQL", "answerable": True},
            {"q": f"{run} When was it spudded?", "route": "DOCS", "answerable": True}]},
    ]  # fmt: skip
