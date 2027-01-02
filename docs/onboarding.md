# Onboarding a new dataset

This runbook takes a customer's well data and rules from raw files to answered questions in a
day. Everything the radar knows about one state that isn't code lives in one file,
`datasets/<name>.toml`, and the radar serves the dataset that `DATASET` names. North Dakota's
file, [datasets/north-dakota.toml](../datasets/north-dakota.toml), is the worked example: copy
it and change every value. `tests/fixtures/second-customer/` is a made-up second state whose
exports look nothing like North Dakota's; `tests/test_dataset.py` loads it.

Write down the time each step takes. The goal is under a day, start to first answered questions.

## 0. What to get from the customer (before the day)

| What | Format | Needed |
|---|---|---|
| Well list: API number, name, operator, county, spud date, status; field, formation, depths and location if they have them | CSV | Yes |
| Monthly production per well: API number, month, oil, gas, water, days on | CSV | For production questions |
| Drilling permits: permit number, API number, operator, filed and approved dates, county | CSV | For permit questions |
| The regulations people ask about | PDFs with text (not scans) | For rule questions |
| 20 to 30 questions people really ask, with the answers they know | A list | Yes: it's the eval |
| Whether any of the data is private, and who may see it | A sentence | Yes: [security.md](security.md) |

The radar's tables are fixed: wells, operators, permits, monthly production, and EIA's statewide
total. Data of another kind (injection volumes, inspections, leases) needs a schema change,
which is a project, not an onboarding. Say so up front.

## 1. A database of its own (15 minutes)

One database per dataset: their wells never mix with another customer's. Start on your own
machine. Don't create it in the live site's Neon project: setting one up there
(`infra/seed_cloud_db.py`) gives `radar_ro` a new password, which breaks the live site.

Pick the models first. The embedding size is fixed when the schema is created: 768 for Ollama's
nomic-embed-text, 1024 for Bedrock's Titan.

```bash
export AI_PROVIDER=bedrock AWS_PROFILE=basin-radar  # or leave AI_PROVIDER unset for Ollama
createdb -h localhost -U radar basin_<name>
export DATABASE_URL=postgresql://radar:radar@localhost:5432/basin_<name>
sed 's/vector(768)/vector(1024)/' infra/schema.sql | psql "$DATABASE_URL" -v ON_ERROR_STOP=1
python -m ingest.db                                 # pending migrations
export DATASET=<name>                               # every command below reads it
```

With Ollama, run `psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f infra/schema.sql` instead of the
`sed` line. In PowerShell:

```powershell
$env:AI_PROVIDER = "bedrock"; $env:AWS_PROFILE = "basin-radar"
$env:DATABASE_URL = "postgresql://radar:radar@localhost:5433/basin_<name>"   # docker compose's port
(Get-Content infra/schema.sql) -replace 'vector\(768\)', 'vector(1024)' | psql $env:DATABASE_URL -v ON_ERROR_STOP=1
.\.venv\Scripts\python.exe -m ingest.db
$env:DATASET = "<name>"
```

With docker compose, create the database with
`docker exec radar-db createdb -U radar basin_<name>`.

## 2. The dataset file, first pass (1 hour)

`cp datasets/north-dakota.toml datasets/<name>.toml`, then:

- **`region`, `regulations`:** the state's name, and the regulations' names as a user would
  recognize them. Both go into prompts and tool descriptions.
- **`[counties]`:** the county part of the API number (3 digits) and the county's name, for
  every county in the data. The state's oil and gas agency publishes the list. An export with
  county names only gets its codes from here, and a county missing from the list stops the
  load with its name.
- **`[data]`:** the paths of the three CSVs. Leave out the ones you don't have.
- **`[columns]`:** open each CSV's header row. Each column name is lowercased and its spaces
  become `_`, so `API Well Number` is `api_well_number`. Map it to the radar's name:
  `api_number`, `well_name`, `operator_raw`, `county` or `county_code`, `spud_date`, `status`,
  `field_name`, `formation`, `total_depth_ft`, `tvd_ft`, `latitude`, `longitude`;
  `production_month` (or `year` and `month`), `oil_bbl`, `gas_mcf`, `water_bbl`, `days_on`;
  `permit_number`, `filed_date`, `approved_date`, `source_url`. Many usual spellings are
  already known (`ingest/ndic.py`): only add what the load says is missing.
- **`[eia]`:** EIA's series for the state's monthly crude production, and its area code
  (North Dakota: `MCRFPND1`, `SND`). Search EIA's "Crude Oil Production" table for the state.
- **`[[regulation]]`:** one entry per PDF, with its title and official URL. Put the files in
  `regs_dir` (default `data/raw/regs`, so give another dataset its own, such as
  `data/raw/<name>/regs`). Leave out `snapshot` unless the file is on the Internet Archive.
- **`[eval]`:** remove all three lines for now. You write the questions in step 5.
- Leave `wells_notes`, `county_example`, `section_number`, `well_name`, `[[sql_example]]` and
  `[[reviewed]]` for step 4, when the data is loaded and you can see what it holds. Delete
  North Dakota's `[[reviewed]]` entries: a reviewed answer must be reviewed for this state.

## 3. Load (30 minutes, plus fixes)

```bash
python -m ingest.load --store       # wells, production, permits; then the PDFs, embedded here
```

It stops at the first thing it won't guess. What to do about each error:

| The load says | Cause | Fix |
|---|---|---|
| `KeyError: 'api_number'` (or another column) | A column isn't mapped | Add it to `[columns]` |
| `unexpected API length` | API numbers that aren't 10 or 14 digits (some exports drop the state or pad with spaces) | Fix the column in a copy of the CSV (pandas, a few lines), or ask for the full number |
| `counties not in the dataset's [counties]` | A county missing from the list, or spelled differently | Add it, as the export spells it |
| A date error | A format pandas can't read | Convert that column in a copy of the CSV |
| `likely scanned — needs OCR fallback` | A PDF that is images of pages | Ask for the text version, or OCR it first |

Units must be barrels, thousand cubic feet and feet. Convert them in a copy if the export uses
others (cubic metres, m³ of gas, metres).

Then check what loaded:

```sql
SELECT count(*), min(spud_date), max(spud_date) FROM wells;
SELECT status, count(*) FROM wells GROUP BY 1 ORDER BY 2 DESC;
SELECT formation, count(*) FROM wells GROUP BY 1 ORDER BY 2 DESC;
SELECT min(production_month), max(production_month), count(DISTINCT api_number) FROM production_monthly;
SELECT canonical_name, aliases FROM operators ORDER BY cardinality(aliases) DESC LIMIT 20;
```

The last query shows which spellings were merged into one operator. Check the merges: two
companies with similar names must stay two.

## 4. The dataset file, second pass (1 to 2 hours)

- **`wells_notes`:** the values the SQL model may filter on, from the queries above: each
  status, each formation, and what's NULL and why. Keep `{counties}` on the county line.
- **`county_example`:** one county as `permits.county` spells it.
- **`section_number`:** a regular expression for the regulations' section numbers. Open a PDF
  and see how sections start: North Dakota's are `43-02-03-60.2. Title`. Each place a line
  starts with one, followed by `. `, starts a passage, and a question that names one gets that
  section first. Check it:

  ```bash
  python -c "from ingest.regs import *; import re; t = extract_text(REGS_DIR / 'rules.pdf'); print(len(SECTION_HEADING.findall(t)), SECTION_HEADING.findall(t)[:10])"
  ```

  Dozens or hundreds of headings is right. Zero means every passage is a plain 500-word window.
  That works, but questions that name a section then find it less often.
- **`well_name`, `well_name_example`:** how well names look in questions, so "well Alder Unit 1"
  is looked up directly. Look at `SELECT well_name FROM wells LIMIT 50`.
- **`[[sql_example]]`:** four to six questions of the kinds customers ask, with SQL you have run
  and checked against their data, using their operators, counties and years. The model copies
  these more than it follows the rules, so they matter most.
- **`[[reviewed]]`:** optional. A rule the customer wants answered word for word, reviewed by
  someone who knows it.

Then read every prompt the models will get. None should mention North Dakota:

```bash
python -m ingest.dataset | grep -i -E "north dakota|mckenzie|bakken|ndac|ndic" || echo clean
python -m ingest.dataset | less
```

## 5. Questions and the eval (1 to 2 hours)

Write the customer's questions to `eval/<name>-gold.jsonl`, one per line, in
[eval/gold.jsonl](../eval/gold.jsonl)'s format, and name it in `[eval] gold`:

```json
{"style": "plain", "q": "How many wells are producing in Birch County?", "route": "SQL", "sources": [], "answerable": true, "expect": ["12"]}
{"style": "plain", "q": "What bond does an operator need before drilling?", "route": "DOCS", "sources": ["99.12"], "answerable": true}
{"style": "plain", "q": "What will the price of oil be next year?", "route": "DOCS", "sources": [], "answerable": false}
```

`expect` holds values the answer must contain, and `sources` holds the sections its passages
must include. Include 3 questions the data can't answer. Then:

```bash
python -m eval.run_eval             # in-process; writes eval/results/<name>-local.json
```

For each miss, read its trace (`python -m ingest.trace <id>`):

- Wrong SQL: fix `wells_notes`, or add an example like it.
- Right SQL, wrong answer: check the rows.
- Right passage not found: check the section headings, then the question's words.

Rerun until the misses are ones you can explain. Two rounds is typical.

## 6. Serve it (15 minutes)

```bash
uvicorn api.main:app --port 8000    # with DATASET and DATABASE_URL set as above
```

- `POST /ask` answers, and `/mcp` is the same three tools for Claude or the customer's own
  agent (README, "From an AI app").
- Give the customer a key with its own daily quota: `python -m api.keys create <customer>`.
- The web page is still North Dakota's: its title, example questions and 3D rig are in
  `api/static/index.html`. Use the API, the MCP tools or a page of the customer's own.

## 7. Host it (optional, half a day)

A hosted dataset is a deployment of its own: its own Lambda and API, with `DATASET` set, and a
`DATABASE_URL` to its own database. `infra/terraform` creates one deployment. Run it again for
the customer in a separate Terraform workspace, with its own names, then deploy as in the
README. This step hasn't been run yet for a second dataset. Budget for surprises the first
time.

## Done

- Questions answered, with the eval's numbers, and the time each step took.
- The customer knows what was left out (data kinds, units converted, scanned PDFs).
- `datasets/<name>.toml` and the eval file committed. Commit the exports too if they're public
  and small; otherwise, record where they came from.
