"""Chat history: follow-ups see earlier turns, tool calls are kept, long ones get summarized."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import text

from api import history, main, router


def test_ask_with_a_session_sends_earlier_turns_and_saves_tool_calls(monkeypatch):
    calls = []  # (prompt, history) of every LLM call

    def fake_generate(prompt, max_tokens=512, history=(), step=None):
        calls.append((prompt, list(history)))
        return "Coteau spud 2 wells [1]."

    monkeypatch.setattr(main, "classify_route", lambda q, history=(): "SQL")
    monkeypatch.setattr(
        main, "query_database", lambda q, history=(): ("SELECT 2 AS n", ["n"], [(2,)])
    )
    monkeypatch.setattr(main, "generate", fake_generate)
    client, session = TestClient(main.app), uuid.uuid4().hex

    for q in ("How many wells did Coteau spud in 2019?", "And in 2020?"):
        body = client.post("/ask", json={"question": q, "session_id": session}).json()
        assert body["answered"]

    # the second turn's answer call sees the whole first turn, then its own question and tool call
    roles = [m["role"] for m in calls[1][1]]
    assert roles == ["user", "assistant", "tool", "assistant", "user", "assistant", "tool"]
    assert calls[1][1][0]["content"] == "How many wells did Coteau spud in 2019?"
    assert calls[1][1][1]["tool_calls"][0]["function"]["arguments"] == {"sql": "SELECT 2 AS n"}

    saved = history.load(main.engine, session)
    first, last = saved[3], saved[-1]  # the answers: only the newest keeps the sources it cites
    assert len(saved) == 8 and last["content"] == body["answer"] and "citations" not in first
    assert [(c["n"], c["snippet"]) for c in last["citations"]] == [(1, "SELECT 2 AS n")]
    assert not any(router.SYSTEM_PROMPT in str(m) for m in saved)

    # no session: nothing stored, nothing earlier sent
    client.post("/ask", json={"question": "And in 2021?"})
    assert [m["role"] for m in calls[-1][1]] == ["user", "assistant", "tool"]


def test_idle_conversations_expire():
    old, new = uuid.uuid4().hex, uuid.uuid4().hex
    history.save(main.engine, old, [{"role": "user", "content": "hi"}])
    with main.engine.begin() as c:
        c.execute(
            text("""
                UPDATE chat_sessions SET updated_at = now() - :age - interval '1 minute'
                WHERE session_id = :id
            """),
            {"age": history.EXPIRE_AFTER, "id": old},
        )
    assert history.load(main.engine, old) == []  # expired: never sent to the model
    history.save(main.engine, new, [{"role": "user", "content": "hello"}])  # any save prunes
    with main.engine.connect() as c:
        ids = c.execute(
            text("SELECT session_id FROM chat_sessions WHERE session_id IN (:a, :b)"),
            {"a": old, "b": new},
        ).scalars()
    assert list(ids) == [new]


def test_compact_keeps_the_last_turns_and_summarizes_the_rest(monkeypatch):
    prompts = []
    monkeypatch.setattr(
        history, "generate", lambda p, n, step: prompts.append(p) or "Coteau, 2019."
    )
    messages = []
    for i in range(10):  # 4 messages a turn
        messages.append({"role": "user", "content": f"question {i}"})
        history.record_tool(messages, "query_database", {"sql": f"SELECT {i}"}, str(i))
        messages.append({"role": "assistant", "content": f"answer {i}"})

    assert history.compact(messages[:28]) == messages[:28]  # short enough: untouched
    compacted = history.compact(messages)
    assert compacted[0]["content"].endswith("Coteau, 2019.")
    assert compacted[1:] == messages[-20:]  # whole turns, starting at a question
    assert (
        "question 0" in prompts[0] and "SELECT 4" in prompts[0] and "question 5" not in prompts[0]
    )


def test_bedrock_messages_alternate_roles_and_spell_out_tool_calls():
    messages = [{"role": "user", "content": "how many?"}]
    history.record_tool(messages, "query_database", {"sql": "SELECT 2"}, "n\n2")
    messages.append({"role": "user", "content": "answer it"})
    assert router.bedrock_messages(messages) == [
        {"role": "user", "content": [{"text": "how many?"}]},
        {"role": "assistant", "content": [{"text": 'Called query_database: {"sql": "SELECT 2"}'}]},
        {
            "role": "user",
            "content": [{"text": "Result of query_database:\nn\n2"}, {"text": "answer it"}],
        },
    ]
