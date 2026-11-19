"""Load everything a fresh clone needs: the sample wells, production and permits, then publish
the regulation PDFs for the enricher to chunk and embed.

    python -m ingest.sample
"""

from pathlib import Path

from ingest import ndic
from ingest.db import engine_from_env
from ingest.producer import publish
from ingest.regs import REGS_DIR, SOURCES, download, extract_text

SAMPLE = Path("data/sample")

if __name__ == "__main__":
    engine = engine_from_env()
    for name, loader in [("wells", ndic.load), ("production_monthly", ndic.load_production),
                         ("permits", ndic.load_permits)]:  # fmt: skip
        print(f"{name}: {loader(SAMPLE / f'{name}.csv', engine)} rows")
    download()
    for pdf in sorted(REGS_DIR.glob("*.pdf")):
        title, url, _ = SOURCES[pdf.name]
        publish("ndic", url, extract_text(pdf), "regulation", title)
        print(f"{pdf.name}: published (the enricher stores it in a minute or two)")
