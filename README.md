# Basin Radar
[![ci](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml/badge.svg)](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml)

Oil & gas document-intelligence and flaring-analytics platform for North Dakota (Bakken).
Status: Phases 0, 1, 2 and 4 complete (RAG service, event log, GraphQL, AWS hosting, SQL
routing, hybrid search, evaluation). Live: **https://befb6gm88e.execute-api.eu-north-1.amazonaws.com/**
Every push to `main` that passes CI deploys itself.

`/ask` routes each question: **SQL** (counts, totals, rankings from wells, permits and
production), **DOCS** (regulation text) or **HYBRID** (both). Model-written SQL runs as a
SELECT-only role in read-only transactions with a 5 s timeout, and is shown as the answer's source.
Regulation search is hybrid: sections the question names, then vector and keyword results fused
(recall@8 0.64 → 0.97 on the gold set; see [Evaluation](#evaluation-phase-4)).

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

## Evaluation (Phase 4)

`eval/gold.jsonl` holds 45 questions with the section that answers each one (matched by section
number, so the set works on any database), plus database, hybrid and unanswerable questions.
`python -m eval.run_eval [--search dense|hybrid] [--retrieval-only]` scores it.

**Retrieval** — recall@8, the share of expected sections found in the top 8 chunks:

| Question style | n | Dense only | Hybrid |
|---|---|---|---|
| Plain English ("How soon after a well is plugged must the land be restored?") | 21 | 0.95 | 0.95 |
| Cites a section ("What does 43-02-03-60.2 say?") | 8 | 0.12 | **1.00** |
| Cites a section, written *after* the design was frozen | 5 | 0.00 | **1.00** |
| All | 36 | 0.64 | **0.97** |

Embeddings can't tell one section number from another, so dense search failed every question
that names a section. Hybrid search (`api/retrieval.py`) puts the sections a question names first,
then fuses dense and keyword results with reciprocal rank fusion. Variants that lost on the gold
set: any-word keyword matching (plain recall fell to 0.86: Postgres ranking has no word rarity)
and fusing named sections in as one more vote (citation recall 0.62).

**Answers** (local llama3.1:8b, hybrid search):

| Metric | Score |
|---|---|
| Router accuracy (SQL / DOCS / HYBRID) | 44/45 |
| Answered, of answerable questions | 39/42 |
| Correct refusals, of unanswerable questions | 3/3 |
| Citation faithfulness: answers whose every claim is supported by the passage it cites | 39/39 |

Faithfulness was checked by reading each answer against its cited passages (answers are in
`eval/results/`). One answer is faithful but incomplete: asked whether rock samples must be kept,
it describes the mudlogger rule and stops before the sample-preservation sentence.

Failure modes, with examples:
- **Retrieval miss → safe refusal.** "What is the maximum fine…?" never retrieves 38-08-16
  (penalties): the question shares no words with "civil penalty… twelve thousand five hundred
  dollars". The radar refuses rather than guessing.
- **Wrong SQL caught by the guard.** "Which operator has the most plugged wells?" — the model
  grouped by county instead of operator; the answer step noticed the mismatch and returned the
  rows as `answered: false`, not as an answer.
- **Right chunk, ranked too low.** "Tell me about Order 24665." finds the order at rank 6–8, but
  answers use the top 5, so it refuses. Order numbers are not looked up like section numbers yet.
- **Router mislabel.** "How is the value of illegally flared gas worked out for taxes and
  royalties?" is labelled HYBRID (it's DOCS); the SQL half finds nothing and the documents answer.
- **Fixed after the eval:** a two-part question ("how much gas did McKenzie produce, and how long
  may a well flare?") lost its data half to the flaring shortcut; the model sometimes cited
  `[n]` or `[1.n.b]` literally. Both are fixed and covered by tests.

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
