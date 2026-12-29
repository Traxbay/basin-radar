"""Week 4 trial: the model chooses the tools, instead of the fixed pipeline in api/main.py.

/ask runs this when a request sets "agent": true (the page never does), so the two can be
measured side by side on the live site with the same eval. Qwen3 on Bedrock gets three tools
through the Converse API's tool use: query_database (today's SQL step, with its guards),
search_regulations (hybrid search) and lookup_well. The fixed answers (the flaring time limit,
named wells) still come first, and the read-only role and the invented-filter check stay inside
query_database.
"""

import time

from api import history, main
from api.main import ANSWER_RULES, API_NUMBER, NOT_FOUND, REFUSAL, AskResponse, Citation
from api.router import SYSTEM_PROMPT, bedrock_messages, format_table, jsonable, query_database
from ingest import ai, trace

MAX_CALLS = 4  # model calls per question: up to 3 rounds of tool calls, then the answer
LOOK_IT_UP = (
    "Look this up with the tools before you answer, even if an earlier turn already said it, and "
    f"answer only from what they return. If no tool could have it, reply with exactly {REFUSAL}."
)

SYSTEM = f"""{SYSTEM_PROMPT}

Look up every fact with the tools, even one an earlier turn mentioned, and answer from what they
return. Write each tool input so it stands on its own: replace "that operator", "it" or "there"
with the name, section number, county or year the conversation gave it. Use query_database for
numbers and facts about wells, operators, permits and production, search_regulations for rules,
requirements, deadlines and definitions, lookup_well for one well named in the question, and
both kinds when a question needs both. The data is historical: it cannot forecast. Make at most
{MAX_CALLS - 1} rounds of tool calls, then answer.

The tool results are the numbered context. {ANSWER_RULES}"""


def tool(name: str, description: str, field: str, about: str) -> dict:
    schema = {"type": "object", "properties": {field: {"type": "string", "description": about}},
              "required": [field]}  # fmt: skip
    return {"toolSpec": {"name": name, "description": description,
                         "inputSchema": {"json": schema}}}  # fmt: skip


TOOLS = [
    tool("query_database",
         "Answers one question from the tables of North Dakota wells, operators, permits and "
         "monthly production. Returns the SQL it ran and the rows.",
         "question", "One data question, with every name, county and year written out"),
    tool("search_regulations",
         "Searches North Dakota oil and gas law (NDCC 38-08, NDAC 43-02-03) and NDIC Order "
         "24665. Returns the best-matching passages.",
         "query", "A section number, or the rule described in words"),
    tool("lookup_well",
         "Looks up one well by name (such as Aamodt 3-31H) or API number. Returns its record, "
         "or the closest names if none matches exactly.",
         "well", "The well's name or API number"),
]  # fmt: skip


def answer(question: str, k: int, messages: list[dict]) -> AskResponse:
    """messages: the conversation, ending with this question. The tool calls made here, with
    their results, are appended to it, as the pipeline appends its own."""
    if found := main.shortcut(question, messages):
        return found
    # Earlier turns as questions and answers only. Shown earlier tool calls as text, the agent
    # answered from their results without looking anything up, and once wrote a call out as
    # text instead of making it (the Week 4 eval, docs/agent-memo.md).
    said = [m for m in messages if m["role"] != "tool" and not m.get("tool_calls")]
    convo = bedrock_messages(said)  # this question last
    citations: list[Citation] = []
    used: set[str] = set()
    for calls_made in range(1, MAX_CALLS + 1):
        reply = converse(convo)
        calls = [b["toolUse"] for b in reply if "toolUse" in b]
        if not calls and calls_made == 1:
            # An answer it didn't look up has no sources: ask again, with a reminder.
            # ponytail: Converse's toolChoice "any" saves this call on models that support it
            last = convo[-1]  # this question; replaced, so the trace keeps what was first sent
            convo[-1] = {**last, "content": [*last["content"], {"text": LOOK_IT_UP}]}
            continue
        convo.append({"role": "assistant", "content": reply})
        if not calls:
            break
        if calls_made == MAX_CALLS:  # no model call left to read what the tools would return
            return AskResponse(
                answer=f"The radar couldn't finish this question within {MAX_CALLS} model calls.",
                answered=False, route=route_of(used), citations=citations,
            )  # fmt: skip
        results = []
        for call in calls:
            used.add(call["name"])
            found = run_tool(call["name"], call.get("input") or {}, k, messages, citations)
            results.append({"toolResult": {"toolUseId": call["toolUseId"],
                                           "content": [{"text": found}]}})  # fmt: skip
        convo.append({"role": "user", "content": results})
    text = "".join(b["text"] for b in reply if "text" in b).strip()
    if not text or REFUSAL in text or not citations:  # nothing it found backs an answer
        return AskResponse(answer=NOT_FOUND, answered=False, route=route_of(used), citations=[])
    return AskResponse(
        answer=main.tidy_citations(text), answered=True, route=route_of(used), citations=citations
    )


def converse(convo: list[dict]) -> list[dict]:
    """One model call with the tools on offer: the reply's text and tool-use blocks."""
    from botocore.exceptions import BotoCoreError, ClientError

    sent = [{"role": "system", "content": SYSTEM}, *convo]
    t0 = time.perf_counter()
    try:
        r = ai.bedrock().converse(
            modelId=ai.BEDROCK_MODEL,
            system=[{"text": SYSTEM}],
            messages=convo,
            toolConfig={"tools": TOOLS},
            inferenceConfig={"maxTokens": 700, "temperature": 0},
        )
    except (BotoCoreError, ClientError) as e:  # e.g. a model without tool use: a 502 that says so
        trace.model("agent", ai.BEDROCK_MODEL, t0, sent, f"failed: {e}")
        raise RuntimeError(f"Bedrock unavailable: {e}") from None
    # Only text and tool calls go back to the model: not reasoning blocks, if a model sends any,
    # nor an empty text block, which Converse rejects as blank in a later request.
    reply = [b for b in r["output"]["message"]["content"] if b.get("text") or "toolUse" in b]
    usage = r.get("usage", {})
    trace.model("agent", ai.BEDROCK_MODEL, t0, sent, reply, usage.get("inputTokens"),
                usage.get("outputTokens"))  # fmt: skip
    return reply


def run_tool(name: str, args: dict, k: int, messages: list[dict], cites: list[Citation]) -> str:
    """Run one tool call and return what the model sees. What it found is numbered on from the
    citations so far, and recorded in the conversation as the pipeline records its tools."""
    n = len(cites) + 1
    if name == "search_regulations":
        query = str(args.get("query", ""))
        rows = main.search_documents(query, k)
        stored = "\n".join(f"({r['title']}) {r['content'][:300]}" for r in rows)  # as pipeline
        history.record_tool(messages, name, {"query": query}, stored or "no documents found")
        for i, r in enumerate(rows):
            cites.append(
                Citation(n=n + i, kind="document", document_id=r["document_id"],
                         title=r["title"], source_url=r["source_url"],
                         score=round(r["score"], 3), snippet=r["content"][:300])
            )  # fmt: skip
        found = [f"[{n + i}] ({r['title']}) {r['content']}" for i, r in enumerate(rows)]
        return "\n\n".join(found) or "No passages found."
    if name == "query_database":
        q = str(args.get("question", ""))
        result = query_database(q, history=messages)
        if result is None:
            history.record_tool(messages, name, {"question": q}, "no query could answer this")
            return "No query could answer this from the tables."
        sql, cols, rows = result
        table = format_table(cols, rows)
        history.record_tool(messages, name, {"sql": sql}, table)
        if not rows:
            return f"This query returned no rows:\n{sql}"
        cites.append(Citation(n=n, kind="database", title=f"Database query ({len(rows)} rows)",
                              snippet=sql, columns=cols, rows=jsonable(rows)))  # fmt: skip
        return f"[{n}] DATABASE RESULT of this query:\n{sql}\nResult ({len(rows)} rows):\n{table}"
    if name == "lookup_well":
        well = str(args.get("well", ""))
        t0 = time.perf_counter()
        api = API_NUMBER.search(well)
        cols, rows, sql, exact = main.lookup_well(
            ("api", "".join(api.groups())) if api else ("name", well)
        )
        table = format_table(cols, rows)
        history.record_tool(messages, name, {"well": well}, table)
        trace.tool("lookup_well", t0, {"well": well}, table)
        if not rows:
            return f"No well matches {well!r}."
        cites.append(Citation(n=n, kind="database", title=f"Well records ({len(rows)})",
                              snippet=sql, columns=cols, rows=jsonable(rows)))  # fmt: skip
        closest = "" if exact else " (no exact match: the closest names)"
        return f"[{n}] WELL RECORDS{closest}:\n{table}"
    return f"There is no tool named {name!r}."


def route_of(used: set[str]) -> str:
    """The pipeline's route names for the tools the agent chose."""
    data = bool(used & {"query_database", "lookup_well"})
    docs = "search_regulations" in used
    return "HYBRID" if data and docs else "SQL" if data else "DOCS" if docs else "NONE"
