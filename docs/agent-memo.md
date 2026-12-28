# Agent or pipeline? Week 4 decision

28 December 2026

## Decision

Keep the pipeline for visitors. The agent stays behind its request flag until it passes the bar
at the end of this memo.

The agent did better on single questions, at the same speed and about the same cost. In
conversations it often answered without looking anything up: 8 of its 74 answers came with no
sources, against none for the pipeline. Every fact the radar states is meant to link to its
source, so those answers can't ship. The cause is specific and looks fixable, so the agent gets
another round.

## What was compared

Both ran on the live site on 28 December, back to back, with the same model (Qwen3 32B on
Bedrock) and the same 74 test questions: 45 single questions and 13 conversations with 29 turns.

- **Pipeline**, what visitors get: the model picks a route (database, regulations or both), the
  radar runs those steps, then the model writes the answer from what they returned.
- **Agent** (`api/agent.py`): the model chooses among three tools (database query, regulation
  search, well lookup), writes each tool's input itself and decides when it has enough, within 4
  model calls.

Both give the same fixed answers for the flaring time limit and named wells, and both run the
same checks on the SQL the model writes. Both also include this week's fix for follow-ups that
refer to a name from an earlier answer, which took the pipeline from 8 to 9 conversations right.

## Results

| | Pipeline | Agent |
|---|---|---|
| **Single questions** | | |
| Answered, of 42 answerable | 41 | 42 |
| Refused, of 3 unanswerable | 3 | 2 |
| Expected regulation passage among those shown, of 36 | 34 | 35 |
| Took the expected route, of 45 | 38 | 42 |
| **Conversations** | | |
| Conversations with every turn right, of 13 | 9 | 7 |
| Turns right, of 29 | 25 | 22 |
| **All 74 answers** | | |
| Answers shown with no sources | 0 | 8 |
| Seconds per answer, median / 95th percentile | 3.5 / 5.0 | 3.6 / 4.2 |
| Model cost per 1,000 answers | $0.53 | $0.58 |

The runs are saved in `eval/results/hosted.json` and `eval/results/hosted-agent.json`, and
`python -m eval.scorecard` prints them side by side.

## Why the agent can't ship yet

- **It answers follow-ups from memory.** In 6 follow-up turns the agent looked nothing up and
  answered from what earlier turns had found. The facts were right, but each answer cites a
  source, "[1]", that isn't there. Its instructions say to look every fact up again; it didn't.
- **One answer was the text of a tool call.** Asked "How many of those are active?", it replied
  `Called query_database: {"sql": "SELECT COUNT(*) ..."}` instead of making the call.
- **Both come from one cause.** The agent sees earlier turns' tool calls written out as text,
  "Called query_database: ..." followed by the result. It finds the facts there instead of
  looking them up, and once copied the text instead of calling the tool. The pipeline stores
  history this way, which is fine while the pipeline chooses the tools itself.

## Where the agent did better

- **Single questions.** It answered "Tell me about Order 24665", which the pipeline refuses. For
  "What is form 4 used for?" it showed the expected passage, which the pipeline missed.
- **No slow detours.** The pipeline sent 7 single questions down the slower path that also
  queries the database, when the regulations alone were expected. That path's median answer
  takes 5.0 s instead of 3.5 s. The agent never took that path when it wasn't needed, which is
  why its 95th percentile is lower.
- **No false statements in conversations.** The two pipeline turns that failed by stating
  something false were right with the agent:
  - Asked for McKenzie County's gas production "next year", the pipeline summed 2025's
    production and called it "projected". The agent said the radar can't answer that.
  - Asked about a bond exception for shallow wells, the pipeline quoted a rule about reserve pits
    ("five thousand feet"). The agent gave the bond rule's exception for wells under two
    thousand feet, though without a source.

It also lost ground in two places:

- For "How soon after a well is plugged does the land have to be restored?", its own search
  missed the reclamation rule, and it said the time limit wasn't in what it found. The pipeline
  answered correctly: within a reasonable time, at most one year.
- It declined a question about Texas's flaring rules in its own words, so the page shows that
  reply as an answer, not as "not found".

## Speed and cost

- **Speed:** the medians are the same. The 63 answers where the agent used tools have the same
  3.6 s median and 4.2 s 95th percentile as all of its answers.
- **Cost:** counting only answers where it used tools, the agent costs $0.65 per 1,000, about a
  quarter more than the pipeline, because each of its model calls resends its instructions and
  the tool descriptions. At 10,000 answers a month that comes to about $1.20 more, so cost
  doesn't decide this.
- **Call limit:** the agent never reached its 4-call limit. Its slowest answer took 5.2 s, well
  inside the site's 29 s limit.

## Tool use on Bedrock

This settles the plan's open question: Qwen3 32B takes native tool calls through Bedrock's
Converse API, the API the site already uses. No model change is needed.

## Next, and the bar for shipping

Two changes to the agent, then both evals again:

1. Show it earlier turns as questions and answers only, without the text of earlier tool calls.
2. Make it look something up before it answers. Use Bedrock's setting that requires a tool call
   if Qwen3 supports it; otherwise, send one reminder when its first reply calls no tool.

Ship the agent to visitors when, on the same 74 questions, it meets all three of these:

- At least the pipeline's 9 of 13 conversations right on every turn, with no answer missing its
  sources.
- Single questions no worse than this run: 42/42 answered, 3/3 refused, 35/36 passages shown.
- A 95th percentile under 6 s and a cost under $1 per 1,000 answers.

If it can't meet them, keep the pipeline and fix its two false statements directly: fill in
follow-up searches from the conversation, and refuse forecasts.

## Limits

- **One run of each.** A difference of one or two questions could flip on a re-run. Six
  follow-ups failing the same way is a pattern, not noise.
- **What was read:** the checks look for expected routes, values and passages. Every answer that
  failed a check was read, but not the ones that passed. The faithfulness judge hasn't been run
  on either version yet, and it can't judge an answer that shows no sources.
- **Test data:** one person wrote the questions and expected answers, and the well data is a
  generated sample.
