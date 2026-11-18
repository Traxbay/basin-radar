# Basin Radar
[![ci](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml/badge.svg)](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml)

Oil & gas document-intelligence and flaring-analytics platform for North Dakota (Bakken).
Status: Phases 0–1 complete (RAG service, event log, GraphQL), SQL routing from Phase 4, and
Phase 2 hosting live on AWS: **https://befb6gm88e.execute-api.eu-north-1.amazonaws.com/**
Every push to `main` that passes CI deploys itself. Next: Phase 4 hybrid search and evaluation.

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

## Hosted deployment (AWS, eu-north-1)

```mermaid
flowchart LR
    user((Browser / API client)) --> apigw["API Gateway HTTP API<br/>2 req/s, burst 10"]
    apigw --> lambda["Lambda · python3.14 · arm64<br/>same FastAPI app via Mangum"]
    lambda <--> bedrock(("Amazon Bedrock<br/>Qwen3 32B · Titan Embed V2"))
    lambda --> neon[("Neon Postgres + pgvector")]
    lambda -. cold start .-> sm["Secrets Manager<br/>DB URL · read-only password"]
```

The same code runs locally and in the cloud; `AI_PROVIDER=bedrock` switches answers and
embeddings from Ollama to Bedrock. Both models run in-Region (no cross-Region inference),
chosen by a bake-off on the radar's own prompts (Qwen3 32B and Nova Lite 4/4 on text-to-SQL,
gpt-oss-120b 2/4, gpt-oss-20b 1/4).

| Concern | Choice |
|---|---|
| Spend control | API throttling (2 req/s, burst 10); `maxTokens` on every Bedrock call; only two models allowed by IAM |
| Secrets | Secrets Manager, read at cold start; values never in Terraform state or env vars |
| Model-written SQL | `radar_ro` role: SELECT on structured tables only, read-only transactions, 5 s timeout — set per transaction so it survives Neon's pooler |
| Logs | CloudWatch, 7-day retention |
| CI deploys | `basin-radar-ci` user whose key can only update this function's code; GitHub OIDC is blocked by the project's managed SCP (`iam:*Provider*`) |

```bash
python -m infra.seed_cloud_db   # once: schema + data into Neon, regulation text re-embedded with Titan
python -m infra.deploy --plan   # build the arm64 zip, show the Terraform plan
python -m infra.deploy          # apply, then store the DB settings in Secrets Manager
```

After that, pushes to `main` deploy code automatically (CI builds the zip, uploads it, smoke-tests `/health` and `/ask`).
`python -m infra.deploy` is still how infrastructure changes go out; `python -m infra.ci_key` creates or rotates
the CI key straight into GitHub secrets.

Needs `aws login --profile basin-radar`, Terraform, and `NEON_DATABASE_URL` in `.env`.
Remove everything with `terraform -chdir=infra/terraform destroy`.

## Analytics (Databricks, Phase 5)

A batch copy of the structured tables, modelled as bronze → silver → gold Delta tables in
Databricks Free Edition (catalog `workspace`, schema `default`). The notebooks live in `batch/`
as Databricks source files, so they diff like normal Python.

| Layer | Tables | Holds |
|---|---|---|
| Bronze | `bronze_operators`, `bronze_wells`, `bronze_permits`, `bronze_production_monthly`, `bronze_eia_crude_production_monthly` | The exported CSVs as-is (all strings) plus `_source_file` and `_ingested_at` |
| Silver | `silver_operators`, `silver_wells`, `silver_production` | Typed and cleaned. API numbers must match `NN-NNN-NNNNN-NN-NN`; production is unique per `(api_number, production_month)`; wells carry the operator's canonical name |
| Gold | `gold_basin_activity`, `gold_well_trends`, `gold_operator_league` | Per month: active wells (`days_on > 0`), oil, gas, BOE, average days on. Per well and month: oil change vs the previous month, `rising` / `declining` / `stable` at ±5 %. Per operator: well count, cumulative oil and BOE, rank |

**Units.** `production_month` is the first day of the month (a date). `oil_bbl` and `water_bbl`
are barrels (`decimal(14,2)`), `gas_mcf` is thousand cubic feet (`decimal(16,2)`).
`boe` = `oil_bbl + gas_mcf / 6`, i.e. **1 boe = 6 Mcf**.

### Steps

1. Export the local tables (needs `docker compose up -d db`):
   `python -m batch.export_tables` → five CSVs in `data/processed/` (not committed).
2. Sign up for [Databricks Free Edition](https://www.databricks.com/learn/free-edition).
3. **Catalog → workspace → default → Create → Volume**, name it `radar`. Open it, create a
   folder `raw`, and upload the five CSVs, so the files sit at `/Volumes/workspace/default/radar/raw/`.
4. **Workspace → Import** the three files from `batch/` (`01_bronze.py`, `02_silver.py`,
   `03_gold.py`); they open as notebooks. Run them in order on serverless compute. `02_silver`
   stops with an error if a duplicate key or malformed API number gets through.
5. **SQL Editor**: check gold is queryable, e.g. `SELECT * FROM workspace.default.gold_operator_league ORDER BY oil_rank`.
6. **Dashboards → Create dashboard** with three tiles:
   - Line chart, basin oil by month: `SELECT production_month, total_oil_bbl, active_wells FROM gold_basin_activity ORDER BY 1`
   - Bar chart, operator league: `SELECT operator_name, cumulative_oil_bbl FROM gold_operator_league ORDER BY oil_rank`
   - Bar or pie, well trends in the latest month: `SELECT trend, count(*) AS wells FROM gold_well_trends WHERE production_month = (SELECT max(production_month) FROM gold_well_trends) AND trend IS NOT NULL GROUP BY trend`
7. Screenshot the dashboard to `docs/databricks-dashboard.png` and link it here.
8. Confirm nothing is left running: **Compute** shows no active SQL warehouse or cluster
   (serverless stops by itself when idle; stop a warehouse by hand if one is on).
