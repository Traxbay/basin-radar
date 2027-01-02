# Plan: Basin Radar toward an AI / forward deployed engineer role

Written 28 Dec 2026. It revises the two earlier plans: the README's Phases 0–6, and the AI-agents
plan (chat history, then an agent loop with tools, then prompt logging, then a small eval set).
When a week's PR merges, update its **Status** line.

## Where the original plan stands

| Item | Status | Revision |
|---|---|---|
| Phases 0–2, 4 and 6 (search over the regulations, event pipeline, AWS hosting with CI deploys, hybrid search with the 45-question eval, README) | Done | Keep. No more work on the Kafka pipeline or GraphQL |
| Phase 3: fine-tuning a small model to write SQL | Built; the Colab training run never happened | Limit it to one evening plus a one-page "fine-tune or keep prompting" memo |
| Phase 5: Databricks analytics | Built; never run | Optional: only if your employer's customers use Databricks |
| Chat history | Live since 19 Dec | Finish it properly: the deploy missed a database change (Week 1) |
| Agent loop with tools | Not started | Keep it, but after tracing and evals, so you can measure whether it beats today's fixed pipeline (router 44/45) |
| Prompt logging | Not started | Expand into full tracing: every model and tool call behind an answer, with latency and cost |
| Small eval set | A single-turn set of 45 questions exists | Add multi-turn follow-ups, an automated faithfulness check and a CI gate |

## What an FDE role needs that the project doesn't show yet

A forward deployed engineer gets an AI system working inside a customer's environment:

- connecting it to their data and tools,
- proving it works with evals,
- passing their security review,
- debugging it in production,
- explaining the trade-offs in writing.

Basin Radar already shows that you can build and deploy. It doesn't yet show tracing, evals that
block bad releases, real tool-calling agents, a way in for other tools (MCP, API keys), a security
story, onboarding a new customer's data quickly, or the writing that goes with each of these.

## The plan: 6 weeks, each one PR plus one written piece

Each week is sized for a few evenings. If the job starts sooner, weeks 1–3 give you the most for
the time. The tools can change to match the new role's stack (Azure, OpenAI, Anthropic,
Snowflake…); the weeks stay the same.

### Week 1: finish chat history properly

- **Build:**
  - Database changes ship with the code and apply on deploy.
  - `/readyz` fails if a table is missing; before, it only ran `SELECT 1`.
  - The CI smoke test sends a two-question conversation with a session id; before, it sent none.
  - Old conversations expire.
- **Done when:** the 19 Dec failure would have failed CI before reaching users. That deploy
  succeeded, but every question from the web page got HTTP 500.
- **Write:** a blameless postmortem of that incident.
- **Status:** merged in PR #5 on 28 Dec 2026, with the postmortem in
  [postmortem-2026-12-19.md](postmortem-2026-12-19.md).
  "Done when" is partly met. The 19 Dec failure can't recur: the API now creates its tables
  before it serves a request. A migration that fails turns CI red about 2 minutes after the
  merge, but by then the code is live. Stopping it before users see it is an open follow-up in
  the postmortem.

### Week 2: tracing (the old plan's "prompt logging")

- **Build:**
  - Record every model call and tool call behind each answer: step, model, prompt, output,
    latency, tokens, estimated cost.
  - Show a trace id under each answer.
  - Add thumbs up/down buttons that save to that trace.
  - Alarm on 5xx responses from `/ask` (a follow-up from the postmortem).
- **Done when:** you can open any bad answer and see which step went wrong, and you can quote
  median and 95th-percentile latency, and cost per 1,000 answers, for each route.
- **Write:** a "how to debug a bad answer" runbook.
- **Status:** merged in PR #6 on 28 Dec 2026, with the runbook in
  [runbook-bad-answer.md](runbook-bad-answer.md). The 5xx alarm was applied and tested end to
  end the same day. "Done when" is met. The first baseline comes from the live site's `/stats` on
  28 Dec. It covers the 45 evaluation questions, each its own conversation (ids
  `eval-20261228-NN`), plus 7 database questions from CI and testing:

  | Route | Answers | Median | 95th percentile | Model cost per 1,000 answers |
  |---|---|---|---|---|
  | SQL | 13 | 2.8 s | 5.2 s | $0.38 |
  | DOCS | 30 | 2.7 s | 3.2 s | $0.54 |
  | HYBRID | 9 | 4.2 s | 5.2 s | $0.86 |
  | All | 52 | 2.8 s | 4.8 s | $0.55 |

  Latency is measured inside the API, so it leaves out cold starts and the network. Cost is
  model tokens at list price. A 95th percentile from 9 or 13 answers is rough. The same run was
  the hosted model's first pass over the 45 questions:
  - 38 of 45 came back on the expected route. All 7 misses sent a regulation question to
    HYBRID, which adds a database step.
  - 41 of the 42 answerable questions were answered. The one miss was "Tell me about Order
    24665." (trace `9c51dcc3ada83fe0`).
  - All 3 unanswerable questions were refused.

  These are inputs for Week 3.

### Week 3: evals that block bad releases

- **Build:**
  - Add 10–15 multi-turn conversations ("and in 2020?").
  - Add an LLM judge for faithfulness, checked against the 39 hand-labelled answers.
  - Run the retrieval eval in CI on every PR; it needs no model.
  - Run the full eval on the hosted Qwen3 32B, which has only been spot-checked so far.
  - Turn thumbs-down answers into new test cases.
- **Done when:** a PR that hurts search fails CI, and one command prints a scorecard for the
  local and hosted models.
- **Write:** that scorecard, written as you'd present it to a customer.
- **Status:** built in PR #8 on 28 Dec 2026, with the scorecard in [scorecard.md](scorecard.md).
  - The retrieval eval gates CI (the plan was wrong that it needs no model: it needs the
    embedding model, which CI pulls). Two deliberate breaks were blocked, one of them a change
    that every unit test passed.
  - The hosted run: 41/42 answered, 3/3 refused, 34/36 with the expected passage shown, but only
    8 of 13 conversations right on every turn. Follow-ups search with only their own words, and
    one lost which operator it was about and stated a wrong count as fact. That is the first
    thing Week 4's agent has to fix.
  - The faithfulness judge is built and tested, but calibrating it and judging the hosted run
    need a model and the live traces, which only the laptop has. "Done when" is met apart from
    those two numbers.
  - No thumbs-down answers yet, so `python -m ingest.trace --cloud --gold` has nothing to turn
    into test cases.

### Week 4: agent loop with tools

- **Build:**
  - Let the model choose among today's tools: database query, regulation search, well lookup.
  - Use the provider's native tool calling. Check first that the hosted Qwen3 supports it on
    Bedrock; if it doesn't, the model choice goes into the memo.
  - Cap the number of steps.
  - Keep the guardrails inside the tools (read-only role, invented-filter check), and keep the
    fixed shortcuts in front of the agent.
- **Done when:** the agent and the current pipeline have both run the week-3 evals, with
  accuracy, latency and cost side by side.
- **Write:** a memo deciding whether to ship the agent or keep the pipeline. Either answer is fine
  if the numbers back it.
- **Status:** built in PR #9 on 28 Dec 2026. The decision is in [agent-memo.md](agent-memo.md):
  keep the pipeline for now.
  - Qwen3 32B takes native tool calls on Bedrock, so no model change was needed.
  - On the same 74 questions on the live site, the agent did better on single questions (42/42
    answered, 35/36 passages shown, no slow detours) at the same speed and about 10% more cost.
    It did worse in conversations: 7/13 right, against the pipeline's 9/13. It answered 6
    follow-ups from earlier turns without looking anything up, so they showed no sources, and
    once replied with the text of a tool call.
  - Next: show the agent earlier turns without the tool-call text, make it look something up
    before answering, and re-run against the bar in the memo.
  - The same PR fixed a follow-up bug in the pipeline: the SQL check now accepts names from
    earlier answers, which fixed Week 3's wrong operator count. The pipeline is up to 9/13
    conversations from 8/13.
  - 29 Dec, PR #11: the agent now sees earlier turns as questions and answers only, and an answer
    with no sources behind it is refused. In two runs it met the whole bar (9/13 conversations,
    no answer without sources, 42/42 answered, 3/3 refused). The decision is now to switch the
    web page to it. Its remaining gap is follow-ups whose answer is already in its previous reply,
    which it refuses.
  - 29 Dec: the web page switched to the agent. It asks for the agent when `/health` reports
    `"agent": true` (on Bedrock), and the deploy's smoke test now checks the agent as well as
    the pipeline.
  - 29 Dec, PR #14: each follow-up now comes with the sources the previous answer cites, and the
    agent may cite them without a lookup. In one live run every turn of all 13 conversations was
    right (from 9/13), single questions held, and cost was $0.60 per 1,000 answers. Week 4 is
    done; the judge's numbers are still to come.

### Week 5: integration and security

- **Build:**
  - An MCP server exposing the three tools, so Claude Desktop or a customer's agent can use Basin
    Radar.
  - API keys with per-key quotas, instead of one site-wide throttle.
  - Prompt-injection cases in the eval: a malicious regulation passage, and a malicious earlier
    chat turn. Chat history stores user text and sends it back to the model.
- **Done when:** an MCP client answers a question through your server, and the injection cases
  pass.
- **Write:** a one-page security and data-flow sheet: what data goes where, which models see it,
  how long it's kept, who can access it.
- **Status:** built:
  - `/mcp` (`api/mcp.py`): the official MCP client connects to it, lists the three tools and
    calls them.
  - API keys with daily quotas (`api/keys.py`).
  - Five injection cases (`eval/injection.jsonl`).
  - [docs/security.md](security.md).
  - On the live site before the fixes, the pipeline resisted 2 of 4 injection cases and the
    agent 1 of 4. The SQL model passed constants off as database results ("9999 wells"). Model-
    written SQL must now read a table and return no constants.
  - After the deploy (1 January): the official MCP client answered through the live `/mcp`. The
    pipeline resisted 2 of 4 injection cases and the agent 3 of 4, and the full eval scored as
    before. The phishing line still reached a pipeline answer, so an answer with a link or no
    source is now withheld.
  - Still to do: the planted-passage case on the laptop.

### Week 6: onboard a "second customer"

- **Build:** take data you haven't seen, either another state's wells and rules or a CSV export
  with different column names, from raw files to answered questions. Anything hard-coded for North
  Dakota (county codes, the schema text in the SQL prompt, the list of regulations) becomes
  configuration.
- **Done when:** following your runbook, a new dataset is answering questions in under a day.
- **Write:** the onboarding runbook and a 5-minute demo script.
- **Status:** built:
  - Everything about North Dakota that isn't code is in `datasets/north-dakota.toml`, and the
    radar serves the dataset `DATASET` names (`ingest/dataset.py`). With North Dakota, every
    prompt and the sample data's load are byte-for-byte what they were before.
  - The loader maps other exports' column names, county names without codes, 10-digit API
    numbers, other date formats and separate year and month columns.
  - A made-up second state in another export shape (`tests/fixtures/second-customer/`) loads.
    No North Dakota text is left in its prompts, and the official MCP client looked up one of
    its wells through `/mcp`.
  - [docs/onboarding.md](onboarding.md) and [docs/demo.md](demo.md).
  - Still to do: a real second state, by the runbook, timed (on the laptop, where the models
    run).

### Side quests

- The Phase 3 Colab run, plus its "fine-tune or keep prompting" memo.
- Databricks (Phase 5), only if it's relevant to the job.

## What you end up with

Six true stories for interviews and your first months: an incident you caught and fixed,
debugging with traces, an eval gate, an agent decision backed by numbers, a fine-tuning decision,
and a timed customer onboarding.
