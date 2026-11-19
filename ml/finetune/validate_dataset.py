"""Validate the text-to-SQL splits (train/valid/test.jsonl) before training.

    python -m ml.finetune.validate_dataset          # structure, guards, split hygiene
    python -m ml.finetune.validate_dataset --run    # also run every target SQL as radar_ro

Each line: {"template", "question", "messages": [user, assistant]}. The user message is the
production SQL prompt for the question; the assistant message is the target SQL or NO_SQL.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from api.router import NO_SQL, clean_sql, run_readonly

ROOT = Path(__file__).resolve().parent
SPLITS = ("train", "valid", "test")
EVAL_QUESTIONS = (  # the app's evaluation questions: never in any split
    "How many wells are in the database?",
    "Which county produced the most gas in 2024?",
    "Which well is the deepest?",
    "How many permits has each operator filed in Dunn County?",
    "What was North Dakota's crude oil production in the latest EIA month?",
    "Which operator has the most plugged wells?",
)


def check_example(ex: dict, run: bool = False) -> list[str]:
    """Problems with one example; empty when it is fine."""
    msgs = ex.get("messages")
    question = ex.get("question")
    if not isinstance(question, str) or not ex.get("template"):
        return ["needs question and template"]
    if not isinstance(msgs, list) or [m.get("role") for m in msgs] != ["user", "assistant"]:
        return ["messages must be exactly user, assistant"]
    prompt, target = msgs[0]["content"], msgs[1]["content"]
    if not prompt.endswith(f"Question: {question}\nSQL:"):
        return ["user message is not the SQL prompt for this question"]
    if target == NO_SQL:
        return []
    try:
        if clean_sql(target, question) != target:
            return ["target changes under clean_sql (fences or trailing ';')"]
        if run:
            run_readonly(target)
    except Exception as e:  # ValueError from the guards, DBAPIError from Postgres
        return [f"target rejected: {str(e).splitlines()[0]}"]
    return []


def check_splits(splits: dict[str, list[dict]], run: bool = False) -> list[str]:
    """Every example valid, no question twice, no template in two splits, no eval questions."""
    errors = []
    owner: dict[str, str] = {}
    seen: set[str] = set()
    evals = {q.lower() for q in EVAL_QUESTIONS}
    for name, rows in splits.items():
        if not rows:
            errors.append(f"{name}: empty")
        for i, ex in enumerate(rows, 1):
            where = f"{name}:{i}"
            errors += [f"{where}: {e}" for e in check_example(ex, run)]
            q, t = ex.get("question", ""), ex.get("template", "")
            if q.lower() in evals:
                errors.append(f"{where}: reuses an evaluation question: {q}")
            if q in seen:
                errors.append(f"{where}: duplicate question: {q}")
            seen.add(q)
            if owner.setdefault(t, name) != name:
                errors.append(f"{where}: template {t} is in both {owner[t]} and {name}")
    return errors


def load(name: str) -> list[dict]:
    path = ROOT / f"{name}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="run each target SQL as radar_ro")
    args = parser.parse_args()
    splits = {s: load(s) for s in SPLITS}
    for name, rows in splits.items():
        no_sql = sum(r["messages"][1]["content"] == NO_SQL for r in rows)
        print(f"{name}: {len(rows)} examples ({no_sql} NO_SQL)")
    if errors := check_splits(splits, args.run):
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Dataset is valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
