# api/main.py
from pathlib import Path
from typing import Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from api.graphql_schema import graphql_app
from api.router import (
    classify_route,
    data_question,
    format_table,
    generate,
    jsonable,
    query_database,
)
from ingest.db import engine_from_env
from ingest.regs import embed

load_dotenv()

app = FastAPI(title="Basin Radar", version="0.1.0")
engine = engine_from_env()
app.include_router(graphql_app, prefix="/graphql")


class AskRequest(BaseModel):
    question: str = Field(max_length=2000)
    k: int = Field(5, ge=1, le=20)  # bounded: every chunk goes into the LLM prompt


class Citation(BaseModel):
    n: int  # the [n] the answer cites
    kind: Literal["document", "database"]
    title: str | None
    snippet: str  # chunk text, or the SQL that produced a database result
    document_id: int | None = None
    source_url: str | None = None
    score: float | None = None  # vector similarity; documents only
    columns: list[str] | None = None  # database results: the full rows, shown as a table
    rows: list[list] | None = None


class AskResponse(BaseModel):
    answer: str
    answered: bool  # False = neither the database nor the documents contain the answer
    route: Literal["SQL", "DOCS", "HYBRID"]
    citations: list[Citation]


REFUSAL = "INSUFFICIENT_CONTEXT"


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/health")
def health():
    """Readiness too: 503 (not a 500 traceback) when the database is unreachable."""
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
    except OperationalError:
        raise HTTPException(503, "database unavailable") from None
    return {"status": "ok"}


@app.get("/metrics")
def metrics():
    with engine.connect() as c:
        row = c.execute(
            text("""
            SELECT (SELECT count(*) FROM documents) AS documents,
                   (SELECT count(*) FROM chunks) AS chunks,
                   (SELECT count(*) FROM wells) AS wells,
                   (SELECT count(*) FROM permits) AS permits,
                   (SELECT count(*) FROM production_monthly) AS production_rows
        """)
        ).mappings()
        return dict(row.one())


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest):
    if not req.question.strip():
        raise HTTPException(400, "question must not be empty")
    try:
        return answer_question(req.question, req.k)
    except (RuntimeError, httpx.HTTPError) as e:
        raise HTTPException(502, f"model service unavailable: {e}") from None


def search_documents(question: str, k: int) -> list:
    vec = embed([question], prefix="search_query: ")[0]
    with engine.connect() as c:
        return (
            c.execute(
                text("""
            SELECT ch.document_id, ch.content, d.title, d.source_url,
                   1 - (ch.embedding <=> CAST(:v AS vector)) AS score
            FROM chunks ch JOIN documents d ON d.id = ch.document_id
            ORDER BY ch.embedding <=> CAST(:v AS vector)
            LIMIT :k
        """),
                {"v": str(vec), "k": k},
            )
            .mappings()
            .all()
        )


def answer_question(question: str, k: int) -> AskResponse:
    route = classify_route(question)
    blocks: list[str] = []  # numbered context the LLM cites as [n]
    citations: list[Citation] = []

    db_table = None
    sql_question = data_question(question) if route == "HYBRID" else question
    if route in ("SQL", "HYBRID") and (result := query_database(sql_question)):
        sql, cols, rows = result
        db_table = format_table(cols, rows) if rows else None
        # the SQL gives the numbers their meaning: "2" alone doesn't say "McKenzie, 2024"
        blocks.append(
            f"DATABASE RESULT of this query:\n{sql}\n"
            f"Result ({len(rows)} rows):\n{format_table(cols, rows)}"
        )
        citations.append(
            Citation(
                n=1,
                kind="database",
                title=f"Database query ({len(rows)} rows)",
                snippet=sql,
                columns=cols,
                rows=jsonable(rows),
            )
        )
    if route in ("DOCS", "HYBRID") or not blocks:  # SQL failed: the documents may still help
        for r in search_documents(question, k):
            blocks.append(f"({r['title']}) {r['content']}")
            citations.append(
                Citation(
                    n=len(citations) + 1,
                    kind="document",
                    document_id=r["document_id"],
                    title=r["title"],
                    source_url=r["source_url"],
                    score=round(r["score"], 3),
                    snippet=r["content"][:300],
                )
            )

    context = "\n\n".join(f"[{i}] {b}" for i, b in enumerate(blocks, 1))
    answer = generate(
        "Answer ONLY from the numbered context, in full sentences that restate what was asked "
        "(e.g. which county, which year). Cite as [n]. Quote numbers exactly as they "
        "appear in a database result, with their units. A database result answers the question "
        "it was queried for, even when it is a single number. But first check that the query "
        "measures what the question asks (e.g. a question about depth needs a depth column); "
        "if it measures something else, treat it as not containing the answer. "
        "Units: ft = feet (total_depth_ft is measured depth including the lateral, tvd_ft is "
        "true vertical depth), bbl = barrels, "
        "mbbl = thousand barrels, mcf = thousand cubic feet; county codes: 007 Billings, "
        "013 Burke, 023 Divide, 025 Dunn, 053 McKenzie, 061 Mountrail, 089 Stark, 105 Williams. "
        f"If the context does not contain the answer, reply with exactly {REFUSAL} "
        "and nothing else.\n\n"
        f"CONTEXT:\n{context}\n\nQUESTION: {question}\nANSWER:"
    )
    if REFUSAL in answer and db_table:
        # The model refused despite rows. Sometimes that's the 8B model being skittish, sometimes
        # the query answered a different question ("deepest well" -> top oil month). Show the
        # rows for inspection, but never present them as the answer.
        return AskResponse(
            answer="I couldn't confirm that the database result answers this question. "
            f"Here is what the query returned [1]; check the query before relying on it:\n"
            f"{db_table}",
            answered=False,
            route=route,
            citations=citations[:1],
        )
    if not blocks or REFUSAL in answer:
        return AskResponse(
            answer="The radar's data and documents don't contain the answer to this question.",
            answered=False,
            route=route,
            citations=[],
        )
    return AskResponse(answer=answer, answered=True, route=route, citations=citations)
