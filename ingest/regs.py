# ingest/regs.py
"""ND flaring / gas-capture rules: download PDFs, extract and clean text, publish.

Chunking and embedding live here too; workers/enrich.py applies them when storing.
"""

import json
import os
import re
import time
from pathlib import Path

import httpx
from pypdf import PdfReader

from ingest import ai, trace

REGS_DIR = Path("data/raw/regs")
CHUNK_WORDS = 500  # ~650 tokens; nomic-embed-text handles 2048, Titan V2 8192
OVERLAP_WORDS = 80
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
    """Embeddings from the configured provider (see ingest/ai.py).

    nomic-embed-text wants 'search_document: ' / 'search_query: ' prefixes; Titan doesn't.
    """
    t0 = time.perf_counter()
    if ai.PROVIDER == "bedrock":
        pairs = [embed_bedrock(t) for t in texts]  # Titan V2 embeds one text per call
        out, tokens = [v for v, _ in pairs], sum(n for _, n in pairs)
        model = ai.BEDROCK_EMBED_MODEL
    else:
        out, model, tokens = embed_ollama(texts, prefix)
    if any(len(e) != ai.EMBED_DIM for e in out):
        raise RuntimeError(f"{model} returned vectors that are not {ai.EMBED_DIM}-dimensional")
    trace.model("embed", model, t0, texts, f"{len(out)} vectors of {ai.EMBED_DIM}", tokens)
    return out


def embed_bedrock(text: str) -> tuple[list[float], int]:
    """One Titan embedding and the tokens it was billed for."""
    from botocore.exceptions import BotoCoreError, ClientError

    body = {"inputText": text, "dimensions": ai.EMBED_DIM, "normalize": True}
    try:
        r = ai.bedrock().invoke_model(modelId=ai.BEDROCK_EMBED_MODEL, body=json.dumps(body))
    except (BotoCoreError, ClientError) as e:
        raise RuntimeError(f"Bedrock embedding failed: {e}") from None
    body = json.loads(r["body"].read())
    return body["embedding"], body.get("inputTextTokenCount", 0)


def embed_ollama(texts: list[str], prefix: str) -> tuple[list[list[float]], str, int]:
    url = f"{ai.OLLAMA_URL}/api/embed"
    model = os.environ.get("EMBED_MODEL", "nomic-embed-text")
    out: list[list[float]] = []
    tokens = 0
    for i in range(0, len(texts), EMBED_BATCH):
        batch = [prefix + t for t in texts[i : i + EMBED_BATCH]]
        r = httpx.post(url, json={"model": model, "input": batch}, timeout=300)
        if r.is_error:
            raise RuntimeError(f"Ollama embed failed: HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        out += data["embeddings"]
        tokens += data.get("prompt_eval_count", 0)
    return out, model, tokens


if __name__ == "__main__":
    # Default: publish, and workers/enrich.py chunks, embeds and stores. --store does that here,
    # without Kafka (CI's search check). Imported here so the API (which only needs embed)
    # doesn't pull in Kafka.
    import sys

    from ingest.db import engine_from_env
    from ingest.producer import document, publish
    from workers.enrich import store

    download()
    engine = engine_from_env() if "--store" in sys.argv else None
    for pdf in sorted(REGS_DIR.glob("*.pdf")):
        title, url, _ = SOURCES.get(pdf.name, (pdf.stem, None, None))
        text = extract_text(pdf)
        if engine is None:
            print(f"{pdf.name}: published {publish('ndic', url, text, 'regulation', title)[:12]}")
        else:
            doc_id, new = store(engine, document("ndic", url, text, "regulation", title))
            print(f"{pdf.name}: stored as document {doc_id}{'' if new else ' (already there)'}")
