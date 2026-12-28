# How to debug a bad answer

For whoever gets a complaint, a thumbs-down or the 5xx alarm email. Every `/ask` saves a
**trace**: each model call and tool call behind the answer, in order, with what it was sent,
what came back, how long it took, its tokens and its estimated cost. Traces are kept 30 days.

Reading the live site's traces needs `NEON_DATABASE_URL` in `.env`: the laptop that deploys
has it. Without `--cloud`, the commands below read your local database instead.

## 1. Find the trace

- **From the page:** the id under the answer, such as `trace 2238ddb548a90423`. One click selects
  it for copying.
- **From a complaint with no id:** `python -m ingest.trace --cloud` lists the 20 latest
  traces with their time, route, outcome, latency, rating and question.
- **From thumbs-downs and failures:** `python -m ingest.trace --cloud --bad` lists only those.
  `-1` after the latency marks a thumbs-down; `FAILED` marks an error.
- **From the alarm email:** start with `--bad` and look for `FAILED` near the alarm's time. If
  nothing is there, the request failed before its trace started, or the trace couldn't be saved
  (the database was down). The Lambda's log has the rest:
  `aws logs tail /aws/lambda/basin-radar-api --since 1h --region eu-north-1 --profile basin-radar`.

## 2. Read it top to bottom

```bash
python -m ingest.trace --cloud <id>          # long texts cut to 400 characters
python -m ingest.trace --cloud <id> --full   # everything, system prompt and history included
```

The header gives the route, the outcome, the latency, the model cost and the rating. Each step
gives its name, `model` or `tool`, and milliseconds; a model step adds the model, its tokens and
its cost. `in:` is what the step was given and `out:` what came back. For a model step, `in:`
shows the end of the current request, where the question and the context are. `--full` shows
the whole message list instead: the system prompt, the earlier turns and the tool results
recorded in them.

Trimmed, from a test run with a scripted model, so every time is 0 ms:

```text
trace 48b8fc95985fff23  2026-12-28 19:54:15 UTC  route HYBRID  answered  0.0 s  $0.000468  thumbs down
question: How many wells are in the database, and what does section 43-02-03-60.2 say?
answer:   The database holds the wells counted in [1].

1. route  model  0 ms  qwen.qwen3-32b-v1:0  1000 in / 10 out tokens  $0.000156
   in:  (515 chars; --full shows all) …Question: How many wells are in the database, and what…
   out: HYBRID

2. sql  model  0 ms  qwen.qwen3-32b-v1:0  1000 in / 10 out tokens  $0.000156
3. run_sql  tool  2 ms
   in:  {"sql": "SELECT count(*) AS wells FROM wells"}
   out: rows: 1
        wells
        0
4. embed  model  0 ms  amazon.titan-embed-text-v2:0  12 in / 0 out tokens  $0.000000
5. search_documents  tool  13 ms
6. answer  model  0 ms  qwen.qwen3-32b-v1:0  1000 in / 10 out tokens  $0.000156
```

The steps, in the order they can appear:

| Step | Kind | What it is |
|---|---|---|
| `flaring_duration_rule`, `lookup_well` | tool | A fixed rule answered without the model: the flaring time limit, or a well named by API number or name. |
| `route` | model | Classifies the question as SQL, DOCS or HYBRID. |
| `sql` | model | Writes the query. Up to 3 attempts: each failed one is followed by another `sql` step that is told the error. |
| `run_sql` | tool | Runs it as the read-only role. `out:` is the rows, or `rejected or failed:` and the reason. |
| `embed` | model | Turns the question into a vector for the document search. |
| `search_documents` | tool | The regulation chunks found: title, score and the first 200 characters of each. |
| `answer` | model | Writes the answer from the numbered context. |
| `summary` | model | Only in long conversations: older turns replaced by a summary (`api/history.py`). |

## 3. Which step went wrong

Read the steps in order, and stop at the first output that is wrong. Later steps can only work
with what they were given.

| Symptom | Look at | Usual cause | Where to fix it |
|---|---|---|---|
| Numbers where it should quote a rule, or the reverse | `route` out | The router misread the question | `ROUTER_PROMPT` in `api/router.py` |
| A wrong number | `sql` out, then `run_sql` | A wrong filter, join or year | The examples in `SQL_PROMPT`, `api/router.py` |
| A follow-up lost what came before ("and in 2020?" forgot the operator) | `sql` with `--full`: is the earlier turn in the messages? | History not loaded, or summarized away | `api/history.py` (`KEEP`, `COMPACT_AT`) |
| `rejected or failed` in `run_sql` | Its `out:` and the next `sql` attempt | `clean_sql` refused it, or Postgres rejected it | `clean_sql` and `SQL_PROMPT`, `api/router.py` |
| "Can't answer" although the data covers it | `sql` out says `NO_SQL`, or `run_sql` returned 0 rows | The model thinks the tables can't answer, or used dates outside the data | `SQL_PROMPT`; `data_ranges()` gives the model the data's date ranges |
| The wrong regulation, or none | `search_documents` out | The right section isn't in the top k | `api/retrieval.py` (hybrid search); naming the section number in the question is a quick test |
| The right data, but the answer misstates it | `answer` in and out | The model misread or added to the context | The answer prompt in `answer_question`, `api/main.py` |
| `FAILED` with `502: model service unavailable` | The error line, and the last step: a model step whose `out:` starts `failed:` | Bedrock throttled, down, or denied by the $10 budget action (`AccessDeniedException`) | Budgets console > `basin-radar-monthly` > Action history |
| `FAILED` with anything else | The error line, then the Lambda log | A bug, or the database | The traceback in the log |
| Slow | `ms` on each step | Usually the model steps; each SQL retry adds one | |
| Expensive | Tokens on each step | Input grows with the conversation until a `summary` step | `api/history.py` |

## 4. Fix it, then keep it fixed

1. Reproduce it: ask the same question, after the same earlier turns if it was a follow-up.
   Locally the models are Ollama's 8B ones and the live site's are Qwen3 32B and Titan, so a
   local run can behave differently. The trace's `--full` input is the exact prompt to replay.
2. Change the prompt, rule or code from the table above.
3. Add the question to `eval/gold.jsonl` with the route and sources it should have, or, for a
   follow-up, the whole conversation to `eval/conversations.jsonl`, so `python -m eval.run_eval`
   catches it if it breaks again. `python -m ingest.trace --cloud --gold` prints every
   thumbs-down answer in that format; correct its route, answerable and sources before adding it.

## 5. Latency and cost per route

`GET /stats` on the live site, or `curl -s <url>/stats`, gives for each route and in total:
requests, answered, errors, median (`p50_ms`) and 95th-percentile (`p95_ms`) latency, model cost
per 1,000 answers, and thumbs up and down. The figures cover the traces kept, so the last 30
days. Questions and answers never leave the traces table.

- **Latency** is measured inside the API: from the start of `/ask` to the answer. It leaves out
  Lambda cold starts, API Gateway and the network. Failed requests are left out.
- **Cost** is model tokens only, at AWS list prices for eu-north-1 (on-demand, Price List
  version 20261223182958). Qwen3 32B costs $0.15 per million input tokens and $0.60 per million
  output tokens. Titan Text Embeddings V2 costs $0.021 per million input tokens. Lambda, API
  Gateway and Neon aren't counted. Local Ollama models cost 0. Prices live in `PRICES` in
  `ingest/trace.py`: update them there when AWS changes them.

## The 5xx alarm

CloudWatch alarm `basin-radar-api-5xx` emails `BUDGET_EMAIL` when the API returns any 5xx in a
5-minute window, and again when a window passes without one. It exists because of the 19 Dec
outage ([postmortem](postmortem-2026-12-19.md)): 500s for 4 days, every deploy green, found only
when a user reported it.

- It needs `BUDGET_EMAIL` in `.env` and `python -m infra.deploy`. AWS then emails a
  confirmation link; nothing arrives until it is clicked.
- Test the whole path, email included:
  `aws cloudwatch set-alarm-state --alarm-name basin-radar-api-5xx --state-value ALARM --state-reason test --region eu-north-1 --profile basin-radar`.
  It prints nothing. The ALARM email arrives within a minute; the next 5-minute check sets the
  alarm back to OK, which sends a second email.
- Its current state:
  `aws cloudwatch describe-alarms --alarm-names basin-radar-api-5xx --region eu-north-1 --profile basin-radar --query "MetricAlarms[].StateValue"`.
  An empty `[]` means the alarm doesn't exist: check `BUDGET_EMAIL` and run `python -m infra.deploy`.
- A 502 can be the budget action at work, not a bug: see the table above.
