"""The MCP server (api/mcp.py): the handshake, the tool list and tool calls."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import text

from api import agent, keys, main, mcp

client = TestClient(main.app)


def rpc(method: str, params: dict | None = None, **headers) -> dict:
    body = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}
    r = client.post("/mcp", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_handshake_and_the_tool_list():
    hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}
    result = rpc("initialize", hello)["result"]
    assert result["protocolVersion"] == "2025-06-18" and result["capabilities"] == {"tools": {}}
    later = rpc("initialize", hello | {"protocolVersion": "2031-01-01"})["result"]
    assert later["protocolVersion"] == mcp.VERSIONS[0]  # one we speak; the client decides
    notice = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert client.post("/mcp", json=notice).status_code == 202
    assert rpc("server/discover")["error"]["code"] == -32601  # 2026-07-28 clients fall back
    tools = rpc("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["query_database", "search_regulations", "lookup_well"]
    assert client.get("/mcp").status_code == 405
    batch = client.post("/mcp", json=[notice, {"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert batch.json() == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
    assert client.post("/mcp", json=3).json()["error"]["code"] == -32600


def test_a_tool_call_is_charged_traced_and_numbered(monkeypatch):
    well = f"Test {uuid.uuid4().hex[:8]} 1-2H"
    found = (["well_name", "county"], [(well, "McKenzie")], "SELECT ...", True)
    monkeypatch.setattr(main, "lookup_well", lambda identifier: found)
    name = "test-" + uuid.uuid4().hex[:8]
    key = keys.create(main.engine, name, 5)

    call = {"name": "lookup_well", "arguments": {"well": well}}
    result = rpc("tools/call", call, Authorization=f"Bearer {key}")["result"]
    assert not result["isError"] and result["content"][0]["text"].startswith("[1] WELL RECORDS")
    with main.engine.connect() as c:
        route, answered = c.execute(
            text("SELECT route, answered FROM traces WHERE question LIKE :q"), {"q": f"%{well}%"}
        ).one()
        used = c.execute(text("SELECT requests FROM api_usage WHERE caller = :n"), {"n": name})
        assert (route, answered, used.scalar_one()) == ("MCP", True, 1)

    assert rpc("tools/call", {"name": "drop_table", "arguments": {}})["error"]["code"] == -32602
    assert rpc("tools/call", {"name": "lookup_well"})["error"]["code"] == -32602  # no well
    bad = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    assert client.post("/mcp", json=bad, headers={"Authorization": "Bearer x"}).status_code == 401


def test_a_used_up_quota_and_a_model_outage_are_told_to_the_model(monkeypatch):
    def down(q, history=()):
        raise RuntimeError("LLM unavailable: test")

    monkeypatch.setattr(agent, "query_database", down)
    call = {"name": "query_database", "arguments": {"question": f"outage {uuid.uuid4().hex}"}}
    result = rpc("tools/call", call)["result"]
    assert result["isError"] and "unavailable" in result["content"][0]["text"]
    with main.engine.connect() as c:  # the outage is in /stats as an error
        error = c.execute(
            text("SELECT error FROM traces WHERE question LIKE :q"),
            {"q": f"%{call['arguments']['question']}%"},
        ).scalar_one()
    assert error.startswith("RuntimeError")

    monkeypatch.setattr(keys, "ANONYMOUS_PER_DAY", 0)
    result = rpc("tools/call", call)["result"]
    assert result["isError"] and "limit" in result["content"][0]["text"]
