"""Faithfulness judge: does the context an answer was written from state every claim in it?

    python -m eval.judge --calibrate [--cloud]             # vs the 39 answers checked by hand
    python -m eval.judge eval/results/local.json           # judge a run (traces in DATABASE_URL)
    python -m eval.judge eval/results/hosted.json --cloud  # traces in Neon (NEON_DATABASE_URL)

The judge is the model AI_PROVIDER selects (api/router.py). AI_PROVIDER=bedrock judges with
Qwen3 32B, the stronger of the two. A run's answers are judged against their traces, so the
judge sees exactly the context each answer was written from. Answers no model wrote (the well
lookup, the flaring rule) aren't judged.

Calibration: the Phase 4 run's 39 answers (eval/results/hybrid.jsonl), every one found faithful
by hand, plus a corrupted copy of each: a number the context states changed, "must" turned into
"need not", or an unsupported sentence added. A judge worth using passes the first 39 and catches
the second. Their citations keep each passage's first 300 characters, so the whole passages, as
the answer model saw them, come from the chunks table: a database with the regulations loaded.
"""

import json
import os
import re
import sys
from pathlib import Path

from sqlalchemy import text

from api.agent import PREVIOUS
from api.main import format_table
from api.router import LLM_MODEL, generate
from ingest import ai
from ingest.db import engine_from_env

LABELLED = Path("eval/results/hybrid.jsonl")
PROMPT = """You check whether an answer is faithful to the context it was written from.

CONTEXT:
{context}

ANSWER:
{answer}

List every claim in the ANSWER that the CONTEXT doesn't state or directly imply: a number,
date, name, condition or requirement that the CONTEXT lacks or contradicts. Citation markers
like [1] are not claims. Reply with JSON only, in this form:
{{"unsupported": ["<claim>", ...]}}
and {{"unsupported": []}} when the CONTEXT supports every claim."""

NUMBER_WORDS = {"one": "three", "two": "five", "three": "seven", "four": "nine", "five": "eight",
                "six": "eleven", "ten": "fifteen", "twelve": "twenty", "twenty": "forty",
                "thirty": "forty-five", "sixty": "ninety", "ninety": "sixty",
                "fifty": "seventy-five", "hundred": "thousand", "thousand": "hundred"}  # fmt: skip
NUMBER = re.compile(r"(?<![\w\[.-])(\d[\d,]*|" + "|".join(NUMBER_WORDS) + r")(?![\w\]-])", re.I)
INVENTED = " The operator must also report it to the U.S. Environmental Protection Agency [1]."


def judge(context: str, answer: str) -> list[str] | None:
    """The answer's unsupported claims ([] = faithful), or None if the reply isn't that JSON."""
    out = generate(PROMPT.format(context=context, answer=answer), 400, step="judge")
    found = re.search(r"\{.*\}", out, re.S)
    try:
        claims = json.loads(found.group())["unsupported"] if found else None
    except (ValueError, KeyError):
        return None
    return claims if isinstance(claims, list) else None


def corrupt(answer: str, context: str) -> tuple[str, str]:
    """A copy of the answer the context no longer supports, and how it was changed."""
    for m in NUMBER.finditer(answer):  # a number the context states, changed (not a year)
        old = m.group()
        year = old.isdigit() and 1900 <= int(old) <= 2100
        if year or not re.search(rf"(?<![\w.]){re.escape(old)}(?!\w)", context, re.I):
            continue
        if old[0].isdigit():
            new = str(int(old.replace(",", "")) * 3 + 7)
        else:
            new = NUMBER_WORDS[old.lower()]
        if not re.search(rf"(?<![\w.]){re.escape(new)}(?!\w)", context, re.I):
            return answer[: m.start()] + new + answer[m.end() :], "number"
    for old, new in ((" must ", " need not "), (" shall ", " need not ")):
        if old in answer:
            return answer.replace(old, new, 1), "requirement"
    return answer.rstrip() + INVENTED, "invented"


def labelled_context(citations: list[dict], conn) -> str:
    """The answer prompt's context, rebuilt from a Phase 4 answer's citations, with each
    passage made whole again from the chunks table."""
    blocks = []
    for c in citations:
        if c["kind"] == "database":
            table = format_table(c["columns"], c["rows"])
            block = f"DATABASE RESULT of this query:\n{c['snippet']}\n" \
                    f"Result ({len(c['rows'])} rows):\n{table}"  # fmt: skip
        else:
            whole = conn.execute(
                text("SELECT content FROM chunks WHERE starts_with(content, :s) LIMIT 1"),
                {"s": c["snippet"]},
            ).scalar()
            if whole is None:
                print(f"NOT IN THE DATABASE, judged on its start: {c['snippet'][:70]!r}")
            block = f"({c['title']}) {whole or c['snippet']}"
        blocks.append(f"[{c['n']}] {block}")
    return "\n\n".join(blocks)


def traced_context(conn, trace_id: str) -> str | None:
    """What the model that wrote a traced answer saw: the context in its "answer" prompt, or
    for the agent (api/agent.py), the previous answer's sources and the tool results its last
    call was sent."""
    steps = conn.execute(text("SELECT steps FROM traces WHERE id = :id"), {"id": trace_id})
    steps = [s for s in (steps.scalar() or []) if s["kind"] == "model"]
    if asked := [s for s in steps if s["step"] == "answer"]:
        prompt = asked[-1]["input"][-1]["content"]
        return prompt.split("CONTEXT:\n", 1)[1].split("\n\nQUESTION:", 1)[0]
    if agent := [s for s in steps if s["step"] == "agent"]:
        blocks = [b for m in agent[-1]["input"][1:] for b in m["content"]]
        found = [
            b["text"].removeprefix(f"{PREVIOUS}\n\n")
            for b in blocks
            if b.get("text", "").startswith(PREVIOUS)
        ]  # the previous answer's sources
        found += [b["toolResult"]["content"][0]["text"] for b in blocks if "toolResult" in b]
        return "\n\n".join(found) or None
    return None  # an answer no model wrote, or a trace that has expired


def calibrate(model: str) -> None:
    rows = [json.loads(line) for line in LABELLED.read_text(encoding="utf-8").splitlines()]
    passed = caught = errors = 0
    kinds = {}
    with engine_from_env().connect() as conn:
        contexts = {r["q"]: labelled_context(r["citations"], conn) for r in rows if r["answered"]}
    for r in (r for r in rows if r["answered"]):
        context = contexts[r["q"]]
        bad, kind = corrupt(r["answer"], context)
        kinds[kind] = kinds.get(kind, 0) + 1
        for answer, faithful in ((r["answer"], True), (bad, False)):
            claims = judge(context, answer)
            if claims is None:
                errors += 1
                print(f"NO VERDICT: {r['q']}")
            elif (claims == []) == faithful:
                passed += faithful
                caught += not faithful
            else:
                print(f"{'FLAGGED A FAITHFUL' if faithful else 'MISSED A CORRUPTED'} ({kind}): "
                      f"{r['q']}\n    {answer[:200]!r}\n    unsupported: {claims}")  # fmt: skip
    n = sum(kinds.values())
    print(f"\n## Judge: {model}\n\n| Answers | Judged right |\n|---|---|")
    print(f"| Faithful (checked by hand) | {passed}/{n} |")
    print(f"| Corrupted ({', '.join(f'{v} {k}' for k, v in kinds.items())}) | {caught}/{n} |")
    print(f"| No verdict | {errors} |")


def judge_run(path: Path, model: str) -> None:
    run = json.loads(path.read_text(encoding="utf-8"))
    items = run["answers"] + [t for c in run["conversations"] for t in c["turns"]]
    faithful = judged = 0
    with engine_from_env().connect() as conn:
        for i in items:
            got = i["got"]
            if not got.get("answered") or not got.get("trace_id"):
                continue
            context = traced_context(conn, got["trace_id"])
            if context is None:
                continue
            got["unsupported"] = judge(context, got["answer"])
            if got["unsupported"] is None:
                print(f"NO VERDICT: {i['q']}")
                continue
            judged += 1
            faithful += got["unsupported"] == []
            if got["unsupported"]:
                print(f"UNSUPPORTED: {i['q']}\n    {got['unsupported']}")
    if not judged:  # e.g. a run older than the traces kept (30 days): keep what it has
        print(f"{path}: no traced answers left to judge")
        return
    run["metrics"]["faithful"] = [faithful, judged]
    run["metrics"]["judge"] = model
    path.write_text(json.dumps(run, indent=1, default=str), encoding="utf-8")
    print(f"\n{path}: {faithful}/{judged} model-written answers faithful (judge: {model})")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--cloud" in args:  # the live site's traces
        from dotenv import dotenv_values

        os.environ["DATABASE_URL"] = dotenv_values(".env")["NEON_DATABASE_URL"]
    model = ai.BEDROCK_MODEL if ai.PROVIDER == "bedrock" else LLM_MODEL
    if "--calibrate" in args:
        calibrate(model)
    else:
        judge_run(Path(next(a for a in args if not a.startswith("--"))), model)
