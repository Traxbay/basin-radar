"""MCP server: the agent's three tools (api/agent.py), for any MCP client such as Claude.

Streamable HTTP without sessions: each POST /mcp carries one JSON-RPC message, or a batch,
and gets its reply as JSON; GET has no event stream to offer (405). It speaks the initialize
handshake (protocol 2024-11-05 to 2025-11-25). Clients of the 2026-07-28 protocol probe
server/discover first, get "method not found" and fall back to the handshake.
A tool call counts against the caller's daily quota like a question to /ask (api/keys.py), and
is traced with route MCP.
ponytail: tools only; add resources or prompts when a client needs them.
"""

import json
from functools import cache
from types import SimpleNamespace
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Body, Header, HTTPException
from fastapi.responses import JSONResponse, Response

from api import agent, keys, main
from ingest import trace
from ingest.dataset import D

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # newest first
INSTRUCTIONS = (
    f"{D['region']} oil and gas: query_database and lookup_well read the state's well, operator, "
    "permit and production records; search_regulations reads its oil and gas rules. Each result "
    "numbers what it found: cite those numbers, and answer only from what the tools return."
)
K = main.AskRequest.model_fields["k"].default  # passages per search, as /ask

router = APIRouter()


@cache  # on first use: api/agent.py can be half-imported when this module is
def tools() -> list[dict]:
    return [
        {"name": t["toolSpec"]["name"], "description": t["toolSpec"]["description"],
         "inputSchema": t["toolSpec"]["inputSchema"]["json"],
         "annotations": {"readOnlyHint": True}}  # they only read
        for t in agent.TOOLS
    ]  # fmt: skip


@router.post("/mcp")
def mcp(body: Annotated[Any, Body()], authorization: str | None = Header(None)):
    if isinstance(body, list):  # a batch (protocol 2025-03-26)
        replies = [r for r in (reply(m, authorization) for m in body) if r]
    else:
        replies = reply(body, authorization)
    return JSONResponse(replies) if replies else Response(status_code=202)


@router.get("/mcp")
@router.delete("/mcp")
def no_stream():
    return Response(status_code=405, headers={"Allow": "POST"})


def ok(id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": id, "result": result}


def error(id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}


def text_result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def reply(msg, authorization: str | None) -> dict | None:
    """The answer to one JSON-RPC message; None for a notification, which gets none."""
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        return error(None, -32600, "not a JSON-RPC request")
    if "id" not in msg:  # notifications/initialized, notifications/cancelled, ...
        return None
    id, method, params = msg["id"], msg["method"], msg.get("params") or {}
    if method == "initialize":
        if authorization:  # a bad key fails when the client connects, not at its first call
            with main.engine.connect() as c:
                keys.caller(c, authorization)
        asked = params.get("protocolVersion")
        return ok(id, {
            "protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "basin-radar", "version": main.app.version},
            "instructions": INSTRUCTIONS,
        })  # fmt: skip
    if method == "ping":
        return ok(id, {})
    if method == "tools/list":
        return ok(id, {"tools": tools()})
    if method != "tools/call":
        return error(id, -32601, f"method not found: {method}")
    tool = next((t for t in tools() if t["name"] == params.get("name")), None)
    if tool is None:
        return error(id, -32602, f"unknown tool: {params.get('name')!r}")
    field = tool["inputSchema"]["required"][0]
    args = params.get("arguments") or {}
    if not isinstance(args, dict) or not str(args.get(field, "")).strip():
        return error(id, -32602, f"{tool['name']} needs a {field!r} argument")
    try:
        keys.charge(main.engine, authorization)
    except HTTPException as e:
        if e.status_code != 429:
            raise  # 401: the client asks its user for a valid key
        return ok(id, text_result(e.detail, is_error=True))  # the model can tell its user
    call = f"{tool['name']} {json.dumps({field: args[field]}, ensure_ascii=False)}"
    try:
        with trace.Trace(main.engine, call) as t:  # its cost and errors show in /stats
            t.route, cites = "MCP", []
            found = agent.run_tool(tool["name"], {field: args[field]}, K, [], cites)
            t.response = SimpleNamespace(answered=bool(cites), answer=found)
    except (RuntimeError, httpx.HTTPError) as e:  # the models behind query_database and search
        return ok(id, text_result(f"The model service is unavailable: {e}", is_error=True))
    return ok(id, text_result(found))
