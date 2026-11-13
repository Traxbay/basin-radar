# Basin Radar
[![ci](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml/badge.svg)](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml)

Oil & gas document-intelligence and flaring-analytics platform for North Dakota (Bakken).
Status: Phases 0–1 complete (RAG service, event log, GraphQL), plus SQL routing from Phase 4.
Next: Phase 2, AWS hosting.

`/ask` routes each question: **SQL** (counts, totals, rankings from wells, permits and
production), **DOCS** (regulation text) or **HYBRID** (both). Model-written SQL runs as a
SELECT-only role in read-only transactions with a 5 s timeout, and is shown as the answer's source.

## Architecture

```mermaid
flowchart LR
    subgraph ingest["Ingesters (publish only)"]
        regs["ingest/regs.py<br/>regulation PDFs"]
    end
    subgraph broker["Redpanda (Kafka API)"]
        raw[["raw.documents"]]
        enriched[["enriched.documents"]]
        dlq[["raw.documents.dlq"]]
    end
    enricher["workers/enrich.py<br/>chunk · embed · store"]
    ollama(("Ollama<br/>embeddings + LLM"))
    db[("Postgres + pgvector")]
    structured["ingest/ndic.py · ingest/eia.py<br/>wells, production, EIA"]
    api["FastAPI<br/>REST /ask · GraphQL /graphql"]

    regs --> raw --> enricher
    enricher --> enriched
    enricher -- malformed --> dlq
    enricher <--> ollama
    enricher --> db
    structured --> db
    db --> api
    api <--> ollama
```

Ingesters never write documents to the database. The enricher commits its offset only after a
document is stored, and storing is idempotent on `sha256`, so killing the worker or replaying
the topic loses nothing and duplicates nothing. Structured CSV/API loads (`ndic`, `eia`)
upsert directly.

## Run

```bash
docker compose up -d                                     # db, redpanda, api, enricher
python -m ingest.ndic wells data/sample/wells.csv
python -m ingest.ndic production data/sample/production_monthly.csv
python -m ingest.ndic permits data/sample/permits.csv
python -m ingest.regs                                    # publishes; the enricher stores
```

- Web UI: http://localhost:8000/
- GraphQL (with GraphiQL): http://localhost:8000/graphql

```graphql
{ wells(county: "053", limit: 3) { apiNumber wellName operator
    production(months: 3) { productionMonth oilBbl gasMcf daysOn } } }
```
