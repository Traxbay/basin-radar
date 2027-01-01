# Five-minute demo

For a customer or an interviewer who works with well data. On the live site,
https://befb6gm88e.execute-api.eu-north-1.amazonaws.com, with Claude open in another tab
(Basin Radar added as a connector: README, "From an AI app"). Check beforehand that the page's
status dot is green, and ask one question so the first answer isn't a cold start.

## 0:00 The problem (30 s)

"Questions about wells take two systems: the state's production database, which needs SQL,
and its rules, which are hundreds of PDF pages. Basin Radar answers both in plain English, and
every answer shows where it came from."

## 0:30 A data question (60 s)

Ask **How many wells did Coteau Hydrocarbons spud in 2018?** The answer is 4 wells.

- Open source [1]: the SQL the model wrote, and the rows it got back. "Nothing is a number the
  model remembered. If the query is wrong, you can see that it's wrong."
- Then ask **And in 2020?** (5 wells). "It keeps the conversation: only the year changed."

## 1:30 A rules question (60 s)

Ask **What financial guarantee must a company provide before it starts building a well site?**

- The answer cites NDAC 43-02-03-15, a surety or cash bond. Open the source: the passage, with
  a link to the official PDF.
- "The search is hybrid: meaning and exact words. A question that names a section, such as
  43-02-03-60.2, gets that section first."

## 2:30 When it doesn't know (30 s)

Ask **What will the price of oil be next year?**

- It says the data and documents don't contain the answer. "It refuses rather than guesses.
  The eval counts refusals: all 3 of the test questions it can't answer were refused."

## 3:00 From your own AI (45 s)

In Claude, ask **Using Basin Radar, how many wells did Coteau Hydrocarbons spud in each year?**

- Claude calls `query_database` on the radar's MCP server and cites its result. "Your agent
  can use the same three tools. API keys give each customer its own daily quota."

## 3:45 Your data next (45 s)

Show [datasets/north-dakota.toml](../datasets/north-dakota.toml).

- "Everything about North Dakota is in this one file: counties, the export's column names, the
  regulations, and the example queries. A second state is a second file."
- `tests/test_dataset.py` loads a made-up state with other column names and no North Dakota
  left in any prompt. The steps and timings are in [onboarding.md](onboarding.md).

## 4:30 How we know it works (30 s)

Show [scorecard.md](scorecard.md).

- 74 test questions on the live site, all 13 multi-turn conversations right, and about $0.63 per
  1,000 answers.
- Prompt-injection attacks: 3 of 4 resisted, and the one failure is a refusal, not a leak.
- Every answer is traced, and a thumbs-down becomes a test case.
- "What happens to what you send it": [security.md](security.md).

## If asked

- **Is the data real?** The regulations are. The wells and production are a generated sample
  in the state's export format, so the numbers above come from that sample.
- **Which model?** An open-weights model on AWS Bedrock, in-Region. The eval compares it with a
  local model ([scorecard.md](scorecard.md)).
- **What breaks it?** Questions about data it doesn't hold (costs, royalties). It says so.
  Follow-ups that depend on more than the previous answer search again.
