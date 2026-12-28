"""Score the radar on the gold set (plan 7.4).

    python -m eval.run_eval                    # retrieval, router and refusals (calls the LLM)
    python -m eval.run_eval --retrieval-only   # search only: fast, no LLM
    python -m eval.run_eval --retrieval-only --check   # CI: exit 1 if search got worse (GATE)

A source is a section number ("43-02-03-60.2") or "doc:<title words>" for documents without
section numbers. Matching on section numbers, not row ids, keeps the gold set valid on any
database (local or Neon). Answers are saved to eval/results/ for the manual faithfulness review.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from statistics import mean

import api.main
from api.main import answer_question, search_documents
from api.router import classify_route

GOLD = Path("eval/gold.jsonl")
RESULTS = Path("eval/results")
KS = (5, 8)
SEARCHES = ("hybrid", "dense")
# Hybrid recall@k on all questions with sources, as CI measures it (28 Dec 2026: 34 and 35 of
# 36). --check fails below these, so a change that loses even one expected section fails.
# Raise them when search improves.
GATE = {5: 0.944, 8: 0.972}


def hit(source: str, row) -> bool:
    if source.startswith("doc:"):
        return source[4:] in row["title"]
    # "43-02-03-60. " must not match "43-02-03-60.2. ": compare the whole heading number
    return re.match(rf"{re.escape(source)}\. ", row["content"]) is not None


def recall(sources: list[str], rows) -> float:
    return sum(any(hit(s, r) for r in rows) for s in sources) / len(sources)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--search", choices=SEARCHES, default="hybrid")
    ap.add_argument("--retrieval-only", action="store_true")
    ap.add_argument("--check", action="store_true", help="exit 1 if recall is below GATE")
    args = ap.parse_args()

    def search(q: str, k: int) -> list:
        return search_documents(q, k, mode=args.search)

    api.main.search_documents = search  # answer_question looks it up at call time
    gold = [json.loads(line) for line in GOLD.read_text(encoding="utf-8").splitlines() if line]

    # ---- retrieval: recall@k on questions that have expected sources
    with_sources = [g for g in gold if g["sources"]]
    scores = {k: [] for k in KS}
    misses = []
    for g in with_sources:
        rows = search(g["q"], max(KS))
        for k in KS:
            scores[k].append(recall(g["sources"], rows[:k]))
        if scores[max(KS)][-1] < 1:
            misses.append((g["q"], g["sources"], [r["content"][:24] for r in rows[:3]]))

    print(f"\n## {args.search} search, {len(with_sources)} questions with sources\n")
    styles = sorted({g["style"] for g in with_sources})
    print("| Metric | All | " + " | ".join(styles) + " |\n|---|---|" + "---|" * len(styles))
    for k in KS:
        cells = [mean(scores[k])] + [
            mean([s for s, g in zip(scores[k], with_sources, strict=True) if g["style"] == st])
            for st in styles
        ]
        print(f"| Recall@{k} | " + " | ".join(f"{c:.2f}" for c in cells) + " |")
    for q, want, got in misses:
        print(f"MISS@{max(KS)}: {q}\n    want {want}, top 3 start with {got}")
    if args.check:
        got = ", ".join(f"recall@{k} {mean(scores[k]):.3f} (gate {GATE[k]})" for k in KS)
        worse = any(mean(scores[k]) < GATE[k] for k in KS)
        print(f"\nsearch check {'FAILED' if worse else 'passed'}: {got}")
        if worse:
            sys.exit(1)
    if args.retrieval_only:
        return

    # ---- router accuracy and refusals (LLM calls)
    RESULTS.mkdir(exist_ok=True)
    routed = answered_ok = refused_ok = 0
    out = []
    for g in gold:
        label = classify_route(g["q"])
        r = answer_question(g["q"], k=5)
        routed += label == g["route"]
        answered_ok += g["answerable"] and r.answered
        refused_ok += not g["answerable"] and not r.answered
        cites = [c.model_dump(exclude_none=True) for c in r.citations]
        out.append({**g, "router_label": label, "answered": r.answered, "answer": r.answer,
                    "citations": cites})  # fmt: skip
        if label != g["route"]:
            print(f"ROUTE: {g['q']}\n    want {g['route']}, got {label}")
        if g["answerable"] != r.answered:
            print(f"ANSWERED={r.answered}: {g['q']}\n    {r.answer[:160]}")
    answerable = sum(g["answerable"] for g in gold)
    print("\n| Metric | Score |\n|---|---|")
    print(f"| Router accuracy | {routed}/{len(gold)} |")
    print(f"| Answered (answerable questions) | {answered_ok}/{answerable} |")
    print(f"| Correct refusals (unanswerable) | {refused_ok}/{len(gold) - answerable} |")
    path = RESULTS / f"{args.search}.jsonl"
    path.write_text("".join(json.dumps(o, default=str) + "\n" for o in out), encoding="utf-8")
    print(f"\nanswers saved to {path} for the faithfulness review")


if __name__ == "__main__":
    main()
