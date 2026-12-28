# Basin Radar scorecard, 28 December 2026

Basin Radar answers questions about North Dakota oil and gas wells and the state's oil and gas
regulations. This page reports how well it answers them on the live site, from 74 test
questions. `python -m eval.scorecard` prints the table below from the saved runs.

## Summary

- **Single questions work well.** The radar answered 41 of the 42 questions its data can answer
  and refused all 3 it can't. For 34 of the 36 regulation questions, the passage that answers
  the question was among the passages shown with the answer.
- **Follow-up questions don't work reliably yet.** 8 of 13 conversations were right on every
  turn. One follow-up got a wrong number, stated as fact. Until this is fixed, ask each question
  in full ("How many wells does Williston Basin Exploration have?", not "How many does it
  have?").
- **Speed and cost:** half the answers took under 3.6 s and 95% under 5.5 s, timed from the
  client. Model cost is about $0.54 per 1,000 answers.
- **Release checks:** every change is tested on the 36 regulation questions before it can
  deploy. A change that loses even one expected passage is blocked.

## The numbers

| | local: llama3.1:8b (Ollama), 2026-11-19 | hosted: qwen.qwen3-32b-v1:0 (Bedrock), 2026-12-28 |
|---|---|---|
| Route taken as expected (SQL, DOCS or HYBRID) | 44/45 (98%) | 39/45 (87%) |
| Answered, of answerable questions | 39/42 (93%) | 41/42 (98%) |
| Refused, of unanswerable questions | 3/3 (100%) | 3/3 (100%) |
| Expected section among the passages shown | 34/36 (94%) | 34/36 (94%) |
| Conversations with every turn right | – | 8/13 (62%) |
| Conversation turns right | – | 24/29 (83%) |
| Faithful to its sources, of the answers a model wrote | 39/39 (100%) | – |
| Seconds per answer, median / 95th percentile | – | 3.6 / 5.5 |
| Model cost per 1,000 answers | $0, runs on your hardware | $0.54, from /stats (last 30 days of traffic) |
| Faithfulness judged by | by hand, Phase 4 (README) | not judged yet |
| Ran against | in-process, Phase 4 run (before chat history) | https://befb6gm88e.execute-api.eu-north-1.amazonaws.com |

The local column is the last full run of the local model, from before the radar supported
follow-up questions, so it has no conversation numbers. The hosted model's faithfulness is
judged by an automatic judge that is built but not yet checked against the hand-labelled answers
(see Limits).

The 6 route misses all sent a regulation question down the slower path that also queries the
database. The answers were still right, but on that path the median answer takes 1.5 s longer
and costs about two-thirds more.

## What goes wrong in follow-ups

All 5 wrong turns were follow-ups. They fall into three kinds:

1. **The follow-up searches the regulations with only its own words.** After a question about
   well bonds, "Is there an exception for shallow wells?" found the rule on reserve pits for
   shallow wells and answered from it. The bond rule's exception, for wells under two thousand
   feet, was in the radar's previous answer. In two more conversations the answer was right but
   cited a passage that doesn't support it, because the search missed the passage that does.
2. **The follow-up loses who "that operator" is.** After "Which operator has the most wells in
   Dunn County?" (Williston Basin Exploration), "How many wells does that operator have in
   total?" got 62. The database query counted a different operator's wells, and the answer
   attributed them to Williston Basin, which has 43. This is the most serious failure: a wrong
   number, presented as fact.
3. **A forecast answered from history.** "What will its gas production be next year?" got
   McKenzie County's 2025 production, worded as next year's. The radar has no forecasts and
   should say so.

**Next:** the next release lets the model write its own search and database queries with the
whole conversation in view. These 13 conversations are the test it has to pass.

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
  it in `eval/results/hosted.json`.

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
- Cost and latency come from 128 answers over 30 days, almost all of them test traffic. A 95th
  percentile from that few answers is rough.
