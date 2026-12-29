# Agent or pipeline? Week 4 decision

## 29 December 2026, third round: follow-ups answered from the previous answer's sources

**The follow-up gap is closed.** The agent now gets the sources its previous answer cites, in
full, with each follow-up question, and may cite them without looking anything up. In one run on
the live site it got every turn of all 13 conversations right, up from 9 of 13, and nothing else
got worse. The web page has used this version since PR #14.

### What changed

1. **Each answer saves the sources it cites** with it in the chat history, whole passages
   included. Only the newest answer keeps them, so the history stays small.
2. **The next question comes with them,** under the numbers that answer used. A first reply that
   cites them is accepted without a lookup. One that neither looks anything up nor cites them
   still gets the reminder.
3. **Carried sources the new answer doesn't cite are dropped,** so the list can't grow from turn
   to turn. The sources shown are numbered from 1 again.

### Results

| | Pipeline | Agent, second round (run 2) | Agent, third round |
|---|---|---|---|
| Answered, of 42 answerable single questions | 41 | 42 | 42 |
| Refused, of 3 unanswerable | 3 | 3 | 3 |
| Expected passage among those shown, of 36 | 34 | 35 | 35 |
| Conversations with every turn right, of 13 | 9 | 9 | 13 |
| Turns right, of 29 | 25 | 25 | 29 |
| Answers shown with no sources, of 74 | 0 | 0 | 0 |
| Seconds per answer, median / 95th percentile | 3.5 / 5.0 | 3.5 / 4.3 | 3.5 / 4.4 |
| Model cost per 1,000 answers | $0.53 | $0.61 | $0.60 |

The second round set this round's bar: answer those follow-ups with sources, and let nothing
else get worse. It is met. `eval/results/hosted-agent.json` holds this run.

### What it fixed

- **Every follow-up the second round refused is answered,** each citing the source its previous
  answer cited:
  - "When was it spudded?" and "What is its total depth?" cite the well's record.
  - "When does that period start?" cites the flaring law.
  - "Is there an exception for shallow wells?" cites the bond rule.
  - "Does it apply to recompleted wells too?" cites 43-02-03-40.
- **These follow-ups take one model call instead of two,** about 1.9 s each. That's why the cost
  per 1,000 answers fell slightly, to $0.60.

### What to watch

- **The risk:** an answer citing a carried source that doesn't support it. The case to watch,
  "What will its gas production be next year?" after a reply with 2024 production, was still
  refused. I checked each answer built on a carried source against that source. The bond
  exception lies past the part of the passage the results file keeps, so the judge has to
  confirm that one.
- **One run.** The second round's two runs differed by one turn, so another run could get 12 of
  13.

### Limits

- The faithfulness judge still hasn't run on the live answers.
- The 13 conversations are 2 or 3 turns long. The agent carries only the previous answer's
  sources, so a question about an answer further back has to be looked up again. None of the 13
  tests that.

## 29 December 2026, second round: switch to the agent

**Decision: switch the web page to the agent.** After the two changes set in the first round
(below), the agent met every part of the bar in two runs. When it can't back an answer with a
source, it now says the radar doesn't have the answer. On the same questions the pipeline makes
two false statements. The pipeline stays as the fallback, and for API calls that don't ask for
the agent.

The known gap: a follow-up whose answer is already in the agent's previous reply gets refused.
For example, "When was it spudded?" is refused right after a reply that showed the spud date.
That's the next fix. (Fixed in the third round, above.)

### What changed

1. **Earlier turns:** the agent now sees them as questions and answers only, not the earlier
   tool calls written out as text.
2. **Lookups:** if its first reply calls no tool, it's asked again with a reminder to look the
   answer up. An answer with nothing it found behind it is refused. Bedrock's setting that
   forces a tool call isn't documented for Qwen3, so this uses a reminder.

### Results

| | Pipeline | Agent, first round | Agent, second round (2 runs) |
|---|---|---|---|
| Answered, of 42 answerable single questions | 41 | 42 | 42, 42 |
| Refused, of 3 unanswerable | 3 | 2 | 3, 3 |
| Expected passage among those shown, of 36 | 34 | 35 | 35, 35 |
| Conversations with every turn right, of 13 | 9 | 7 | 9, 9 |
| Turns right, of 29 | 25 | 22 | 24, 25 |
| Answers shown with no sources, of 74 | 0 | 8 | 0, 0 |
| Seconds per answer, median / 95th percentile | 3.5 / 5.0 | 3.6 / 4.2 | 3.6 / 4.6, 3.5 / 4.3 |
| Model cost per 1,000 answers | $0.53 | $0.58 | $0.61, $0.61 |

The bar was:

- at least 9 of 13 conversations right, with no answer missing its sources;
- 42/42 answered, 3/3 refused and 35/36 passages shown on single questions;
- a 95th percentile under 6 s and a cost under $1 per 1,000 answers.

Both runs meet all of it. `eval/results/hosted-agent.json` holds the second run.

### What the changes fixed

- **Answers with no sources went from 8 to 0.** In two conversations the agent now looks the
  answer up and cites it: "Who operates it?" and "How many of those are active?". In the first
  round, the second of those came back as the text of a tool call.
- **The Texas question is now refused properly,** so the page shows it as "not found".

### What they cost

- **Follow-ups whose answer is already on screen get refused.** In 4 conversations (5 turns in
  the first run, 4 in the second), the agent didn't look anything up even after the reminder,
  and the new rule refused its answer. In each one, its previous reply already held the answer:
  - "When was it spudded?" and "What is its total depth?" came after a reply showing the well's
    record.
  - "When does that period start?" came after "the clock starts at first production".
  - "Is there an exception for shallow wells?" came after a reply that named the exception for
    wells under 2,000 feet.
  - "Does it apply to recompleted wells too?" came after "completion or recompletion".
- **The pipeline answered all five,** but two of those answers cited a passage that doesn't
  support them, and one quoted the wrong rule.
- **Cost:** $0.61 per 1,000 answers, 17% more than the pipeline. Each refused follow-up adds a
  second model call.

### Why switch anyway

Both versions now get 4 of 13 conversations wrong. The agent's wrong turns are all refusals. The
pipeline's include two false statements presented as fact: a forecast made from last year's
production, and the wrong rule for shallow-well bonds. People use the radar for rules and
numbers, so "the radar doesn't have this" is the safer way to fail. The agent also does better
on single questions and avoids the pipeline's slow detours.

### Switching, and next

- **Switch:** the web page sends the agent flag. API calls without it keep the pipeline, and the
  eval keeps running both. Done on 29 December: the page asks for the agent when `/health`
  reports it available.
- **Next fix:** give the agent the sources behind its previous reply. Then it can cite them when
  a follow-up's answer is already there, instead of refusing or looking it up again. It's done
  when those 5 follow-ups are answered with sources and nothing else gets worse. Done in the
  third round, above.

### Limits

The first round's limits still apply. The checks don't read the answers that pass, the
faithfulness judge hasn't been run yet, and one person wrote the questions. The agent now has two
runs; the pipeline still has one.

## 28 December 2026: first round

### Decision

Keep the pipeline for visitors. The agent stays behind its request flag until it passes the bar
at the end of this section.

The agent did better on single questions, at the same speed and about the same cost. In
conversations it often answered without looking anything up: 8 of its 74 answers came with no
sources, against none for the pipeline. Every fact the radar states is meant to link to its
source, so those answers can't ship. The cause is specific and looks fixable, so the agent gets
another round.

### What was compared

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

### Results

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

### Why the agent can't ship yet

- **It answers follow-ups from memory.** In 6 follow-up turns the agent looked nothing up and
  answered from what earlier turns had found. The facts were right, but each answer cites a
  source, "[1]", that isn't there. Its instructions say to look every fact up again; it didn't.
- **One answer was the text of a tool call.** Asked "How many of those are active?", it replied
  `Called query_database: {"sql": "SELECT COUNT(*) ..."}` instead of making the call.
- **Both come from one cause.** The agent sees earlier turns' tool calls written out as text,
  "Called query_database: ..." followed by the result. It finds the facts there instead of
  looking them up, and once copied the text instead of calling the tool. The pipeline stores
  history this way, which is fine while the pipeline chooses the tools itself.

### Where the agent did better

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

### Speed and cost

- **Speed:** the medians are the same. The 63 answers where the agent used tools have the same
  3.6 s median and 4.2 s 95th percentile as all of its answers.
- **Cost:** counting only answers where it used tools, the agent costs $0.65 per 1,000, about a
  quarter more than the pipeline, because each of its model calls resends its instructions and
  the tool descriptions. At 10,000 answers a month that comes to about $1.20 more, so cost
  doesn't decide this.
- **Call limit:** the agent never reached its 4-call limit. Its slowest answer took 5.2 s, well
  inside the site's 29 s limit.

### Tool use on Bedrock

This settles the plan's open question: Qwen3 32B takes native tool calls through Bedrock's
Converse API, the API the site already uses. No model change is needed.

### Next, and the bar for shipping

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

### Limits

- **One run of each.** A difference of one or two questions could flip on a re-run. Six
  follow-ups failing the same way is a pattern, not noise.
- **What was read:** the checks look for expected routes, values and passages. Every answer that
  failed a check was read, but not the ones that passed. The faithfulness judge hasn't been run
  on either version yet, and it can't judge an answer that shows no sources.
- **Test data:** one person wrote the questions and expected answers, and the well data is a
  generated sample.
