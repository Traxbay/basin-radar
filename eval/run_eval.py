"""Score the radar: regulation search, the gold questions, and follow-up conversations.

    python -m eval.run_eval                      # all of it, answered by this checkout
    python -m eval.run_eval --url URL --model M  # answers from a deployed radar (no search part)
    python -m eval.run_eval --url URL --model M --agent  # the same, answered by api/agent.py
    python -m eval.run_eval --retrieval-only     # search only: fast, no LLM
    python -m eval.run_eval --retrieval-only --check   # CI: exit 1 if search got worse (GATE)

A source is a section number ("43-02-03-60.2") or "doc:<title words>" for documents without
section numbers. Matching on section numbers, not row ids, keeps the gold set valid on any
database (local or Neon).

Answers go through POST /ask, in-process or over HTTP, so a local and a hosted run measure the
same things. Each gold question is its own conversation. Each line of eval/conversations.jsonl
is one conversation, whose later questions only make sense after the earlier ones. Results go
to eval/results/{local,hosted}.json, for eval/judge.py and eval/scorecard.py.
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path
from statistics import mean, median, quantiles

import httpx

GOLD = Path("eval/gold.jsonl")
CONVERSATIONS = Path("eval/conversations.jsonl")
RESULTS = Path("eval/results")
KS = (5, 8)
SEARCHES = ("hybrid", "dense")
# Hybrid recall@k on all questions with sources, as CI measures it (28 Dec 2026: 34 and 35 of
# 36). --check fails below these, so a change that loses even one expected section fails.
# Raise them when search improves.
GATE = {5: 0.944, 8: 0.972}


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def hit(source: str, row) -> bool:
    if source.startswith("doc:"):
        return source[4:] in row["title"]
    # "43-02-03-60. " must not match "43-02-03-60.2. ": compare the whole heading number
    return re.match(rf"{re.escape(source)}\. ", row["content"]) is not None


def recall(sources: list[str], rows) -> float:
    return sum(any(hit(s, r) for r in rows) for s in sources) / len(sources)


def found(expected: str, answer: str) -> bool:
    """One of expected's |-separated values is in the answer as a whole word: "5" is not found
    in "2015". Thousands separators don't count: "16610" is found in "16,610 feet"."""
    text = re.sub(r"(?<=\d),(?=\d{3})", "", answer)
    return any(re.search(rf"(?<![\w.]){re.escape(e)}(?!\w)", text, re.I)
               for e in expected.split("|"))  # fmt: skip


def ask(client, question: str, session: str, agent: bool = False) -> dict:
    t0 = time.perf_counter()
    body = {"question": question, "session_id": session} | ({"agent": True} if agent else {})
    r = client.post("/ask", json=body)
    got = {"status": r.status_code, "secs": round(time.perf_counter() - t0, 2)}
    return got | (r.json() if r.status_code == 200 else {"error": r.text[:300]})


def score(want: dict, got: dict) -> dict:
    """want: a gold question or a conversation turn. Checks only what it states."""
    docs = [{"content": c["snippet"], "title": c["title"] or ""}
            for c in got.get("citations", []) if c["kind"] == "document"]  # fmt: skip
    checks = {"answered": got.get("answered") == want["answerable"]}
    if want.get("route"):
        checks["route"] = got.get("route") in want["route"].split("|")
    if want.get("expect"):
        checks["expect"] = all(found(e, got.get("answer", "")) for e in want["expect"])
    if want.get("sources"):  # every expected section among the passages the answer shows
        checks["sources"] = recall(want["sources"], docs) == 1
    return {**want, "got": got, "checks": checks}


def summarize(answers: list[dict], conversations: list[dict]) -> dict:
    """[right, out of] per check, and seconds per answer."""
    turns = [t for c in conversations for t in c["turns"]]

    def count(check: str, items=answers, where=lambda i: True) -> list[int]:
        xs = [i["checks"][check] for i in items if check in i["checks"] and where(i)]
        return [sum(xs), len(xs)]

    def right(t: dict) -> bool:
        return all(t["checks"].values())

    ok = [i["got"] for i in answers + turns if i["got"]["status"] == 200]
    secs = [got["secs"] for got in ok]
    costs = [got.get("cost_usd") for got in ok]  # sent by /ask since Week 4
    return {
        "route": count("route"),
        "answered": count("answered", where=lambda i: i["answerable"]),
        "refused": count("answered", where=lambda i: not i["answerable"]),
        "sources": count("sources"),
        "conversations": [
            sum(all(map(right, c["turns"])) for c in conversations),
            len(conversations),
        ],
        "turns": [sum(map(right, turns)), len(turns)],
        "errors": sum(i["got"]["status"] != 200 for i in answers + turns),
        "median_s": round(median(secs), 1),
        "p95_s": round(quantiles(secs, n=20)[-1], 1),
        "cost_per_1000": None if None in costs else round(1000 * mean(costs), 3),
    }


METRICS = {
    "route": "Route taken as expected (SQL, DOCS or HYBRID)",
    "answered": "Answered, of answerable questions",
    "refused": "Refused, of unanswerable questions",
    "sources": "Expected section among the passages shown",
    "conversations": "Conversations with every turn right",
    "turns": "Conversation turns right",
}


def answer_all(gold: list[dict], client, url: str | None, model: str, agent: bool) -> None:
    name = ("hosted" if url else "local") + ("-agent" if agent else "")
    stamp = f"eval-{time.strftime('%Y%m%d-%H%M')}{'-agent' if agent else ''}"  # session ids
    answers, conversations = [], []
    for i, g in enumerate(gold, 1):
        answers.append(score(g, ask(client, g["q"], f"{stamp}-q{i:02d}", agent)))
        time.sleep(0.5 if url else 0)  # the hosted API allows 2 requests a second
    for i, c in enumerate(load(CONVERSATIONS), 1):
        turns = []
        for t in c["turns"]:
            turns.append(score(t, ask(client, t["q"], f"{stamp}-c{i:02d}", agent)))
            time.sleep(0.5 if url else 0)
        conversations.append({"about": c["about"], "turns": turns})

    for i in answers + [t for c in conversations for t in c["turns"]]:
        for check, ok in i["checks"].items():
            if not ok:
                want = i["answerable"] if check == "answered" else i[check]
                got = i["got"]
                print(
                    f"{check.upper()}: {i['q']}\n    want {want}, got {got.get('route')} "
                    f"{got.get('answer', got.get('error', ''))[:150]!r}"
                )
    m = summarize(answers, conversations)
    print(f"\n## {model}\n\n| Metric | Score |\n|---|---|")
    for key, label in METRICS.items():
        print(f"| {label} | {m[key][0]}/{m[key][1]} |")
    print(f"| Errors | {m['errors']} |")
    print(f"| Seconds per answer, median / 95th percentile | {m['median_s']} / {m['p95_s']} |")
    print(f"| Model cost per 1,000 answers | ${m['cost_per_1000']} |")

    stats = client.get("/stats")
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps({
        "name": name, "target": url or "in-process", "model": model,
        "date": time.strftime("%Y-%m-%d"), "metrics": m,
        "stats": stats.json() if stats.status_code == 200 else None,
        "answers": answers, "conversations": conversations,
    }, indent=1, default=str), encoding="utf-8")  # fmt: skip
    print(f"\nsaved to {path}: next, python -m eval.judge {path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--search", choices=SEARCHES, default="hybrid", help="for the search part")
    ap.add_argument("--retrieval-only", action="store_true")
    ap.add_argument("--check", action="store_true", help="exit 1 if recall is below GATE")
    ap.add_argument("--url", help="answer with a deployed radar, e.g. the hosted one")
    ap.add_argument("--model", help="the deployed radar's model, for the scorecard")
    ap.add_argument("--agent", action="store_true", help="answer with api/agent.py (Week 4)")
    args = ap.parse_args()
    gold = load(GOLD)
    if args.url:  # nothing of this checkout runs: no database or model needed here
        with httpx.Client(base_url=args.url, timeout=180) as client:
            answer_all(gold, client, args.url, args.model or "unknown model", args.agent)
        return
    import api.main
    from api.main import search_documents
    from api.router import LLM_MODEL
    from ingest import ai

    # ---- retrieval: recall@k on questions that have expected sources
    with_sources = [g for g in gold if g["sources"]]
    scores = {k: [] for k in KS}
    misses = []
    for g in with_sources:
        rows = search_documents(g["q"], max(KS), mode=args.search)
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

    # ---- answers, from this checkout's app in-process (the local model unless AI_PROVIDER says)
    from fastapi.testclient import TestClient

    model = ai.BEDROCK_MODEL if ai.PROVIDER == "bedrock" else LLM_MODEL
    client = TestClient(api.main.app, raise_server_exceptions=False)
    answer_all(gold, client, None, model, args.agent)


if __name__ == "__main__":
    main()
