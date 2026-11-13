# ingest/regs.py
"""ND flaring / gas-capture rules: download PDFs, extract, clean, chunk, embed, store."""

import hashlib
import os
import re
from pathlib import Path

import httpx
from dotenv import load_dotenv
from pypdf import PdfReader
from sqlalchemy import Engine, create_engine, make_url, text

REGS_DIR = Path("data/raw/regs")
CHUNK_WORDS = 500  # ~650 tokens; nomic-embed-text handles 2048
OVERLAP_WORDS = 80
EMBED_DIM = 768  # must match chunks.embedding vector(768)
EMBED_BATCH = 32

# file -> (title, official URL, Internet Archive snapshot timestamp).
# Downloads go through the archive because nd.gov is not reachable from every network.
SOURCES = {
    "ndac-43-02-03.pdf": (
        "NDAC 43-02-03 Oil and Gas Conservation (incl. 43-02-03-60.2 flaring)",
        "https://ndlegis.gov/information/acdata/pdf/43-02-03.pdf",
        "20260505074633",
    ),
    "ndcc-38-08.pdf": (
        "NDCC 38-08 Control of Gas and Oil Resources (incl. 38-08-06.4 flaring)",
        "https://ndlegis.gov/cencode/t38c08.pdf",
        "20260610120345",
    ),
    "ndic-order-24665-gas-capture.pdf": (
        "NDIC Order 24665 Gas Capture Policy/Guidance",
        "https://www.dmr.nd.gov/oilgas/GuidancePolicyNorthDakotaIndustrialCommissionorder24665.pdf",
        "20260505225631",
    ),
}


def download(dest: Path = REGS_DIR) -> None:
    """Fetch any missing PDF from its archive snapshot (id_ = original bytes, no wrapper)."""
    dest.mkdir(parents=True, exist_ok=True)
    for name, (_, url, snapshot) in SOURCES.items():
        path = dest / name
        if path.exists():
            continue
        archive_url = f"https://web.archive.org/web/{snapshot}id_/{url}"
        r = httpx.get(archive_url, timeout=120, follow_redirects=True)
        if r.is_error or not r.content.startswith(b"%PDF-"):
            raise RuntimeError(f"{name}: download failed (HTTP {r.status_code})")
        path.write_bytes(r.content)


def extract_text(pdf: Path) -> str:
    reader = PdfReader(str(pdf))
    raw = "\n".join((p.extract_text() or "") for p in reader.pages)
    if len(raw.strip()) < 200:
        raise RuntimeError(f"{pdf.name}: likely scanned — needs OCR fallback")
    cleaned = re.sub(r"[ \t]+", " ", raw)  # pypdf pads with runs of spaces
    cleaned = re.sub(r" ?\n ?", "\n", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def chunk(text: str, size: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[str]:
    """Word windows of `size`, each starting `size - overlap` words after the previous."""
    if not 0 <= overlap < size:
        raise ValueError("need 0 <= overlap < size")
    words = text.split()
    if not words:
        return []
    step = size - overlap
    return [" ".join(words[i : i + size]) for i in range(0, max(len(words) - overlap, 1), step)]


# NDCC / NDAC section heading at line start, e.g. "38-08-06.4. " or "43-02-03-60.2. "
SECTION_HEADING = re.compile(r"^\d{2}-\d{2}-\d{2}(?:-\d+)?(?:\.\d+)?\. ", re.M)


def chunk_sections(text: str, size: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[str]:
    """One chunk per code section, so each embedding covers one topic.

    Long sections are windowed, and each continuation repeats the section's heading line.
    Text without section headings falls back to plain word windows.
    """
    starts = [m.start() for m in SECTION_HEADING.finditer(text)]
    if not starts:
        return chunk(text, size, overlap)
    out = []
    for a, b in zip([0, *starts], [*starts, len(text)], strict=True):
        section = text[a:b].strip()
        if not section:
            continue
        heading = section.split("\n", 1)[0]
        for i, piece in enumerate(chunk(section, size, overlap)):
            out.append(piece if i == 0 else f"{heading} (cont.) {piece}")
    return out


def embed(texts: list[str], prefix: str = "search_document: ") -> list[list[float]]:
    """Ollama embeddings. nomic-embed-text wants 'search_query: ' on the question side."""
    url = os.environ.get("OLLAMA_URL", "http://localhost:11434") + "/api/embed"
    model = os.environ.get("EMBED_MODEL", "nomic-embed-text")
    out: list[list[float]] = []
    for i in range(0, len(texts), EMBED_BATCH):
        batch = [prefix + t for t in texts[i : i + EMBED_BATCH]]
        r = httpx.post(url, json={"model": model, "input": batch}, timeout=300)
        if r.is_error:
            raise RuntimeError(f"Ollama embed failed: HTTP {r.status_code}: {r.text[:300]}")
        out += r.json()["embeddings"]
    if any(len(e) != EMBED_DIM for e in out):
        raise RuntimeError(f"{model} returned vectors that are not {EMBED_DIM}-dimensional")
    return out


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def ingest(engine: Engine, pdf: Path) -> int:
    """Store one PDF as a document plus embedded chunks. Returns chunks added (0 if seen)."""
    body = extract_text(pdf)
    digest = sha(body)
    with engine.connect() as conn:
        if conn.execute(text("SELECT 1 FROM documents WHERE sha256 = :h"), {"h": digest}).first():
            return 0
    title, url, _ = SOURCES.get(pdf.name, (pdf.stem, None, None))
    pieces = chunk_sections(body)
    vectors = embed(pieces)  # before the transaction: slow, and nothing to roll back
    with engine.begin() as conn:
        doc_id = conn.execute(
            text("""
            INSERT INTO documents (source, doc_type, title, source_url, raw_text, sha256)
            VALUES ('ndic', 'regulation', :title, :url, :body, :h) RETURNING id
        """),
            {"title": title, "url": url, "body": body, "h": digest},
        ).scalar_one()
        conn.execute(
            text("""
            INSERT INTO chunks (document_id, ordinal, content, token_count, embedding)
            VALUES (:doc, :ord, :content, :tokens, CAST(:emb AS vector))
        """),
            [
                {
                    "doc": doc_id,
                    "ord": i,
                    "content": c,
                    "tokens": round(len(c.split()) * 1.3),
                    "emb": str(v),
                }
                for i, (c, v) in enumerate(zip(pieces, vectors, strict=True))
            ],
        )
    return len(pieces)


if __name__ == "__main__":
    load_dotenv()
    url = make_url(os.environ["DATABASE_URL"]).set(drivername="postgresql+psycopg")
    engine = create_engine(url)
    download()
    for pdf in sorted(REGS_DIR.glob("*.pdf")):
        n = ingest(engine, pdf)
        print(f"{pdf.name}: {f'{n} chunks' if n else 'already ingested, skipped'}")
