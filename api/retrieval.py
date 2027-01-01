"""Regulation search: dense vectors + keywords, with sections the question names put first.

Measured on eval/gold.jsonl (recall@8): dense alone finds 0.95 of plain-English questions but
0.12 of questions that cite a section ("What does 43-02-03-60.2 say?"), because embeddings
can't tell one section number from another. This module's search scores 0.95 and 1.00.
"""

import re

from sqlalchemy import Connection, text

from ingest.dataset import D

# a section number as the dataset's regulations print it: 38-08-06.4, 43-02-03-60.2
SECTION_REF = re.compile(rf"\b{D['section_number']}\b")
POOL = 40  # candidates per list before fusing
RRF_K = 60  # standard reciprocal-rank-fusion constant: damps the weight of top ranks

ROW = """SELECT c.id, c.document_id, c.content, d.title, d.source_url,
       1 - (c.embedding <=> CAST(:v AS vector)) AS score
FROM chunks c JOIN documents d ON d.id = c.document_id"""


def dense(conn: Connection, vec: str, n: int = POOL) -> list:
    sql = f"{ROW} ORDER BY c.embedding <=> CAST(:v AS vector) LIMIT :n"
    return conn.execute(text(sql), {"v": vec, "n": n}).mappings().all()


def keyword(conn: Connection, question: str, vec: str, n: int = POOL) -> list:
    # ponytail: to_tsvector runs on every chunk per query; fine at 274 chunks, add a GIN
    # expression index on to_tsvector('english', content) when the corpus grows.
    # Every (stemmed, non-stopword) word must appear. Any-word matching was tried and hurt:
    # Postgres ranking has no word rarity, so common words dragged in noise (eval: 0.95 -> 0.86).
    sql = f"""{ROW}, plainto_tsquery('english', :q) AS t(tq)
        WHERE to_tsvector('english', c.content) @@ tq
        ORDER BY ts_rank_cd(to_tsvector('english', c.content), tq) DESC LIMIT :n"""
    return conn.execute(text(sql), {"q": question, "v": vec, "n": n}).mappings().all()


def cited_sections(conn: Connection, question: str, vec: str) -> list:
    """Chunks whose heading is a section number the question names, in document order."""
    refs = SECTION_REF.findall(question)
    if not refs:
        return []
    pats = [rf"^{re.escape(r)}\. " for r in refs]  # 43-02-03-60. must not match 43-02-03-60.2.
    sql = f"{ROW} WHERE c.content ~ ANY(:pats) ORDER BY c.document_id, c.ordinal"
    return conn.execute(text(sql), {"pats": pats, "v": vec}).mappings().all()


def fuse(*ranked: list) -> list:
    """Reciprocal rank fusion: a chunk scores sum(1 / (RRF_K + rank)) over the lists."""
    score, rows = {}, {}
    for lst in ranked:
        for rank, r in enumerate(lst, 1):
            score[r["id"]] = score.get(r["id"], 0) + 1 / (RRF_K + rank)
            rows[r["id"]] = r
    return [rows[i] for i in sorted(score, key=score.get, reverse=True)]


def hybrid(conn: Connection, question: str, vec: str, k: int) -> list:
    # A named section is a filter, not a vote: fused in, it ranked below chunks that both
    # lists liked (eval: citation recall 0.62 fused vs 1.00 first).
    named = cited_sections(conn, question, vec)
    fused = fuse(dense(conn, vec), keyword(conn, question, vec))
    out, seen = [], set()
    for r in [*named, *fused]:
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(r)
    return out[:k]
