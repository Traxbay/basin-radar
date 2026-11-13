# api/router.py
"""Decide whether a question needs the database, the regulations, or both; answer SQL safely."""

import logging
import os
import re
import time
from datetime import date

import httpx
from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from ingest.db import readonly_engine

load_dotenv()
log = logging.getLogger("uvicorn.error")  # uvicorn's logger, so lines show in docker logs
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
LLM_MODEL = os.environ.get("LLM_MODEL", "llama3.1:8b")
ROUTES = ("HYBRID", "SQL", "DOCS")  # checked in this order if a reply names more than one
MAX_ROWS = 50

ROUTER_PROMPT = """Classify the question for a North Dakota oil and gas assistant.
Reply with exactly one word:
SQL    - needs numbers or lists from the database: counts, totals, rankings, time series of
         wells, permits, operators or production
DOCS   - needs regulation text: rules, requirements, definitions, deadlines, exemptions
HYBRID - needs both

Question: {q}
Label:"""

SQL_PROMPT = """Write ONE PostgreSQL SELECT query that answers the question.

Tables:
operators(id, canonical_name, aliases text[])
wells(api_number PRIMARY KEY (there is no id column), county_code, well_name,
      operator_id -> operators.id, spud_date date, status)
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
- Return at most {max_rows} rows.
- Never add a filter (date, status, county, operator) that the question does not ask for.
- Today is {today}. Production data covers {first} to {last}; use that only to resolve words
  like "latest", "recent" or "last year".
- Output only the SQL. No explanation, no markdown.

Examples:
Question: How many wells did Coteau Hydrocarbons spud in 2019?
SQL: SELECT COUNT(*) AS wells_spudded FROM wells w JOIN operators o ON o.id = w.operator_id
WHERE o.canonical_name ILIKE '%coteau%' AND w.spud_date >= '2019-01-01'
AND w.spud_date < '2020-01-01'

Question: Which county produced the most gas in 2023?
SQL: SELECT w.county_code, ROUND(SUM(p.gas_mcf)) AS gas_mcf FROM production_monthly p
JOIN wells w ON w.api_number = p.api_number WHERE p.production_month >= '2023-01-01'
AND p.production_month < '2024-01-01' GROUP BY w.county_code ORDER BY gas_mcf DESC LIMIT 1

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


def generate(prompt: str, max_tokens: int = 512) -> str:
    """One deterministic completion from the local LLM. Raises RuntimeError if unavailable."""
    t0 = time.perf_counter()
    try:
        r = httpx.post(
            f"{OLLAMA_URL}/api/generate",
            json={
                "model": LLM_MODEL,
                "prompt": prompt,
                "stream": False,
                # num_predict caps output: an uncapped 8B model can ramble until the timeout
                "options": {"temperature": 0, "num_predict": max_tokens},
            },
            timeout=180,
        )
    except httpx.HTTPError as e:
        raise RuntimeError(f"LLM unavailable: {e}") from None
    if r.is_error:
        raise RuntimeError(f"LLM error: HTTP {r.status_code}: {r.text[:300]}")
    log.info("llm %.1fs, %d chars out", time.perf_counter() - t0, len(r.json()["response"]))
    return r.json()["response"].strip()


def classify_route(question: str) -> str:
    label = generate(ROUTER_PROMPT.format(q=question), max_tokens=5).upper()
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
    for pattern in re.findall(r"(?i)\bILIKE\s+'%?([^'%]+)%?'", sql):
        if pattern.strip().lower() not in question.lower():
            raise ValueError(
                f"the question does not mention '{pattern}': remove that filter and the join "
                "it needed"
            )
    return sql


def run_readonly(sql: str) -> tuple[list[str], list[tuple]]:
    """Run model-written SQL as radar_ro, capped at MAX_ROWS."""
    with readonly_engine().connect() as c:
        result = c.execute(text(sql))  # fetchmany, not a wrapping LIMIT: keeps ORDER BY intact
        return list(result.keys()), [tuple(r) for r in result.fetchmany(MAX_ROWS)]


def query_database(question: str) -> tuple[str, list[str], list[tuple]] | None:
    """Write and run SQL for the question; one retry with the error. None if both fail."""
    with readonly_engine().connect() as c:
        first, last = c.execute(
            text("SELECT min(production_month), max(production_month) FROM production_monthly")
        ).one()
    retry = ""
    for _ in range(2):
        raw = generate(
            SQL_PROMPT.format(
                q=question,
                max_rows=MAX_ROWS,
                today=date.today(),
                first=first,
                last=last,
                retry=retry,
            ),
            max_tokens=400,
        )
        try:
            sql = clean_sql(raw, question)
            cols, rows = run_readonly(sql)
            log.info("sql ok, %d rows: %s", len(rows), " ".join(sql.split()))
            return sql, cols, rows
        except (ValueError, DBAPIError) as e:
            err = str(getattr(e, "orig", e)).splitlines()[0]
            log.warning("sql failed: %s | %s", err, " ".join(raw.split()))
            retry = f"\nYour previous query failed.\nQuery: {raw}\nError: {err}\nFix it.\n"
    return None


def format_table(cols: list[str], rows: list[tuple]) -> str:
    if not rows:
        return "(query returned no rows)"
    lines = [" | ".join(cols)]
    lines += [" | ".join("" if v is None else str(v) for v in r) for r in rows]
    return "\n".join(lines)
