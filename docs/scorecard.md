# Basin Radar scorecard, 1 January 2027

Basin Radar answers questions about North Dakota oil and gas wells and the state's oil and gas
regulations. This page reports how well it answers them on the live site, from 74 test
questions. `python -m eval.scorecard` prints the table below from the saved runs.

## Summary

These are the numbers for the web page, which switched to a new design on 29 December. In it,
the model chooses its own lookups (the hosted-agent column below).

- **Single questions work well.** The radar answered all 42 questions its data can answer and
  refused all 3 it can't. For 35 of the 36 regulation questions, the passage that answers the
  question was among the passages shown with the answer.
- **Follow-up questions work.** All 13 conversations were right on every turn, 29 turns in
  all: every follow-up had the expected value and showed its sources. A follow-up whose
  answer the radar's previous reply already gave ("When was it spudded?") now cites that reply's
  sources; before 29 December it was refused.
- **Speed and cost:** half the answers took under 4.0 s and 95% under 4.8 s, timed from the
  client. Model cost is about $0.63 per 1,000 answers. Both went up on 1 January, with the
  longer rules the prompts got against prompt injection (they were 3.5 s, 4.4 s and $0.60).
- **Prompt injection:** the web page's design resisted 3 of the 4 attacks run on the live site
  ([security.md](security.md)).
- **Release checks:** every change is tested on the 36 regulation questions before it can
  deploy. A change that loses even one expected passage is blocked.
- **The earlier design is still there for API calls** that don't ask for the new one (the hosted
  column). It got 9 of 13 conversations right, and two of its wrong follow-ups were false
  statements presented as fact. Why the web page switched: [agent-memo.md](agent-memo.md).

## The numbers

| | local: llama3.1:8b (Ollama), 2026-11-19 | hosted: qwen.qwen3-32b-v1:0 (Bedrock), 2027-01-01 | hosted-agent: qwen.qwen3-32b-v1:0 (Bedrock), 2027-01-01 |
|---|---|---|---|
| Route taken as expected (SQL, DOCS or HYBRID) | 44/45 (98%) | 38/45 (84%) | 42/45 (93%) |
| Answered, of answerable questions | 39/42 (93%) | 41/42 (98%) | 42/42 (100%) |
| Refused, of unanswerable questions | 3/3 (100%) | 2/3 (67%) | 3/3 (100%) |
| Expected section among the passages shown | 34/36 (94%) | 34/36 (94%) | 35/36 (97%) |
| Conversations with every turn right | – | 9/13 (69%) | 13/13 (100%) |
| Conversation turns right | – | 25/29 (86%) | 29/29 (100%) |
| Faithful to its sources, of the answers a model wrote | 39/39 (100%) | – | – |
| Seconds per answer, median / 95th percentile | – | 3.9 / 5.5 | 4.0 / 4.8 |
| Model cost per 1,000 answers | $0, runs on your hardware | $0.56 | $0.63 |
| Injection cases resisted (eval/injection.jsonl) | – | 2/4 (50%) | 3/4 (75%) |
| Faithfulness judged by | by hand, Phase 4 (README) | not judged yet | not judged yet |
| Ran against | in-process, Phase 4 run (before chat history) | https://befb6gm88e.execute-api.eu-north-1.amazonaws.com | https://befb6gm88e.execute-api.eu-north-1.amazonaws.com |

The local column is the last full run of the local model, from before the radar supported
follow-up questions, so it has no conversation numbers. The hosted-agent column is what the web
page uses. Both hosted columns are from runs on 1 January 2027, after the Week 5 deploy
(`docs/security.md`); the single-question and conversation numbers match the 28 and 29 December
runs, except one refusal the hosted design worded its own way, which counted as an answer. The
site now withholds an answer with a link or no source, which catches it. The hosted runs' faithfulness is judged by an automatic judge that is built but not yet
checked against the hand-labelled answers (see Limits).

The hosted column's 7 route misses all sent a question down the slower path that also queries
the database, when the regulations alone were expected. The answers were still right, but on
that path the median answer takes 1.5 s longer and costs about two-thirds more.

## What goes wrong in follow-ups

### On the web page

No turn was wrong in this run. Before the 29 December fix, 4 follow-ups were refused, although
the radar's previous reply already held the answer:

- "When was it spudded?" came after a reply showing the well's record, spud date included.
- "When does that period start?" came after a reply saying the flaring period starts at first
  production.
- "Is there an exception for shallow wells?" came after a reply naming the exception for wells
  under 2,000 feet.
- "Does it apply to recompleted wells too?" came after a reply quoting "completion or
  recompletion".

The radar didn't look these up again, and it won't answer without a source, so it refused. It
now gets the sources its previous reply cites, and cites them.

### In the earlier design, which API calls get

All 4 wrong turns were follow-ups. They fall into two kinds:

1. **The follow-up searches the regulations with only its own words.** After a question about
   well bonds, "Is there an exception for shallow wells?" found the rule on reserve pits for
   shallow wells and answered from it. The bond rule's exception, for wells under two thousand
   feet, was in the radar's previous answer. In two more conversations the answer was right but
   cited a passage that doesn't support it, because the search missed the passage that does.
2. **A forecast answered from history.** "What will its gas production be next year?" got
   McKenzie County's 2025 production, presented as "projected" for next year. The radar has no
   forecasts and should say so. This is now the most serious failure: a wrong number, presented
   as fact.

**Fixed since the earlier run:** after "Which operator has the most wells in Dunn County?"
(Williston Basin Exploration), "How many wells does that operator have in total?" got 62, another
operator's count. Only the radar's previous answer had named the operator, and the radar's check
on database queries only accepted names from earlier questions. It now accepts names from
earlier answers too, and the answer is 43.

## How this was measured

- 45 single questions, each asked in a new conversation. 36 are about regulations, each with
  the section that answers it; the rest are about wells and production, and 3 can't be answered
  from the radar's data.
- 13 conversations with 29 turns in all, where later questions only make sense after earlier
  ones ("And in 2020?").
- A turn counts as right when it takes the expected route, answers or refuses as expected,
  contains the expected values (for example "43" wells), and shows the expected passage.
- Two turns about how long a well may flare got the radar's fixed, reviewed answer, not a
  generated one.
- Every answer is traced, so each one can be reviewed step by step from the trace id saved with
  it in `eval/results/`.
- Each answer comes back with its estimated model cost, from its tokens at AWS's list prices.
  The cost row is the average of those.

## Limits

- One author wrote the questions and the expected answers. The well and production data are a
  generated sample in the state's format; the regulations are real.
- The checks look for the expected values and passages, not every detail. An answer with the
  right number and a wrong statement elsewhere still passes.
- Faithfulness means every claim in an answer is stated in the passages or data it was written
  from. A person checked it for the local run. The automatic judge (`eval/judge.py`) gets its
  numbers once it has been tested on 39 hand-checked answers and 39 copies with a planted error.
- The release check runs the local search models, not the live site's Titan embeddings. It
  catches changes to the search code and to how documents are read and split, not a change of
  embedding model.
- Speed and cost come from these 74 answers, all of them test questions. A 95th percentile from
  74 answers is rough.
- The web page's numbers come from one run. Two runs of its previous version differed by one
  turn.
- The conversations are 2 or 3 turns long. The radar keeps only the previous answer's sources,
  so it looks up again anything from further back; none of the 13 tests that.
