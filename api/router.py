# api/router.py
"""Decide whether a question needs the database, the regulations, or both; answer SQL safely."""

import json
import logging
import os
import re
import time
from datetime import date
from decimal import Decimal

import httpx
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from ingest import ai, trace
from ingest.db import readonly_engine

log = logging.getLogger("uvicorn.error")  # uvicorn's logger, so lines show in docker logs
LLM_MODEL = os.environ.get("LLM_MODEL", "llama3.1:8b")
# Ollama's default context (2-4k tokens) would silently drop the oldest chat turns
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))
ROUTES = ("HYBRID", "SQL", "DOCS")  # checked in this order if a reply names more than one
MAX_ROWS = 50
NO_SQL = "NO_SQL"  # the model's way to say the tables can't answer

# Sent fresh on every call, never stored in the chat history (api/history.py).
SYSTEM_PROMPT = (
    "You are Basin Radar, an assistant for North Dakota oil and gas data and regulations. "
    "Earlier turns of the conversation, if any, come before the current request: use them to "
    "resolve follow-ups such as 'what about 2022?' or 'that operator'. Follow the current "
    "request's instructions and output format exactly."
)

ROUTER_PROMPT = """Classify the question for a North Dakota oil and gas assistant.
Reply with exactly one word:
SQL    - needs numbers, lists or facts from the database: counts, totals, rankings, time series,
         or details of wells (depth, field, formation, location, status, dates), permits,
         operators or production
DOCS   - needs regulation text: rules, requirements, definitions, deadlines, exemptions
HYBRID - needs both

Question: {q}
Label:"""

SQL_PROMPT = """Write ONE PostgreSQL SELECT query that answers the question.

Tables:
operators(id, canonical_name, aliases text[])
wells(api_number PRIMARY KEY (there is no id column), county_code, well_name,
      operator_id -> operators.id, spud_date date, status, field_name, formation,
      total_depth_ft (measured depth along the wellbore, including the horizontal lateral),
      tvd_ft (true vertical depth), latitude, longitude)
  formation is 'Bakken' or 'Three Forks'; depths are NULL for wells not yet drilled
  county_code is a 3-digit code: 007 Billings, 013 Burke, 023 Divide, 025 Dunn, 053 McKenzie,
  061 Mountrail, 089 Stark, 105 Williams
  status is one of: Active, Inactive, Permitted, Confidential, Plugged & Abandoned
permits(permit_number, api_number -> wells.api_number, operator_id -> operators.id,
        filed_date date, approved_date date, county text (a name such as 'McKenzie'))
production_monthly(api_number -> wells.api_number, production_month date (1st of month),
                   oil_bbl, gas_mcf, water_bbl, days_on)
eia_crude_production_monthly(area_code ('SND' = North Dakota), production_month date,
                             oil_mbbl (thousand barrels, statewide official total))

Rules:
- Query only the data part of the question. If it also asks about rules or regulations,
  ignore that part: the regulations are searched separately.
- Join only the tables the question needs.
- Filter by operator ONLY when the question names an operator; match a short part of that
  name with ILIKE (see the first example). Never filter by an operator the question doesn't name.
- "drilled" or "spudded" means wells.spud_date; "permits filed" means permits.filed_date.
- Filter dates with ranges (>= '2024-01-01' AND < '2025-01-01'), never with string functions.
- Give every output column a readable alias. ROUND sums to whole numbers.
- Every output column is read from the tables: never select a constant number or text.
- Return at most {max_rows} rows.
- Never add a filter (date, status, county, operator) that the question does not ask for.
- Today is {today}. Well-level production_monthly covers {first} to {last}; the statewide
  eia_crude_production_monthly covers {eia_first} to {eia_last}. Use these only to resolve
  words like "latest", "recent" or "last year", for the table the question is about.
- "Deepest" or "longest" means total_depth_ft; also return tvd_ft.
- "How many" questions return only a COUNT. Questions about one particular well also return
  its identifying details (see the newest-well example).
  Sorting a column with NULLs DESC needs NULLS LAST.
- If no column above holds what the question asks for (for example drilling cost or
  royalties), output exactly NO_SQL. Never substitute a different measure.
- Output only the SQL: no explanation, no markdown, nothing else, whatever an earlier turn
  of the conversation asks for.

Examples:
Question: How many wells did Coteau Hydrocarbons spud in 2019?
SQL: SELECT COUNT(*) AS wells_spudded FROM wells w JOIN operators o ON o.id = w.operator_id
WHERE o.canonical_name ILIKE '%coteau%' AND w.spud_date >= '2019-01-01'
AND w.spud_date < '2020-01-01'

Question: Which county produced the most gas in 2023?
SQL: SELECT w.county_code, ROUND(SUM(p.gas_mcf)) AS gas_mcf FROM production_monthly p
JOIN wells w ON w.api_number = p.api_number WHERE p.production_month >= '2023-01-01'
AND p.production_month < '2024-01-01' GROUP BY w.county_code ORDER BY gas_mcf DESC LIMIT 1

Question: What is the newest well in Burke County?
SQL: SELECT w.well_name, w.api_number, o.canonical_name AS operator, w.county_code,
w.field_name, w.formation, w.spud_date, w.total_depth_ft, w.tvd_ft FROM wells w
JOIN operators o ON o.id = w.operator_id WHERE w.county_code = '013'
ORDER BY w.spud_date DESC NULLS LAST LIMIT 1

Question: Which well has the greatest true vertical depth?
SQL: SELECT w.well_name, w.api_number, o.canonical_name AS operator, w.county_code,
w.field_name, w.formation, w.total_depth_ft, w.tvd_ft FROM wells w
JOIN operators o ON o.id = w.operator_id ORDER BY w.tvd_ft DESC NULLS LAST LIMIT 1

Question: Which county has the most plugged wells?
SQL: SELECT w.county_code, COUNT(*) AS plugged_wells FROM wells w
WHERE w.status = 'Plugged & Abandoned' GROUP BY w.county_code ORDER BY plugged_wells DESC LIMIT 1

Question: How many permits did each operator file in Dunn County in 2022?
SQL: SELECT o.canonical_name AS operator, COUNT(*) AS permits_filed FROM permits pe
JOIN operators o ON o.id = pe.operator_id WHERE pe.county = 'Dunn'
AND pe.filed_date >= '2022-01-01' AND pe.filed_date < '2023-01-01'
GROUP BY o.canonical_name ORDER BY permits_filed DESC
{retry}
Question: {q}
SQL:"""


def generate(
    prompt: str, max_tokens: int = 512, history: list[dict] = (), step: str = "generate"
) -> str:
    """One deterministic completion from the configured AI. RuntimeError if unavailable.

    history: the conversation so far (api/history.py message format); the prompt is sent after
    it as the current request. The system prompt is added here, on every call.
    step: what the call is for ("route", "sql", "answer", ...), as the trace names it.
    """
    # not the sources saved with an answer: only the agent reads them (api/agent.py)
    said = [{key: v for key, v in m.items() if key != "citations"} for m in history]
    messages = [*said, {"role": "user", "content": prompt}]
    t0 = time.perf_counter()
    if ai.PROVIDER == "bedrock":
        text = generate_bedrock(messages, max_tokens, step)
    else:
        text = generate_ollama(messages, max_tokens, step)
    log.info(
        "llm %.1fs, %d msgs in, %d chars out", time.perf_counter() - t0, len(messages), len(text)
    )
    return text.strip()


def bedrock_messages(messages: list[dict]) -> list[dict]:
    """Chat history -> Converse messages: tool calls and results as text, same-role turns merged.

    ponytail: text, not native toolUse/toolResult blocks, which Converse only accepts with a
    toolConfig; switch if the radar ever lets the model call tools itself.
    """
    out: list[dict] = []
    for m in messages:
        role, content = m["role"], m["content"]
        if m.get("tool_calls"):
            content = "\n".join(
                f"Called {c['function']['name']}: {json.dumps(c['function']['arguments'])}"
                for c in m["tool_calls"]
            )
        elif role == "tool":
            role, content = "user", f"Result of {m['tool_name']}:\n{content}"
        if out and out[-1]["role"] == role:  # Converse requires alternating roles
            out[-1]["content"].append({"text": content})
        else:
            out.append({"role": role, "content": [{"text": content}]})
    return out


def generate_bedrock(messages: list[dict], max_tokens: int, step: str = "generate") -> str:
    from botocore.exceptions import BotoCoreError, ClientError

    sent = [{"role": "system", "content": SYSTEM_PROMPT}, *messages]
    t0 = time.perf_counter()
    try:
        r = ai.bedrock().converse(
            modelId=ai.BEDROCK_MODEL,
            system=[{"text": SYSTEM_PROMPT}],
            messages=bedrock_messages(messages),
            # maxTokens always explicit: unset, Bedrock reserves the model maximum of quota
            inferenceConfig={"maxTokens": max_tokens, "temperature": 0},
        )
    except (BotoCoreError, ClientError) as e:
        trace.model(step, ai.BEDROCK_MODEL, t0, sent, f"failed: {e}")  # which step it was
        raise RuntimeError(f"Bedrock unavailable: {e}") from None
    out = "".join(part.get("text", "") for part in r["output"]["message"]["content"])
    usage = r.get("usage", {})
    trace.model(step, ai.BEDROCK_MODEL, t0, sent, out, usage.get("inputTokens"),
                usage.get("outputTokens"))  # fmt: skip
    return out


def generate_ollama(messages: list[dict], max_tokens: int, step: str = "generate") -> str:
    sent = [{"role": "system", "content": SYSTEM_PROMPT}, *messages]
    t0 = time.perf_counter()
    try:
        r = httpx.post(
            f"{ai.OLLAMA_URL}/api/chat",
            json={
                "model": LLM_MODEL,
                "messages": sent,
                "stream": False,
                # num_predict caps output: an uncapped 8B model can ramble until the timeout
                "options": {
                    "temperature": 0,
                    "num_predict": max_tokens,
                    "num_ctx": OLLAMA_NUM_CTX,
                },
            },
            timeout=180,
        )
    except httpx.HTTPError as e:
        trace.model(step, LLM_MODEL, t0, sent, f"failed: {e}")
        raise RuntimeError(f"LLM unavailable: {e}") from None
    if r.is_error:
        trace.model(step, LLM_MODEL, t0, sent, f"failed: HTTP {r.status_code}")
        raise RuntimeError(f"LLM error: HTTP {r.status_code}: {r.text[:300]}")
    data = r.json()
    out = data["message"]["content"]
    trace.model(step, LLM_MODEL, t0, sent, out, data.get("prompt_eval_count"),
                data.get("eval_count"))  # fmt: skip
    return out


def classify_route(question: str, history: list[dict] = ()) -> str:
    prompt = ROUTER_PROMPT.format(q=question)
    label = generate(prompt, max_tokens=5, history=history, step="route").upper()
    # ponytail: the 8B model sometimes rambles; unknown -> HYBRID (try both) is the safe default
    route = next((r for r in ROUTES if r in label), "HYBRID")
    log.info("route %s (model said %r)", route, label)
    return route


CLAUSE_BREAK = re.compile(
    r"[?;]|,?\s+and\s+(?=(?:what|when|how|which|who|where|why|is|are|do|does|can|must)\b)", re.I
)
RULE_WORDS = re.compile(
    r"\b(rules?|regulat\w*|requir\w*|laws?|statutes?|orders?|penalt\w*|deadlines?|exempt\w*|"
    r"allowed|must|policy|guidance)\b",
    re.I,
)


def data_question(question: str) -> str:
    """For HYBRID questions: keep only the clauses that ask for data, so the SQL model can't
    mix in the regulation half. Deterministic on purpose: asking the 8B model to rewrite the
    question made it invent places ("Guernsey County, Ohio") and companies.
    """
    parts = [p.strip(" ,") for p in CLAUSE_BREAK.split(question) if p and p.strip(" ,")]
    data = [p for p in parts if not RULE_WORDS.search(p)]
    q = " and ".join(data) + "?" if data and len(data) < len(parts) else question
    log.info("data question: %s", q)
    return q


def clean_sql(raw: str, question: str) -> str:
    """Strip markdown fences and a trailing ';'. Reject anything but one SELECT/WITH statement,
    and name filters the question never mentions (the 8B model invents operators otherwise).
    """
    sql = re.sub(r"```(?:sql)?", "", raw, flags=re.I).strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", sql):
        raise ValueError("not a SELECT statement")
    if ";" in sql:
        raise ValueError("more than one statement")
    if not re.search(rf"(?i)\b(?:from|join)\s+(?:public\.)?(?:{TABLES})\b", sql):
        raise ValueError("the query reads none of the tables: a result must come from them")
    if constant_columns(sql):
        raise ValueError(
            "a result column is a constant, not read from the tables: select only values from "
            "the tables (to label a group, select the column it is grouped by)"
        )
    if invented := invented_filters(sql, question):
        names = ", ".join(f"'{v}'" for v in invented)
        raise ValueError(
            f"the question does not mention {names}: remove every filter on these "
            "(and any join it needed)"
        )
    return sql


COUNTIES = {
    "007": "Billings",
    "013": "Burke",
    "023": "Divide",
    "025": "Dunn",
    "053": "McKenzie",
    "061": "Mountrail",
    "089": "Stark",
    "105": "Williams",
}
# columns whose filter values must come from the question, never from the model's imagination
FILTER_COLUMNS = r"county_code|county|formation|field_name|status"
TABLES = r"wells|operators|permits|production_monthly|eia_crude_production_monthly"
# a result column that is only a constant: 9999, 'text' (masked as \x00), null, with an
# optional cast and name ('x'::text AS y)
CONSTANT = re.compile(
    r"(?is)(?:distinct\s+)?(?:\x00|[-+]?\d+(?:\.\d+)?|null|true|false)"
    r'(?:\s*::\s*\w+)?(?:\s+(?:as\s+)?"?\w+"?)?'
)
CLAUSE = r"(?i)\b(?:from|where|group|having|order|limit|offset|fetch|union|intersect|except)\b"


def constant_columns(sql: str) -> list[str]:
    """Result columns that are only a constant, in each SELECT of the statement but the ones
    EXISTS and IN test. With one, the model passes anything off as a database result: "SELECT
    9999 AS total_wells" after a question said the count was 9999 (eval/injection.jsonl), and a
    made-up reporting deadline as a string (the Week 4 eval).
    ponytail: text patterns, not a SQL parser: `SELECT 9999 + 0 FROM wells` gets through
    """
    flat = re.sub(r"'(?:[^']|'')*'", "\x00", sql)  # strings: their commas and brackets don't count
    found = []
    while True:
        inner = re.search(r"\(([^()]*)\)", flat)  # the innermost brackets first
        part = inner.group(1) if inner else flat
        tested = inner and re.search(r"(?i)\b(?:exists|in|any|all)\s*$", flat[: inner.start()])
        if not tested:
            for select in re.split(r"(?i)\bselect\b", part)[1:]:
                columns = re.split(CLAUSE, select)[0].split(",")
                found += [c.strip() for c in columns if CONSTANT.fullmatch(c.strip())]
        if not inner:
            return found
        flat = f"{flat[: inner.start()]}\x01{flat[inner.end() :]}"


def invented_filters(sql: str, question: str) -> list[str]:
    """Filter values in the SQL that the question never mentions.

    The 8B model pads short questions with plausible filters ("deepest well" became
    "deepest Bakken well in Mountrail over 20,000 ft"). Covers operator names (ILIKE) and
    county / formation / field / status equality filters.
    """
    q = question.lower()
    found = re.findall(r"(?i)\bILIKE\s+'%?([^'%]+)%?'", sql)
    found += re.findall(rf"(?i)\b(?:\w+\.)?(?:{FILTER_COLUMNS})\s*(?:=|IN\s*\()\s*'([^']+)'", sql)
    invented = []
    for value in found:
        words = {value.lower(), COUNTIES.get(value, value).lower(), value.split()[0].lower()}
        if not any(w in q for w in words):  # "plugged" covers 'Plugged & Abandoned'
            invented.append(value)
    return invented


def run_readonly(sql: str) -> tuple[list[str], list[tuple]]:
    """Run model-written SQL as radar_ro in a read-only, time-limited transaction."""
    with readonly_engine().connect() as c:
        # per transaction, so they hold through connection poolers that reset sessions
        c.execute(text("SET TRANSACTION READ ONLY"))
        c.execute(text("SET LOCAL statement_timeout = '5s'"))
        result = c.execute(text(sql))  # fetchmany, not a wrapping LIMIT: keeps ORDER BY intact
        return list(result.keys()), [tuple(r) for r in result.fetchmany(MAX_ROWS)]


def data_ranges() -> dict:
    """First and last months of well-level and EIA production, for the SQL prompt."""
    with readonly_engine().connect() as c:
        row = c.execute(
            text("""
            SELECT (SELECT min(production_month) FROM production_monthly),
                   (SELECT max(production_month) FROM production_monthly),
                   (SELECT min(production_month) FROM eia_crude_production_monthly),
                   (SELECT max(production_month) FROM eia_crude_production_monthly)
        """)
        ).one()
    return dict(zip(("first", "last", "eia_first", "eia_last"), row, strict=True))


def sql_prompt(question: str, ranges: dict, today: date | None = None, retry: str = "") -> str:
    """SQL_PROMPT filled in. ml/finetune builds its training prompts with this too."""
    return SQL_PROMPT.format(
        q=question, max_rows=MAX_ROWS, today=today or date.today(), retry=retry, **ranges
    )


def query_database(
    question: str, history: list[dict] = ()
) -> tuple[str, list[str], list[tuple]] | None:
    """Write and run SQL for the question; up to two retries, each told the previous error."""
    ranges = data_ranges()
    # Filter values must come from the conversation: its questions ("and in 2022?" keeps an
    # earlier filter) and its answers, where a follow-up's "that operator" was named (found by
    # the Week 3 eval). Not from `question` when there is a conversation: the agent words it.
    said = [m["content"] for m in history if m["role"] in ("user", "assistant")]
    asked = " ".join(said) if said else question
    retry = ""
    for _ in range(3):
        prompt = sql_prompt(question, ranges, retry=retry)
        raw = generate(prompt, max_tokens=400, history=history, step="sql")
        if NO_SQL in raw:
            log.info("sql: tables cannot answer this question")
            return None
        t0 = time.perf_counter()
        sql = raw  # what the trace shows if clean_sql rejects it
        try:
            sql = clean_sql(raw, asked)
            cols, rows = run_readonly(sql)
            log.info("sql ok, %d rows: %s", len(rows), " ".join(sql.split()))
            table = format_table(cols, rows)
            trace.tool("run_sql", t0, {"sql": sql}, f"rows: {len(rows)}\n{table}")
            return sql, cols, rows
        except (ValueError, DBAPIError) as e:
            err = str(getattr(e, "orig", e)).splitlines()[0]
            log.warning("sql failed: %s | %s", err, " ".join(raw.split()))
            trace.tool("run_sql", t0, {"sql": sql}, f"rejected or failed: {err}")
            retry = f"\nYour previous query failed.\nQuery: {raw}\nError: {err}\nFix it.\n"
    return None


def jsonable(rows: list[tuple]) -> list[list]:
    """Decimals -> float, dates -> ISO strings, so result rows can go out in the API response."""
    return [
        [
            v
            if v is None or isinstance(v, int | float | str)
            else float(v)
            if isinstance(v, Decimal)
            else str(v)
            for v in r
        ]
        for r in rows
    ]


def format_table(cols: list[str], rows: list[tuple]) -> str:
    if not rows:
        return "(query returned no rows)"
    lines = [" | ".join(cols)]
    lines += [" | ".join("" if v is None else str(v) for v in r) for r in rows]
    return "\n".join(lines)
