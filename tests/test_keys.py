"""API keys: a daily quota per key, one shared by callers without a key (api/keys.py)."""

import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

from api import history, keys, main

client = TestClient(main.app)


def new_key(per_day: int = 5) -> tuple[str, str]:
    name = f"test-{uuid.uuid4().hex[:8]}"
    return name, keys.create(main.engine, name, per_day)


def status_of(authorization: str | None) -> int:
    try:
        keys.charge(main.engine, authorization)
    except HTTPException as e:
        return e.status_code
    return 200


def test_a_key_has_its_own_daily_quota():
    name, key = new_key(per_day=2)
    assert keys.charge(main.engine, f"Bearer {key}") == name
    assert keys.charge(main.engine, f"bearer {key}") == name  # the scheme in any case
    with pytest.raises(HTTPException) as e:
        keys.charge(main.engine, f"Bearer {key}")
    assert e.value.status_code == 429 and 0 < int(e.value.headers["Retry-After"]) <= 86401
    assert keys.charge(main.engine, None) == keys.ANONYMOUS  # nobody else is held back


def test_a_key_that_is_not_valid_gets_401_not_the_shared_quota():
    name, key = new_key()
    for authorization in ("Bearer br_not-a-key", f"Basic {key}", key, "Bearer "):
        assert status_of(authorization) == 401, authorization
    assert keys.revoke(main.engine, name) and not keys.revoke(main.engine, name)
    assert status_of(f"Bearer {key}") == 401
    with main.engine.connect() as c:  # only the hash is kept
        assert not c.execute(text("SELECT 1 FROM api_keys WHERE key_sha256 = :k"), {"k": key}).all()


def test_callers_without_a_key_share_one_quota(monkeypatch):
    with main.engine.connect() as c:
        used = c.execute(
            text(f"SELECT coalesce(max(requests), 0) FROM api_usage WHERE caller = :a "
                 f"AND day = {keys.TODAY}"),
            {"a": keys.ANONYMOUS},
        ).scalar_one()  # fmt: skip
    monkeypatch.setattr(keys, "ANONYMOUS_PER_DAY", used + 1)
    assert status_of(None) == 200 and status_of(None) == 429
    name, key = new_key()
    assert status_of(f"Bearer {key}") == 200  # a key has its own


def test_ask_is_charged_and_a_keys_conversations_are_its_own(monkeypatch):
    calls = []  # the history each model call sees

    def fake_generate(prompt, max_tokens=512, history=(), step=None):
        calls.append(list(history))
        return "Coteau spud 2 wells [1]."

    monkeypatch.setattr(main, "classify_route", lambda q, history=(): "SQL")
    monkeypatch.setattr(
        main, "query_database", lambda q, history=(): ("SELECT 2 AS n", ["n"], [(2,)])
    )
    monkeypatch.setattr(main, "generate", fake_generate)
    name, key = new_key()
    session = uuid.uuid4().hex
    asked = {"question": "How many wells did Coteau spud in 2019?", "session_id": session}

    r = client.post("/ask", json=asked, headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200
    assert history.load(main.engine, f"{name}:{session}") and not history.load(main.engine, session)
    # the same conversation id without the key: a conversation of its own, no earlier turns
    client.post("/ask", json=asked | {"question": "And in 2020?"})
    assert [m["role"] for m in calls[-1]] == ["user", "assistant", "tool"]

    assert client.post("/ask", json=asked, headers={"Authorization": "Bearer x"}).status_code == 401
    monkeypatch.setattr(keys, "ANONYMOUS_PER_DAY", 0)
    r = client.post("/ask", json={"question": "How many wells?"})
    assert r.status_code == 429 and "Retry-After" in r.headers and len(calls) == 2
