"""Score a model on test.jsonl by execution accuracy.

    python -m ml.finetune.eval_sql --ollama llama3.1:8b          # local baseline (few-shot)
    python -m ml.finetune.eval_sql --ollama llama3.1:8b --zero-shot
    python -m ml.finetune.eval_sql --predictions predictions_lora.jsonl   # from the notebook

A prediction is correct when its SQL, run as radar_ro after the production guards, returns
the same rows as the target SQL (row order and extra columns ignored), or when both say
NO_SQL. One attempt per question: production's two error-driven retries are not used here.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from itertools import product
from pathlib import Path
from statistics import median

from api import router
from api.router import NO_SQL, clean_sql, run_readonly
from ml.finetune.validate_dataset import load


def norm(v):
    if isinstance(v, Decimal | float):
        return round(float(v), 2)
    if isinstance(v, date | datetime):
        return v.isoformat()
    return v


def zero_shot(prompt: str) -> str:
    """The production prompt minus its worked examples (the default prompt is few-shot)."""
    head, _, rest = prompt.partition("\nExamples:\n")
    return head + "\n" + rest[rest.rindex("Question: ") :]


def results_match(gold: list[tuple], pred: list[tuple]) -> bool:
    """Same rows in any order; the prediction may carry extra columns (operator names...)."""
    gold = [tuple(map(norm, r)) for r in gold]
    pred = [tuple(map(norm, r)) for r in pred]
    if len(gold) != len(pred):
        return False
    if not gold:
        return True
    gcols, pcols = list(zip(*gold, strict=True)), list(zip(*pred, strict=True))

    def key(col):
        return sorted(col, key=repr)

    # for each target column, the predicted columns holding the same values
    cands = [[i for i, p in enumerate(pcols) if key(p) == key(g)] for g in gcols]
    want = Counter(gold)
    for pick in product(*cands):
        if (
            len(set(pick)) == len(pick)
            and Counter(zip(*(pcols[i] for i in pick), strict=False)) == want
        ):
            return True
    return False


def score(question: str, target: str, output: str) -> dict:
    """One test item: did the model answer it, and was the SQL valid?"""
    said_no_sql = NO_SQL in output
    if target == NO_SQL:
        return {"no_sql_item": True, "correct": said_no_sql, "valid": None}
    if said_no_sql:
        return {"no_sql_item": False, "correct": False, "valid": False, "error": "said NO_SQL"}
    try:
        _, pred = run_readonly(clean_sql(output, question))
    except Exception as e:  # guard ValueError or a Postgres error: invalid SQL
        return {"no_sql_item": False, "correct": False, "valid": False, "error": str(e)[:200]}
    _, gold = run_readonly(target)
    return {"no_sql_item": False, "correct": results_match(gold, pred), "valid": True}


def summarize(results: list[dict]) -> dict:
    sql = [r for r in results if not r["no_sql_item"]]
    nos = [r for r in results if r["no_sql_item"]]

    def pct(rows, key):
        return round(100 * sum(bool(r[key]) for r in rows) / len(rows), 1) if rows else None

    return {
        "items": len(results),
        "execution_accuracy": pct(results, "correct"),
        "valid_sql_rate": pct(sql, "valid"),
        "sql_accuracy": pct(sql, "correct"),
        "no_sql_accuracy": pct(nos, "correct"),
        "p50_ms": median(ms) if (ms := [r["ms"] for r in results if r.get("ms")]) else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--ollama", metavar="MODEL", help="ask this local Ollama model")
    src.add_argument("--predictions", type=Path, help='JSONL of {"question", "output"}')
    parser.add_argument("--zero-shot", action="store_true", help="--ollama without the examples")
    parser.add_argument("--out", type=Path, help="write per-question results here")
    args = parser.parse_args()

    test = load("test")
    if args.predictions:
        lines = args.predictions.read_text(encoding="utf-8").splitlines()
        preds = {p["question"]: p for p in map(json.loads, filter(None, lines))}
    else:
        router.LLM_MODEL = args.ollama
    results = []
    for i, ex in enumerate(test, 1):
        q, (prompt, target) = ex["question"], [m["content"] for m in ex["messages"]]
        if args.predictions:
            output, ms = preds[q]["output"], preds[q].get("ms")
        else:
            if args.zero_shot:
                prompt = zero_shot(prompt)
            t0 = time.perf_counter()
            output = router.generate_ollama([{"role": "user", "content": prompt}], 400).strip()
            ms = round(1000 * (time.perf_counter() - t0))
        r = score(q, target, output) | {"question": q, "output": output, "ms": ms}
        results.append(r)
        print(f"{i:3}/{len(test)} {'ok ' if r['correct'] else 'BAD'} {q}", flush=True)
    if args.out:
        args.out.write_text("".join(json.dumps(r, default=str) + "\n" for r in results), "utf-8")
    print(json.dumps(summarize(results), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
