# Basin Radar
[![ci](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml/badge.svg)](https://github.com/Traxbay/basin-radar/actions/workflows/ci.yml)

North Dakota's oil and gas answers live in two places: numbers in the state's well and production
records, and rules in long legal PDFs. An analyst, regulator or engineer has to query one and read
the other. **Basin Radar answers plain-English questions from both, with a citation for every
claim, and refuses when the evidence isn't there.** Data questions become SQL that runs under a
read-only role; regulation questions use hybrid search over the actual statutes; questions that
need both get both.

**Live:** https://befb6gm88e.execute-api.eu-north-1.amazonaws.com/ (first request after idle
takes ~5 s). Try *"What does section 43-02-03-60.2 say?"*, *"Which county produced the most gas
in 2024?"* or *"How much gas did McKenzie County wells produce in 2024, and how long may a well
flare gas under state law?"*

```mermaid
flowchart LR
    q((Question)) --> api["FastAPI on Lambda<br/>/ask · /graphql"]
    api --> router{"Router<br/>SQL · DOCS · HYBRID"}
    router -- SQL --> ro[("Postgres<br/>read-only role, 5 s")]
    router -- DOCS --> hs["Hybrid search<br/>named sections · vectors · keywords"]
    hs --> pg[("pgvector<br/>274 regulation chunks")]
    api <--> llm(("LLM<br/>Bedrock or Ollama"))
    pdf["Regulation PDFs"] --> kafka[["Redpanda"]] --> enr["Enricher<br/>chunk · embed"] --> pg
    csv["NDIC wells, production,<br/>permits · EIA"] --> ro
```

## Quickstart

Needs Docker, Python 3.14 and [Ollama](https://ollama.com) with `ollama pull llama3.1:8b` and
`ollama pull nomic-embed-text`. In a virtual environment:

```bash
cp .env.example .env && pip install -r requirements.txt
docker compose up -d        # Postgres + pgvector, Redpanda, the API, the enricher
python -m ingest.load       # sample wells/production/permits; regulation PDFs to the enricher
```

Then open http://localhost:8000/ (GraphQL explorer at `/graphql`). From a fresh clone this took
2.5 minutes to a correct cited answer, with the Ollama models already downloaded.

## Results

| What | Score | How measured |
|---|---|---|
| Regulation search, recall@8 | 0.64 → **0.97** (dense → hybrid) | 36 gold questions, `python -m eval.run_eval`; CI blocks a change that lowers it |
| …questions that cite a section | 0.12 → **1.00**; 0.00 → **1.00** on 5 written after the design froze | same |
| Router accuracy (SQL / DOCS / HYBRID) | 44/45 | same, local llama3.1:8b |
| Answered / correct refusals | 39/42 / 3/3 | same |
| Citation faithfulness | 39/39 answers fully supported by their cited passages | read by hand, `eval/results/` |
| Live site, Qwen3 32B: single questions | 41/42 answered, 3/3 refused; median 3.6 s | 45 gold questions, [scorecard](docs/scorecard.md) |
| Live site: follow-up conversations | 8/13 right on every turn | 13 conversations, same |

Fine-tuning (Phase 3) and the Databricks analytics (Phase 5) are built; their results wait on a
Colab training run and a Databricks run (see their sections below). What comes next, and why, is
in [docs/plan.md](docs/plan.md).

## Design decisions

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Model-written SQL | Read-only role, read-only transactions, 5 s timeout, filter checks | Prompt rules only | A prompt is a request; database permissions can't be argued with |
| Regulation search | Named sections first, then dense + keyword fused (RRF) | Dense vectors only | Embeddings can't tell section numbers apart: citation recall 0.12 → 1.00 |
| Event backbone | Kafka API (Redpanda) | Cron + queue | Learning goal: replay, dead-letter, at-least-once. At this volume a cron job would be the production call |
| Well key | API number | Well name | Names repeat across counties and operators |
| Units | In column names (`oil_bbl`, `gas_mcf`) | Convention + docs | Silent unit bugs are the costliest error in this domain |
| Vectors | pgvector HNSW in the same Postgres | Dedicated vector DB | Joins with the documents table, one database to run |
| Hosting | Lambda + HTTP API, 2 req/s throttle | Containers | Spiky, mostly idle traffic; scales to zero; caps spend |
| Cloud model | Qwen3 32B in-Region | Cross-Region profiles | The project is single-Region; won a 4-way bake-off on the radar's own prompts |
| Secrets | Secrets Manager, written by the deploy script | Terraform variables | Values never land in Terraform state or env vars |
| CI to AWS | Key that can only update this function's code | GitHub OIDC | OIDC providers are denied by the project's managed policy |

## At 100× scale

- **Real NDIC data** (every well, decades of months): partition production by month and serve
  aggregates from the gold tables (Phase 5) instead of scanning raw rows per question.
- **Database next to compute**: the Neon database is in a different Region from the Lambda;
  co-locate them, with pooling, before anything else.
- **Search**: add the GIN index on `to_tsvector(content)` that `api/retrieval.py` marks, look up
  order and form numbers the way section numbers are, and re-tune HNSW for millions of chunks.
- **Cost per answer**: replace the 32B SQL model with the fine-tuned small one (Phase 3) and cache
  frequent answers.
- **Quality gate**: search is gated in CI; gate answers too, which needs a model in CI.
- **Users**: authentication and per-user quotas instead of one global throttle.

## Limitations

- Wells, production and permits are a **generated sample** in NDIC's format
  (`data/sample/generate.py`, fixed seed); the regulations and EIA figures are real.
- The corpus is 3 regulation documents; the gold set is 45 questions by one author, and the
  faithfulness review was done by one reader.
- The hosted model's faithfulness isn't judged yet ([docs/scorecard.md](docs/scorecard.md)).
- The cloud database is in another Region than the API and is shared with another app.
- Terraform state is local; infrastructure changes deploy from a laptop (code deploys from CI).
- No user accounts: API keys give callers their own quotas, everyone else shares one; the
  known gaps are in [docs/security.md](docs/security.md). GraphQL production lookups are N+1
  (limits are clamped).

## Data sources & licensing

- **Code**: MIT, see [LICENSE](LICENSE).
- **Regulations**: North Dakota Century Code ch. 38-08 and Administrative Code ch. 43-02-03
  (ndlegis.gov), and NDIC Order 24665 guidance (dmr.nd.gov): public law, fetched from Internet
  Archive snapshots so every build reads the same text (`ingest/regs.py`).
- **EIA**: North Dakota crude production (series MCRFPND1) from the EIA Open Data API; US
  government data, attributed to the U.S. Energy Information Administration.
- **Wells, production, permits**: synthetic, generated by this repo; no NDIC records are copied.
- **Models**: Llama 3.1 (Llama 3.1 Community License), nomic-embed-text (Apache 2.0), Qwen3
  (Apache 2.0) and Amazon Titan Text Embeddings V2 (AWS service terms).

## How a question is answered

By default `/ask` routes each question: **SQL** (counts, totals, rankings from wells, permits and
production), **DOCS** (regulation text) or **HYBRID** (both). Model-written SQL runs as a
SELECT-only role in read-only transactions with a 5 s timeout, and is shown as the answer's
source. Exact well lookups (API number or a name like "Aamodt 3-31H") and the flaring time limit
are answered deterministically, without the model choosing.

**Agent (Week 4), which the web page uses.** A request with `"agent": true` is answered by
`api/agent.py` instead: Qwen3 on Bedrock picks among three tools (`query_database`,
`search_regulations`, `lookup_well`) through the Converse API's tool use, writing each tool
input in its own words, for at most 4 model calls. It sees earlier turns as questions and
answers only, plus the sources the previous answer cites, in full: a follow-up may cite those
again without a lookup. It is asked again if its first reply neither looks anything up nor cites
them, and refuses rather than give an answer with no sources. The fixed answers above still come
first, and the SQL guards stay inside `query_database`. The web page sets the flag when
`/health` reports `"agent": true`, which it does on Bedrock; API calls without the flag get the
routing above. `python -m eval.run_eval --url ... --agent` measures the agent, and `/stats`
reports its answers as route `AGENT`. Its results, and why the web page switched to it on 29
December: [docs/agent-memo.md](docs/agent-memo.md).

Send a `session_id` with `/ask` (the web page starts one per page load or "New chat") and every model call sees
that conversation's earlier turns, including the SQL it ran and the documents it found, so
follow-ups like "and in 2020?" work. History lives in `chat_sessions`; past 30 messages the
oldest are replaced by a model-written summary and the last ~20 are kept. The system prompt is
never stored: it is sent fresh on every call. A conversation idle for 30 days is deleted.

Every `/ask` saves a **trace** in `traces`: each model and tool call behind the answer, with
what it was sent, what came back, its latency, tokens and estimated cost. The page shows the
trace id under each answer, with 👍/👎 buttons that save a rating to it (`POST /feedback`).
`python -m ingest.trace [--cloud] [--bad] [<id>]` lists traces or shows one step by step, and
`GET /stats` gives median and 95th-percentile latency, model cost per 1,000 answers and ratings
for each route. Traces hold people's questions and answers, so they stay in the database (the
read-only role can't read them) and are deleted after 30 days. To find the step that went wrong
in a bad answer, see [docs/runbook-bad-answer.md](docs/runbook-bad-answer.md).

```graphql
{ wells(county: "053", limit: 3) { apiNumber wellName operator
    production(months: 3) { productionMonth oilBbl gasMcf daysOn } } }
```

## Event pipeline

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

## Evaluation

`eval/gold.jsonl` holds 45 questions with the section that answers each one (matched by section
number, so the set works on any database), plus database, hybrid and unanswerable questions.
`eval/conversations.jsonl` holds 13 conversations whose later questions only make sense after
the earlier ones. `eval/injection.jsonl` holds 5 prompt-injection attacks
([docs/security.md](docs/security.md)).

```bash
python -m eval.run_eval                       # search, then answers from this checkout's app
python -m eval.run_eval --url https://befb6gm88e.execute-api.eu-north-1.amazonaws.com \
    --model "qwen.qwen3-32b-v1:0 (Bedrock)"   # answers from the live site
    # add --agent to send the same questions to the agent (results: hosted-agent.json)
python -m eval.judge --calibrate --cloud      # the faithfulness judge vs 39 hand-checked answers
python -m eval.judge eval/results/hosted.json --cloud   # judge a run against its traces
python -m eval.scorecard                      # local and hosted runs side by side
python -m eval.run_eval --injection --url <URL> --model <M> [--agent]   # attacks on the live site
python -m eval.run_eval --injection --cloud --agent   # also a planted passage (laptop, Bedrock)
python -m ingest.trace --cloud --gold         # thumbs-down answers as new test cases
```

The latest scorecard, written up for a customer: [docs/scorecard.md](docs/scorecard.md).

**Release gate.** CI's `search` job loads the three regulation PDFs into a fresh database with
the local embedding model and runs `python -m eval.run_eval --retrieval-only --check`. It fails
if hybrid recall@5 or recall@8 drops below today's 0.944 and 0.972 (`GATE` in
`eval/run_eval.py`), and deploys wait for it. Two deliberate breaks were blocked: removing the
section-number lookup (recall@8 0.75, [run](https://github.com/Traxbay/basin-radar/actions/runs/52387203017))
and a PDF cleanup that merged line breaks, which every unit test passed (recall@8 0.06,
[run](https://github.com/Traxbay/basin-radar/actions/runs/52388081621)).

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
and fusing named sections in as one more vote (citation recall 0.62 at the time; on today's
search it ties, because the named section already ranks first in both lists).

**Answers** (Phase 4: local llama3.1:8b, hybrid search, before chat history):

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
| Spend control | API throttling (2 req/s, burst 10); daily quotas per API key, and one that callers without a key share (500); `maxTokens` on every Bedrock call; only two models allowed by IAM |
| Secrets | Secrets Manager, read at cold start; values never in Terraform state or env vars |
| Model-written SQL | `radar_ro` role: SELECT on structured tables only, read-only transactions, 5 s timeout — set per transaction so it survives Neon's pooler |
| Logs | CloudWatch, 7-day retention |
| CI deploys | `basin-radar-ci` user whose key can only update this function's code; GitHub OIDC is blocked by the project's managed SCP (`iam:*Provider*`) |

```bash
python -m infra.seed_cloud_db   # once: schema + data into Neon, regulation text re-embedded with Titan
python -m infra.deploy --plan   # build the arm64 zip, show the Terraform plan
python -m infra.deploy          # apply, then store the DB settings in Secrets Manager
```

After that, pushes to `main` deploy code automatically (CI builds the zip, uploads it, smoke-tests `/readyz` and a two-question conversation, and checks that the answer was traced).
Schema changes after the first seed are migrations in `ingest/db.py`: the API applies pending ones when it starts, and `/readyz` returns 503 while one is pending ([why](docs/postmortem-2026-12-19.md)).
`python -m infra.deploy` is still how infrastructure changes go out; `python -m infra.ci_key` creates or rotates
the CI key straight into GitHub secrets.

Needs `aws login --profile basin-radar`, Terraform, and `NEON_DATABASE_URL` in `.env`.
Set `BUDGET_EMAIL` in `.env` for a $10/month AWS budget: it emails at $8 actual or $10 forecast spend, and at $10 actual it denies Bedrock to the Lambda, so `/ask` returns 502 until you reverse it (Budgets console > `basin-radar-monthly` > Action history > Reverse). Billing data lags by hours, so spend can pass $10 before the cut-off.
`BUDGET_EMAIL` also gets the 5xx alarm: an email when the API returns a 5xx in a 5-minute window, and again when it recovers. Click the confirmation link AWS sends first; the [runbook](docs/runbook-bad-answer.md#the-5xx-alarm) has a one-line test.
Remove everything with `terraform -chdir=infra/terraform destroy`.

### From an AI app (MCP), and API keys

`https://befb6gm88e.execute-api.eu-north-1.amazonaws.com/mcp` is an MCP server (Streamable
HTTP, `api/mcp.py`) with the agent's three tools: `query_database`, `search_regulations` and
`lookup_well`.

- **Claude** (web or desktop): Settings > Connectors > Add custom connector, with that URL. It
  calls without a key, on the shared quota.
- **Claude Code**: `claude mcp add --transport http basin-radar <URL>/mcp --header
  "Authorization: Bearer <key>"`.

A key gives a caller its own daily quota for `/ask` and the tools, and conversations of its own.
Send it as `Authorization: Bearer <key>`. Callers without one share 500 requests a day. A key
that isn't valid gets 401, a used-up quota 429 (it resets at 00:00 UTC).

```bash
python -m api.keys --cloud create acme --per-day 1000   # prints the key once: hand it over
python -m api.keys --cloud list                         # today's requests per key
python -m api.keys --cloud revoke acme
```

What happens to what people send, and who can read it: [docs/security.md](docs/security.md).

### Another state's data

Everything about North Dakota that isn't code is in
[datasets/north-dakota.toml](datasets/north-dakota.toml): counties, how the exports name their
columns, the regulations, and the SQL model's examples. `DATASET=<name>` serves another file
instead. Taking a new dataset from raw files to answered questions:
[docs/onboarding.md](docs/onboarding.md). A 5-minute demo: [docs/demo.md](docs/demo.md).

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
- **Baselines**, llama3.1:8b via Ollama: **38.4%** zero-shot, and **61.6%** with the production
  prompt's six examples (few-shot). Few-shot, 94.9% of its SQL is valid, 67.9% of SQL questions
  are correct and 0/8 NO_SQL questions; it invents date filters and answers "how many rigs"
  with a well count. Comparison table and the fine-tune-or-prompt call:
  [ml/finetune/README.md](ml/finetune/README.md#results-86-test-questions-shapes-never-seen-in-training).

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
