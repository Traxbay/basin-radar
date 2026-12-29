"""The Week 4 agent: the model picks the tools; the fixed answers and the guards still hold."""

import uuid

from fastapi.testclient import TestClient

from api import agent, history, main, retrieval
from eval import judge
from ingest import ai
from tests.test_trace import ScriptedBedrock, saved

client = TestClient(main.app)
BOND = {"id": 1, "document_id": 1, "title": "NDAC 43-02-03", "source_url": None, "score": 0.8,
        "content": "43-02-03-15. Bond and transfer of wells. " + "Bond rules. " * 40
        + "Wells under two thousand feet may have a smaller bond."}  # fmt: skip


class ScriptedAgent:
    """Bedrock for the agent: its calls (tools on offer) get the scripted replies in turn, the
    SQL step gets `sql`, and embeddings are constant."""

    invoke_model = ScriptedBedrock.invoke_model

    def __init__(self, replies, sql="SELECT count(*) AS wells FROM wells"):
        self.replies, self.sql, self.calls = list(replies), sql, []

    def converse(self, **kw):
        if "toolConfig" in kw:
            self.calls.append(list(kw["messages"]))  # as sent: the agent appends to its list
            content = self.replies.pop(0)
        else:
            content = [{"text": self.sql}]
        return {"output": {"message": {"role": "assistant", "content": content}},
                "usage": {"inputTokens": 1000, "outputTokens": 10}}  # fmt: skip


def use(name: str, **args) -> list[dict]:
    return [{"toolUse": {"toolUseId": f"call-{name}", "name": name, "input": args}}]


def ask(monkeypatch, bedrock, question, earlier=()) -> dict:
    monkeypatch.setattr(ai, "PROVIDER", "bedrock")
    monkeypatch.setattr(ai, "bedrock", lambda: bedrock)
    session = uuid.uuid4().hex
    history.save(main.engine, session, list(earlier))
    body = {"question": question, "session_id": session, "agent": True}
    return client.post("/ask", json=body).json() | {"session": session}


def test_a_follow_up_searches_in_the_agents_own_words(monkeypatch):
    search = use("search_regulations", query="43-02-03-15 bond exception for shallow wells")
    bedrock = ScriptedAgent([
        [{"text": ""}, *search],  # a blank text block: Converse would reject it sent back
        [{"text": "Yes: wells under two thousand feet may have a smaller bond [1]."}],
    ])  # fmt: skip
    searched = []
    monkeypatch.setattr(retrieval, "hybrid", lambda c, q, v, k: searched.append(q) or [BOND])
    searched_before = [{"function": {"name": "search_regulations", "arguments": {"query": "bond"}}}]
    earlier = [{"role": "user", "content": "What bond must a company post before drilling?"},
               {"role": "assistant", "content": "", "tool_calls": searched_before},
               {"role": "tool", "tool_name": "search_regulations", "content": "(NDAC) bonds..."},
               {"role": "assistant", "content": "Fifty thousand dollars a well [1]."}]  # fmt: skip
    body = ask(monkeypatch, bedrock, "Is there an exception for shallow wells?", earlier)

    assert body["answered"] and body["route"] == "DOCS"
    assert searched == ["43-02-03-15 bond exception for shallow wells"]  # not the bare follow-up
    assert body["citations"][0]["snippet"] == BOND["content"][:300]
    first, second = bedrock.calls  # the earlier turn, then the whole passage the tool found
    assert first[0]["content"][0]["text"] == earlier[0]["content"]
    assert [m["role"] for m in first] == ["user", "assistant", "user"]  # no earlier tool calls
    assert "search_regulations" not in str(first)
    assert second[-2] == {"role": "assistant", "content": search}
    assert second[-1]["content"][0]["toolResult"]["content"][0]["text"] == (
        f"[1] (NDAC 43-02-03) {BOND['content']}")  # fmt: skip
    t = saved(id=body["trace_id"])
    assert t["route"] == "AGENT" and body["cost_usd"] == round(t["cost_usd"], 6) > 0
    assert [s["step"] for s in t["steps"]] == ["agent", "embed", "search_documents", "agent"]
    stored = history.load(main.engine, body["session"])
    assert [m["role"] for m in stored[4:]] == ["user", "assistant", "tool", "assistant"]


def test_a_follow_up_can_cite_the_sources_of_the_previous_answer(monkeypatch):
    site = BOND | {"id": 2, "content": "43-02-03-19. Site construction."}
    monkeypatch.setattr(retrieval, "hybrid", lambda c, q, v, k: [site, BOND])
    bedrock = ScriptedAgent([
        use("search_regulations", query="well bond"),
        [{"text": "A bond is posted before drilling [2]."}],
        use("search_regulations", query="bond amount"),  # the follow-up looks something up
        [{"text": "Fifty thousand dollars [2], set by the commission [4]."}],
        [{"text": "Yes: wells under two thousand feet [3]."}],  # this one needs no lookup
    ])  # fmt: skip
    body = ask(monkeypatch, bedrock, "What bond must a company post before drilling?")
    assert [c["n"] for c in body["citations"]] == [1, 2] and "text" not in body["citations"][1]

    def follow_up(question: str) -> dict:
        req = {"question": question, "session_id": body["session"], "agent": True}
        return client.post("/ask", json=req).json()

    # what it found is numbered after the 2 it carried: one list, numbered from 1 again
    amount = follow_up("How much is it?")
    assert amount["answer"] == "Fifty thousand dollars [1], set by the commission [3]."
    assert [(c["n"], c["snippet"]) for c in amount["citations"]] == [
        (1, BOND["content"][:300]), (2, site["content"]), (3, BOND["content"][:300])]  # fmt: skip

    shallow = follow_up("Is there an exception for shallow wells?")
    assert len(bedrock.calls) == 5  # answered in one call: no reminder, no lookup
    sent = bedrock.calls[-1][-1]["content"]  # what it cited, whole, under the numbers it used
    passage = f"(NDAC 43-02-03) {BOND['content']}"
    assert sent[0] == {"text": f"{agent.PREVIOUS}\n\n[1] {passage}\n\n[3] {passage}"}
    assert sent[1] == {"text": "Is there an exception for shallow wells?"}
    assert (shallow["answered"], shallow["route"]) == (True, "DOCS")
    assert shallow["answer"] == "Yes: wells under two thousand feet [1]."
    assert [(c["n"], c["snippet"]) for c in shallow["citations"]] == [(1, BOND["content"][:300])]
    with main.engine.connect() as conn:  # the judge sees the passage too
        assert judge.traced_context(conn, shallow["trace_id"]) == f"[1] {passage}\n\n[3] {passage}"
    answers = [m for m in history.load(main.engine, body["session"]) if m["role"] == "assistant"
               and not m.get("tool_calls")]  # fmt: skip
    assert [bool(m.get("citations")) for m in answers] == [False, False, True]


def test_that_operator_is_queried_by_the_name_an_earlier_answer_gave(monkeypatch):
    sql = ("SELECT count(*) AS wells FROM wells w JOIN operators o ON o.id = w.operator_id "
           "WHERE o.canonical_name ILIKE '%williston%'")  # fmt: skip
    bedrock = ScriptedAgent([
        use("query_database", question="How many wells does Williston Basin Exploration have?"),
        [{"text": "Williston Basin Exploration has the wells counted in [1]."}],
    ], sql=sql)  # fmt: skip
    earlier = [{"role": "user", "content": "Which operator has the most wells in Dunn County?"},
               {"role": "assistant", "content": "Williston Basin Exploration LP [1]."}]  # fmt: skip
    body = ask(monkeypatch, bedrock, "How many wells does that operator have in total?", earlier)
    assert body["answered"] and body["route"] == "SQL"
    assert body["citations"][0]["snippet"] == sql  # not rejected as an invented filter


def test_the_agent_stops_after_max_calls_and_refuses_what_it_cannot_find(monkeypatch):
    looping = ScriptedAgent([use("lookup_well", well="Nowhere 1-1H")] * agent.MAX_CALLS)
    body = ask(monkeypatch, looping, "Which well is the oldest?")
    assert not body["answered"] and len(looping.calls) == agent.MAX_CALLS
    stored = history.load(main.engine, body["session"])  # the last call's tools never ran
    assert [m["role"] for m in stored].count("tool") == agent.MAX_CALLS - 1

    body = ask(monkeypatch, ScriptedAgent([[{"text": main.REFUSAL}]] * 2), "Oil price next year?")
    assert (body["answered"], body["route"], body["answer"]) == (False, "NONE", main.NOT_FOUND)

    monkeypatch.setattr(ai, "PROVIDER", "ollama")
    assert client.post("/ask", json={"question": "Hi", "agent": True}).status_code == 501


def test_an_answer_it_did_not_look_up_gets_a_reminder_and_never_ships_unsourced(monkeypatch):
    remembered = [{"text": "Coteau Hydrocarbons operates it [1]."}]  # from an earlier answer
    found = (["operator"], [("Coteau Hydrocarbons LLC",)], "SELECT operator FROM wells", True)
    monkeypatch.setattr(main, "lookup_well", lambda by: found)
    bedrock = ScriptedAgent([remembered, use("lookup_well", well="Aamodt 3-31H"),
                             [{"text": "Coteau Hydrocarbons LLC operates it [1]."}]])  # fmt: skip
    body = ask(monkeypatch, bedrock, "Who operates it?")
    assert body["answered"] and body["citations"][0]["rows"] == [["Coteau Hydrocarbons LLC"]]
    first, again, _ = bedrock.calls
    assert first[-1]["content"] == [{"text": "Who operates it?"}]  # as sent, in the trace too
    assert again[-1]["content"][-1] == {"text": agent.LOOK_IT_UP}

    stubborn = ScriptedAgent([remembered, remembered])
    body = ask(monkeypatch, stubborn, "Who operates it?")
    assert (body["answered"], body["answer"], len(stubborn.calls)) == (False, main.NOT_FOUND, 2)


def test_the_fixed_answers_still_come_first(monkeypatch):
    fixed = main.AskResponse(answer="One year [1].", answered=True, route="DOCS", citations=[])
    monkeypatch.setattr(main, "answer_flaring_duration", lambda q: fixed)
    untouched = ScriptedAgent([])
    body = ask(monkeypatch, untouched, "How long can a well flare its gas?")
    assert body["answer"] == "One year [1]." and untouched.calls == []
