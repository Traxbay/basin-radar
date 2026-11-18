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

## Fine-tuning (Phase 3)

A LoRA fine-tune that teaches a small model (`Qwen/Qwen2.5-1.5B-Instruct`) to write this
database's SQL, to replace the larger model that writes SQL today. Details in
[ml/finetune/README.md](ml/finetune/README.md).

- **Data**: 606 question → SQL pairs from 60 templates (10 of them unanswerable, target
  `NO_SQL`), with the exact production prompt as input. Every target passes the production
  guards and runs as `radar_ro`. Split 70/15/15 (seed 42) **by template**, so test questions
  are shapes the model never trained on.
- **Metric**: execution accuracy on the test split (86 questions). The predicted SQL must
  return the same rows as the target, or both must say `NO_SQL`. One attempt per question.
- **Baseline**, llama3.1:8b via Ollama: **61.6%** execution accuracy, with 94.9% of its SQL
  valid, 67.9% correct on SQL questions and 0/8 on NO_SQL questions. It invents date filters
  and answers "how many rigs" with a well count.

Train it yourself on a free GPU:

1. Open [colab.research.google.com](https://colab.research.google.com), *File → Upload notebook*,
   pick `ml/finetune/train_sql_lora.ipynb`, then *Runtime → Change runtime type → T4 GPU*.
2. *Runtime → Run all*. When the upload button appears, choose `train.jsonl`, `valid.jsonl`
   and `test.jsonl` from `ml/finetune/`. Training takes about 30–45 minutes.
3. The last cell downloads `sql-lora.zip`, which holds the adapter and two prediction files.
   Unzip it into `ml/finetune/` and score both locally (the db container must be up):

```powershell
python -m ml.finetune.eval_sql --predictions ml/finetune/predictions_base.jsonl
python -m ml.finetune.eval_sql --predictions ml/finetune/predictions_lora.jsonl
```
