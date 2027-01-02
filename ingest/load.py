"""Load the dataset's exports and regulations: the wells, production and permits its [data]
names, then its regulation PDFs, published for the enricher to chunk and embed.

    python -m ingest.load            # DATASET=<name> for another customer (docs/onboarding.md)
    python -m ingest.load --store    # regulations chunked and embedded here, without Kafka
"""

import sys
from pathlib import Path

from ingest import ndic
from ingest.dataset import D
from ingest.db import engine_from_env
from ingest.regs import REGS_DIR, SOURCES, download, extract_text

LOADERS = {"wells": ndic.load, "production": ndic.load_production, "permits": ndic.load_permits}

if __name__ == "__main__":
    engine = engine_from_env()
    for name, loader in LOADERS.items():  # wells first: the others point at them
        if path := D["data"].get(name):
            print(f"{name}: {loader(Path(path), engine)} rows from {path}")
    download()
    store = "--store" in sys.argv
    if store:
        from ingest.producer import document
        from workers.enrich import store as save
    else:
        from ingest.producer import publish
    for name, (title, url, _) in SOURCES.items():
        text = extract_text(REGS_DIR / name)
        if store:
            doc_id, new = save(engine, document(D["name"], url, text, "regulation", title))
            print(f"{name}: stored as document {doc_id}{'' if new else ' (already there)'}")
        else:
            publish(D["name"], url, text, "regulation", title)
            print(f"{name}: published (the enricher stores it in a minute or two)")
