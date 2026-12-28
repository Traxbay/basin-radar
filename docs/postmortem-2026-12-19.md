# Postmortem: web-page questions failed for 4 days 16 hours after the chat-history deploy

**Incident:** 19 Dec 2026 06:32 to 23 Dec 2026 22:27 UTC · **Status:** resolved; one follow-up
open (below) · **Format:** blameless. It covers what the process allowed, not who did what.

## Summary

On 19 Dec, CI deployed chat history (PR #1). The new code reads and writes a `chat_sessions`
table, and the live Neon database didn't have it yet. From then on, every question asked from the
web page failed with "Could not get an answer: HTTP 500", because the page sends a session id with
every question. Questions without a session id kept working, and so did the deploy's smoke test,
which sent none. A user reported the failure on 23 Dec. Creating the table in the Neon console
fixed it 22 minutes later, with no code change or redeploy.

## Impact

- Every question from the web page failed for 4 days 16 hours.
- API clients that sent no `session_id` were not affected.
- No data was lost. No conversation could be saved, and nothing else is written by `/ask`.
- The number of failed requests is unknown. Nobody counted them while the logs existed, and
  CloudWatch keeps logs for 7 days, so most of them are gone.
- The page's status chip read "Connected" throughout, so it told users nothing was wrong.

## Timeline (UTC)

| When | What happened |
|---|---|
| 13 Dec 10:53 | PR #1 (chat history) opened. Its description says the live database needs the new table before merging: re-run `python -m infra.seed_cloud_db`. |
| 17 Dec 21:48 | The cloud session that wrote the PR is asked to run the seed script. It doesn't: it has no Neon credentials or network route, and without the saved read-only password the script would reset `radar_ro`'s password and break the live API. It gives the one-line `psql` command to run instead. |
| 19 Dec 06:29 | "Merge all open PRs": PR #1 is merged. CI's tests pass and the deploy job ships it. |
| 19 Dec 06:30 | The session notes in chat that web-page questions will fail until the table exists, and that the smoke test won't catch it. |
| 19 Dec 06:32 | The deploy finishes green. **The outage starts.** |
| 19 Dec 06:36 | PR #2 (cleanup) deploys green. No change. |
| 23 Dec 22:05 | A user reports "Could not get an answer: HTTP 500". |
| 23 Dec 22:06 | Reproduced on the live API: the same question returns 200 without a session id and 500 with one. The cause, the missing table, is clear from the PR's warning. |
| 23 Dec 22:27 | The user creates the table in the Neon console's SQL Editor. A two-question conversation on the live site works. **Resolved.** |

The Lambda logs were never read, so the exact error wasn't seen. The fix confirms the cause:
creating the table, with nothing else changed, made the failing requests succeed.

## Why it happened

The code and the database change shipped by different routes, and only the code's route was
automatic.

- **Schema changes had no path to an existing database.** `infra/schema.sql` runs only when a
  database is created: by Docker Compose, by CI on its fresh database, and on the first
  `seed_cloud_db` run. For the live database the only path was a manual re-run of
  `seed_cloud_db`, which has to run from the owner's laptop because the Neon credentials are in
  the `.env` file there.
- **Merging deploys, and nothing checked the database first.** The prerequisite was in the PR
  description and repeated in chat, but nothing stopped the merge until it was done.
- **The checks after the deploy couldn't see it.** The smoke test asked one question without a
  session id, which never touches `chat_sessions`. `/health` and `/readyz` only ran `SELECT 1`.
- **No alerting.** Nothing watched for 500s, so the outage lasted until someone used the site and
  said so.

## What went well

- Once reported, it took under a minute to isolate, by sending the same question with and without
  a session id.
- The PR had predicted this failure, so the cause was known as soon as the symptom appeared.
- The fix was one SQL statement, with no redeploy.
- Not running the seed script blind avoided a second outage: it would have reset the read-only
  password that the live API uses.

## What changed

| Action | Status |
|---|---|
| Schema changes are migrations in `ingest/db.py`, recorded in a `schema_migrations` table. The API applies pending ones when it starts, before it serves a request: once per Lambda cold start, and at startup under uvicorn. The `chat_sessions` table is migration 001. | Done |
| `/readyz` and `/health` return 503 while a migration is pending, and name it. | Done |
| CI's test job applies migrations the way production does. The deploy's smoke test checks `/readyz`, then asks a two-question conversation with a session id. | Done |
| Test a new Lambda version before it takes traffic, or roll back automatically when the smoke test fails. Today CI deploys first and smoke-tests second, so a bad deploy is live for about 2 minutes before CI turns red, and it stays live until someone acts. | Open. Testing a version before it takes traffic needs a Terraform change applied from the laptop. An automatic rollback could use the CI key's existing `GetFunction` permission. |
| Alarm on 5xx responses from `/ask`. | Done in Week 2: CloudWatch alarm `basin-radar-api-5xx` emails `BUDGET_EMAIL` at the first 5xx in a 5-minute window, and again on recovery (`infra/terraform/main.tf`). Tested end to end on 28 Dec 2026: a forced alarm sent the ALARM email, and the OK email followed. |
| A manual step that a PR needs before it merges gets done first, or becomes a check that fails. A warning in a message is not enough. | Practice |

With these changes, 19 Dec would have gone differently. The first Lambda to start after the deploy
creates `chat_sessions` before it serves a request, so the web page never sees a 500. If the
migration had failed, for example on a permissions problem, `/readyz` would return 503, the smoke
test would fail, and CI would turn red about 2 minutes after the merge. The 4-day wait for a user
report would not happen.
