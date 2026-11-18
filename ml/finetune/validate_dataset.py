"""Validate conversational JSONL prepared for supervised fine-tuning."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
SPLITS = ("train.jsonl", "eval.jsonl")
CONTEXT_NUMBER = re.compile(r"(?m)^\[(\d+)\]\s")
CITATION = re.compile(r"\[(\d+)\]")


def validate_example(value: Any, path: Path, line_number: int) -> list[str]:
    location = f"{path.name}:{line_number}"
    errors: list[str] = []
    if not isinstance(value, dict) or not isinstance(value.get("messages"), list):
        return [f"{location}: expected an object with a messages array"]

    messages = value["messages"]
    if [m.get("role") for m in messages if isinstance(m, dict)] != [
        "system",
        "user",
        "assistant",
    ]:
        errors.append(f"{location}: expected exactly system, user, assistant messages")
        return errors

    system, user, assistant = messages
    if not all(isinstance(m, dict) for m in messages):
        return [f"{location}: each message must be an object"]
    if not all(isinstance(m.get("content"), str) and m["content"].strip() for m in messages):
        errors.append(f"{location}: each message needs non-empty string content")
        return errors

    user_text = user["content"]
    if "CONTEXT:" not in user_text or "QUESTION:" not in user_text:
        errors.append(f"{location}: user content must include CONTEXT: and QUESTION:")
        return errors

    answer = assistant["content"].strip()
    context = user_text.split("QUESTION:", maxsplit=1)[0]
    available_numbers = set(CONTEXT_NUMBER.findall(context))
    citations = set(CITATION.findall(answer))

    # The configured app refusal token is the sole allowed uncited answer. It may
    # still include numbered passages when those passages are related but insufficient.
    if answer != "INSUFFICIENT_CONTEXT":
        if not available_numbers:
            errors.append(f"{location}: answer has no numbered evidence context")
        unsupported = citations - available_numbers
        if unsupported:
            errors.append(
                f"{location}: cites missing context number(s): {', '.join(sorted(unsupported))}"
            )
        if available_numbers and not citations:
            errors.append(f"{location}: non-abstaining answer must cite numbered evidence")
    if not system["content"].strip():
        errors.append(f"{location}: system instruction is empty")
    return errors


def load_split(path: Path) -> tuple[int, list[str]]:
    if not path.exists():
        return 0, [f"{path.name}: file does not exist"]

    count = 0
    errors: list[str] = []
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw_line.strip():
            continue
        try:
            value = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            errors.append(f"{path.name}:{line_number}: invalid JSON: {exc.msg}")
            continue
        count += 1
        errors.extend(validate_example(value, path, line_number))
    return count, errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="allow empty splits while preparing the initial dataset",
    )
    args = parser.parse_args()

    counts: dict[str, int] = {}
    errors: list[str] = []
    for split in SPLITS:
        counts[split] = 0
        count, split_errors = load_split(ROOT / split)
        counts[split] = count
        errors.extend(split_errors)
        if not args.allow_empty and count == 0:
            errors.append(f"{split}: split is empty (use --allow-empty during setup)")

    if counts["train.jsonl"] and counts["eval.jsonl"]:
        train_data = (ROOT / "train.jsonl").read_text(encoding="utf-8").strip()
        eval_data = (ROOT / "eval.jsonl").read_text(encoding="utf-8").strip()
        if train_data == eval_data:
            errors.append("train.jsonl and eval.jsonl must not be identical")

    for split, count in counts.items():
        print(f"{split}: {count} example(s)")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Dataset structure is valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
