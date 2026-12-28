"""The local and the hosted model side by side, from their saved eval runs.

    python -m eval.scorecard

Reads eval/results/local.json and eval/results/hosted.json, which eval/run_eval.py writes and
eval/judge.py adds the faithful row to. A number a run didn't measure shows as a dash.
"""

import json

from eval.run_eval import METRICS, RESULTS
from ingest.trace import PRICES

ROWS = {**METRICS, "faithful": "Faithful to its sources, of the answers a model wrote"}


def fraction(pair: list[int] | None) -> str:
    return f"{pair[0]}/{pair[1]} ({pair[0] / pair[1]:.0%})" if pair and pair[1] else "–"


def cost(run: dict) -> str:
    if run["target"].startswith("in-process"):
        return "$0, runs on your hardware" if run["model"] not in PRICES else "–"
    total = next(r for r in run["stats"]["routes"] if r["route"] == "all")
    return f"${total['cost_per_1000_usd']:.2f}, from /stats (last 30 days of traffic)"


def main() -> None:
    runs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (RESULTS / "local.json", RESULTS / "hosted.json") if p.exists()]  # fmt: skip
    if not runs:
        print("no runs yet: python -m eval.run_eval, then --url for the hosted radar")
        return
    print("| | " + " | ".join(f"{r['name']}: {r['model']}, {r['date']}" for r in runs) + " |")
    print("|---|" + "---|" * len(runs))
    for key, label in ROWS.items():
        print(f"| {label} | " + " | ".join(fraction(r["metrics"].get(key)) for r in runs) + " |")
    speed = [f"{m['median_s']} / {m['p95_s']}" if m.get("median_s") else "–"
             for m in (r["metrics"] for r in runs)]  # fmt: skip
    print("| Seconds per answer, median / 95th percentile | " + " | ".join(speed) + " |")
    print("| Model cost per 1,000 answers | " + " | ".join(map(cost, runs)) + " |")
    judges = [r["metrics"].get("judge", "not judged yet") for r in runs]
    print("| Faithfulness judged by | " + " | ".join(judges) + " |")
    print("| Ran against | " + " | ".join(r["target"] for r in runs) + " |")


if __name__ == "__main__":
    main()
