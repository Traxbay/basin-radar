# Text-to-SQL LoRA (Phase 3)

Fine-tune a small model to write this database's SQL, so it can stand in for the larger
model that writes SQL today. Training runs on a free Colab/Kaggle T4; everything else
runs locally against the docker `db` service.

| File | What it is |
|---|---|
| `make_sql_dataset.py` | Generates question → SQL pairs and writes the three splits |
| `train.jsonl`, `valid.jsonl`, `test.jsonl` | The splits (generated; commit them after regenerating) |
| `validate_dataset.py` | Checks structure, the production SQL guards and split hygiene |
| `train_sql_lora.ipynb` | Colab/Kaggle notebook: LoRA SFT of `Qwen/Qwen2.5-1.5B-Instruct` |
| `eval_sql.py` | Execution-accuracy scoring of a model on `test.jsonl` |
| `drafts.jsonl` | Unrelated: review queue for a possible later *grounded-answer* dataset |

## Dataset

Each line is one chat example for TRL's SFT trainer, plus two bookkeeping fields:

```json
{"template": "count_wells_county", "question": "How many wells are in Dunn County?",
 "messages": [{"role": "user", "content": "<SQL_PROMPT from api/router.py, filled in>"},
              {"role": "assistant", "content": "SELECT COUNT(*) AS wells FROM wells w WHERE w.county_code = '025'"}]}
```

The user message is exactly what production sends (`api.router.sql_prompt`): same rules,
schema text and examples, so the model trains on what it will see. "Today" is fixed at
2026-11-19 so the files regenerate identically.

About 60 templates (question shapes) are each filled with different counties, years,
operators, statuses, formations, fields, metrics, top-N sizes and time windows; ten of them
are questions the tables can't answer (drilling cost, royalties, prices, rigs, emissions...),
whose target is `NO_SQL`. Every SQL target must pass `clean_sql` and `invented_filters` and
run as `radar_ro`; targets that return no rows (or only NULLs) on the local data are dropped,
because any wrong query would "match" an empty answer.

**Split by template, not by row.** Seed 42, about 70/15/15 by example count, but a whole
template goes to one split, and SQL and NO_SQL templates are split separately so each split
has both. So test questions are shapes the model never saw in training, not paraphrases of
training rows. The app's six evaluation questions (`EVAL_QUESTIONS` in
`validate_dataset.py`) are kept out of every split.

```powershell
python -m ml.finetune.make_sql_dataset        # regenerate (needs the local db)
python -m ml.finetune.validate_dataset --run  # check, running every target as radar_ro
```

## Train (Colab or Kaggle, free T4)

See "Fine-tuning (Phase 3)" in the top-level README for the click-by-click steps. The
notebook trains LoRA r=16, alpha=32, dropout 0.05 on `q/k/v/o_proj`, 2 epochs, loss on the
SQL only, fp16. It writes `predictions_base.jsonl` (before) and `predictions_lora.jsonl`
(after) and the adapter folder `sql-lora-adapter/`.

## Evaluate

```powershell
python -m ml.finetune.eval_sql --ollama llama3.1:8b                 # local baseline
python -m ml.finetune.eval_sql --predictions predictions_lora.jsonl  # notebook output
```

- **execution accuracy**: the predicted SQL returns the same rows as the target (row order
  and extra columns ignored), or both are `NO_SQL`.
- **valid SQL rate**: on SQL questions, the share that passed the guards and ran.
- **NO_SQL accuracy**: on unanswerable questions, the share answered `NO_SQL`.

One attempt per question; production adds up to two retries that see the error, so the
live app does a little better than these numbers.
