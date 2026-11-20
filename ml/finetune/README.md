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
(after), each with per-question latency, the adapter folder `sql-lora-adapter/`, and
`run.json` (settings and loss curve).

## Evaluate

```powershell
python -m ml.finetune.eval_sql --ollama llama3.1:8b                 # few-shot baseline
python -m ml.finetune.eval_sql --ollama llama3.1:8b --zero-shot     # zero-shot baseline
python -m ml.finetune.eval_sql --predictions predictions_lora.jsonl  # notebook output
```

- **execution accuracy**: the predicted SQL returns the same rows as the target (row order
  and extra columns ignored), or both are `NO_SQL`.
- **valid SQL rate**: on SQL questions, the share that passed the guards and ran.
- **NO_SQL accuracy**: on unanswerable questions, the share answered `NO_SQL`.

One attempt per question; production adds up to two retries that see the error, so the
live app does a little better than these numbers.

## Results (86 test questions, shapes never seen in training)

| System | Prompt | Execution accuracy | Valid SQL | NO_SQL correct | Cost / 1k questions |
|---|---|---|---|---|---|
| llama3.1:8b, Ollama | zero-shot (`--zero-shot`: rules and schema, no examples) | 38.4% | 82.1% | 0/8 | ~$0, local |
| llama3.1:8b, Ollama | few-shot (the production prompt: six worked examples) | **61.6%** | 94.9% | 0/8 | ~$0, local |
| Qwen2.5-1.5B-Instruct | few-shot, no training (`predictions_base.jsonl`) | *after the Colab run* | | | ~$0, self-hosted |
| Qwen2.5-1.5B + LoRA | same prompt, fine-tuned (`predictions_lora.jsonl`) | *after the Colab run* | | | ~$0, self-hosted |

Latency: `eval_sql` reports `p50_ms` when the predictions carry timings (the notebook's do).
Per-question zero-shot results are in `results_zero_shot.jsonl`. The six examples in the
production prompt are worth 23 points on their own (38.4% → 61.6%).
A T4 and a laptop GPU aren't comparable hardware, so compare latency only within a row group.
The notebook also writes `run.json` (base model, LoRA and training settings, split sizes,
the loss curve): commit it next to the prediction files as the run history.

**When fine-tuning wins, and when prompting is the better call.** Decide from the table, not
in advance:

- **Fine-tune** if the LoRA model matches or beats the few-shot 8B on execution accuracy:
  a 1.5B model is roughly 5× smaller, so it is cheaper and faster to serve, and production
  SQL questions all come from one fixed schema, which is the narrow, repetitive task LoRA
  is good at. NO_SQL is the thing to watch: the 8B never declines, and a model trained on 56
  NO_SQL targets should.
- **Keep prompting** if it doesn't: a prompt change ships in minutes, needs no GPU and no
  retraining when the schema changes, and the hosted Qwen3 32B already answers live traffic.
  The schema changing is the real cost of the fine-tune; every new column means
  regenerating the data and training again.
