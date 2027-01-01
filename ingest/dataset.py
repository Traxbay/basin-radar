"""The customer's data the radar serves: datasets/<DATASET>.toml, default north-dakota.

Everything about one state's data that isn't code lives there: its counties, its
regulations, how its exports name their columns, the SQL model's examples. Adding a customer
is a new file (docs/onboarding.md).

    DATASET=<name or path.toml> python -m ingest.dataset    # every prompt the models get
"""

import os
import tomllib
from pathlib import Path

NAME = os.environ.get("DATASET", "north-dakota")
DIR = Path(__file__).resolve().parent.parent / "datasets"  # also in the Lambda zip


def load(name: str = NAME) -> dict:
    """A dataset by name (datasets/<name>.toml), or by the path of a .toml kept elsewhere, such
    as in the customer's own repository."""
    path = Path(name) if name.endswith(".toml") else DIR / f"{name}.toml"
    d = tomllib.loads(path.read_text(encoding="utf-8"))
    defaults = {"columns": {}, "reviewed": [], "regulation": [], "eval": {}, "data": {}}
    return {"name": path.stem if path.stem != "dataset" else path.parent.name, **defaults, **d}


D = load()
COUNTIES: dict[str, str] = D["counties"]

if __name__ == "__main__":
    from api import agent, history, mcp, router
    from api.main import ANSWER_RULES

    for title, prompt in [("system", router.SYSTEM_PROMPT), ("route", router.ROUTER_PROMPT),
                          ("sql", router.SQL_PROMPT), ("answer", ANSWER_RULES),
                          ("agent", agent.SYSTEM), ("summary", history.SUMMARY_PROMPT),
                          ("mcp", mcp.INSTRUCTIONS)]:  # fmt: skip
        print(f"===== {title}\n{prompt}\n")
    for t in agent.TOOLS:
        print(f"===== tool {t['toolSpec']['name']}\n{t['toolSpec']['description']}\n")
