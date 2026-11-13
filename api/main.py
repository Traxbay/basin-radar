# api/main.py
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from api.graphql_schema import graphql_app
from ingest.db import engine_from_env
from ingest.regs import embed

load_dotenv()
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
LLM_MODEL = os.environ.get("LLM_MODEL", "llama3.1:8b")

app = FastAPI(title="Basin Radar", version="0.1.0")
engine = engine_from_env()
app.include_router(graphql_app, prefix="/graphql")


class AskRequest(BaseModel):
    question: str = Field(max_length=2000)
    k: int = Field(5, ge=1, le=20)  # bounded: every chunk goes into the LLM prompt


class Citation(BaseModel):
    n: int  # the [n] the answer cites
    document_id: int
    title: str | None
    source_url: str | None
    score: float
    snippet: str


class AskResponse(BaseModel):
    answer: str
    answered: bool  # False = the indexed documents don't contain the answer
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
        vec = embed([req.question], prefix="search_query: ")[0]
    except (RuntimeError, httpx.HTTPError) as e:
        raise HTTPException(502, f"embedding service unavailable: {e}") from None

    with engine.connect() as c:
        rows = (
            c.execute(
                text("""
            SELECT ch.document_id, ch.content, d.title, d.source_url,
                   1 - (ch.embedding <=> CAST(:v AS vector)) AS score
            FROM chunks ch JOIN documents d ON d.id = ch.document_id
            ORDER BY ch.embedding <=> CAST(:v AS vector)
            LIMIT :k
        """),
                {"v": str(vec), "k": req.k},
            )
            .mappings()
            .all()
        )
    if not rows:
        raise HTTPException(404, "no documents indexed yet")

    context = "\n\n".join(f"[{i}] ({r['title']}) {r['content']}" for i, r in enumerate(rows, 1))
    prompt = (
        "Answer ONLY from the numbered context. Cite as [n]. "
        f"If the context does not contain the answer, reply with exactly {REFUSAL} "
        "and nothing else.\n\n"
        f"CONTEXT:\n{context}\n\nQUESTION: {req.question}\nANSWER:"
    )
    try:
        llm = httpx.post(
            f"{OLLAMA_URL}/api/generate",
            json={
                "model": LLM_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0},  # grounded answers, not creative ones
            },
            timeout=180,
        )
    except httpx.HTTPError as e:
        raise HTTPException(502, f"LLM unavailable: {e}") from None
    if llm.is_error:
        raise HTTPException(502, f"LLM error: HTTP {llm.status_code}: {llm.text[:300]}")

    answer = llm.json()["response"].strip()
    if REFUSAL in answer:
        return AskResponse(
            answer="The indexed documents don't contain the answer to this question.",
            answered=False,
            citations=[],
        )
    return AskResponse(
        answer=answer,
        answered=True,
        citations=[
            Citation(
                n=i,
                document_id=r["document_id"],
                title=r["title"],
                source_url=r["source_url"],
                score=round(r["score"], 3),
                snippet=r["content"][:300],
            )
            for i, r in enumerate(rows, 1)
        ],
    )
