"""Traces: every model and tool call behind one answer, saved as one row of the traces table.

/ask opens a Trace (api/main.py). While it is open, each model call (api/router.py generate_*,
ingest/regs.py embed) and each tool call records a step: its input, output, latency, tokens and
estimated cost. Outside a trace (scripts, the enricher, the eval) recording does nothing.

Read them back (docs/runbook-bad-answer.md):
    python -m ingest.trace [--cloud] [--bad]          the 20 latest traces (--bad: thumbs-down
                                                      or failed only)
    python -m ingest.trace [--cloud] <id> [--full]    one trace, step by step
    python -m ingest.trace [--cloud] --gold           thumbs-down answers as eval test cases
--cloud reads the live site's traces (NEON_DATABASE_URL in .env). Totals: GET /stats.
"""

import json
import logging
import os
import secrets
import signal
import sys
import time
from contextvars import ContextVar
from datetime import timedelta

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger("uvicorn.error")  # uvicorn's logger, so lines show in docker logs

# USD per 1M tokens (input, output), standard on-demand. AWS Price List, AmazonBedrock offer
# for eu-north-1, version 20261223182958. Ollama models run locally: not listed, cost 0.
PRICES = {
    "qwen.qwen3-32b-v1:0": (0.15, 0.60),
    "amazon.titan-embed-text-v2:0": (0.021, 0.0),
}
EXPIRE_AFTER = timedelta(days=30)  # traces hold people's questions: keep them no longer

_steps: ContextVar[list[dict] | None] = ContextVar("trace_steps", default=None)


def cost(model: str, input_tokens: int | None, output_tokens: int | None) -> float:
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    return ((input_tokens or 0) * price_in + (output_tokens or 0) * price_out) / 1e6


def model(step, name, started, input, output, input_tokens=None, output_tokens=None) -> None:
    """Record a model call. started: time.perf_counter() just before the call.

    input is everything the model was sent, system prompt and history included.
    """
    # ponytail: so a step of a long conversation stores its whole history (a trace runs
    # ~10-100 KB); store the history once per trace if Neon storage gets tight
    tokens = {"input_tokens": input_tokens, "output_tokens": output_tokens}
    _record(step, "model", started, input, output, model=name, **tokens,
            cost_usd=cost(name, input_tokens, output_tokens))  # fmt: skip


def tool(step, started, input, output) -> None:
    """Record a tool call: a database query, a document search, a lookup."""
    _record(step, "tool", started, input, output)


def _record(step, kind, started, input, output, **extra) -> None:
    steps = _steps.get()
    if steps is not None:
        ms = round((time.perf_counter() - started) * 1000)
        steps.append({"step": step, "kind": kind, "ms": ms, **extra, "input": input,
                      "output": output})  # fmt: skip


class Trace:
    """One /ask: collects the steps, then saves one row, also when the request fails.

    Set .response (an AskResponse) before the block ends. latency_ms runs from opening to
    closing, so it doesn't include saving the trace itself (one more database round trip).
    Saving never fails the request: a database error is logged and the answer still goes out.
    """

    def __init__(self, engine: Engine, question: str, session_id: str | None = None):
        self.engine, self.question, self.session_id = engine, question, session_id
        self.id = secrets.token_hex(8)
        self.steps: list[dict] = []
        self.response = None
        self.route = None  # saved instead of the response's route when set ("AGENT")
        self.saved = False

    def __enter__(self):
        self.started = time.perf_counter()
        self._token = _steps.set(self.steps)
        return self

    def __exit__(self, exc_type, exc, tb):
        _steps.reset(self._token)
        ms = round((time.perf_counter() - self.started) * 1000)
        error = None
        if exc is not None:  # "502: model service unavailable: ..." or "ProgrammingError: ..."
            kind = getattr(exc, "status_code", exc_type.__name__)
            error = f"{kind}: {getattr(exc, 'detail', exc)}"[:2000]
        r = self.response
        row = {
            "id": self.id, "session_id": self.session_id, "question": self.question,
            "route": self.route or getattr(r, "route", None),
            "answered": getattr(r, "answered", None),
            "answer": getattr(r, "answer", None), "error": error,
            "ms": ms, "cost": sum(s.get("cost_usd", 0) for s in self.steps),
            "steps": json.dumps(self.steps, default=str),
        }  # fmt: skip
        try:
            with self.engine.begin() as c:
                # ponytail: prunes on every save with a full scan; index created_at past ~100k
                c.execute(
                    text("DELETE FROM traces WHERE created_at <= now() - :expire"),
                    {"expire": EXPIRE_AFTER},
                )
                c.execute(
                    text("""
                    INSERT INTO traces (id, session_id, question, route, answered, answer, error,
                                        latency_ms, cost_usd, steps)
                    VALUES (:id, :session_id, :question, :route, :answered, :answer, :error,
                            :ms, :cost, CAST(:steps AS jsonb))
                """),
                    row,
                )
            self.saved = True
        except SQLAlchemyError:
            log.exception("trace %s not saved", self.id)
        return False  # never swallow the request's own exception


def show(t: dict, full: bool = False) -> str:
    """One trace as text, step by step. Long texts are cut unless full: a prompt to its end,
    where the question and context are, and an output to its start."""

    def cut(v, end: bool = False) -> str:
        s = v if isinstance(v, str) else json.dumps(v, default=str)
        if not full and len(s) > 400:
            more = f"({len(s)} chars; --full shows all)"
            s = f"{more} …{s[-400:]}" if end else f"{s[:400]}… {more}"
        return s.replace("\n", "\n        ")  # keep continuation lines under their label

    outcome = "FAILED" if t["error"] else ("answered" if t["answered"] else "no answer")
    feedback = {1: "thumbs up", -1: "thumbs down"}.get(t["feedback"], "no feedback")
    lines = [
        f"trace {t['id']}  {t['created_at']:%Y-%m-%d %H:%M:%S %Z}  route {t['route']}  "
        f"{outcome}  {t['latency_ms'] / 1000:.1f} s  ${t['cost_usd']:.6f}  {feedback}",
        f"question: {t['question']}",
        f"answer:   {cut(t['answer'] or '')}",
    ]
    if t["error"]:
        lines.append(f"error:    {t['error']}")
    for i, s in enumerate(t["steps"], 1):
        head = f"\n{i}. {s['step']}  {s['kind']}  {s['ms']} ms"
        if s["kind"] == "model":
            head += (f"  {s['model']}  {s['input_tokens']} in / {s['output_tokens'] or 0} out "
                     f"tokens  ${s['cost_usd']:.6f}")  # fmt: skip
        request = s["input"]
        if s["kind"] == "model" and request and isinstance(request[0], dict):  # chat messages
            if full:  # system prompt, history and request, one message after another
                request = "\n".join(f"[{m['role']}] {m['content'] or m}" for m in request)
            else:  # the current request only
                request = request[-1]["content"]
        lines += [
            head,
            f"   in:  {cut(request, end=s['kind'] == 'model')}",
            f"   out: {cut(s['output'])}",
        ]
    return "\n".join(lines)


def test_cases(conn) -> list[dict]:
    """Each thumbs-down answer as an eval test case: an eval/gold.jsonl line, or, for a
    follow-up, an eval/conversations.jsonl line with the earlier turns that led to it. Routes
    and answerable are what happened, not what should have: check them before adding a line."""
    cases = []
    for t in conn.execute(text("SELECT * FROM traces WHERE feedback = -1 ORDER BY created_at")):
        earlier = conn.execute(
            text("""SELECT question, route, answered FROM traces WHERE session_id = :s
                    AND created_at < :at AND error IS NULL ORDER BY created_at"""),
            {"s": t.session_id, "at": t.created_at},
        ).all() if t.session_id else []  # fmt: skip
        turn = {"q": t.question, "route": t.route, "answerable": True}
        if earlier:
            turns = [{"q": e.question, "route": e.route, "answerable": e.answered} for e in earlier]
            cases.append({"about": f"thumbs down, trace {t.id}", "turns": [*turns, turn]})
        else:
            cases.append({"style": "feedback", **turn, "sources": []})
    return cases


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # `| head` ends quietly, not in a traceback
    args = sys.argv[1:]
    if "--cloud" in args:  # the live site's traces
        from dotenv import dotenv_values

        os.environ["DATABASE_URL"] = dotenv_values(".env")["NEON_DATABASE_URL"]
    from ingest.db import engine_from_env

    ids = [a for a in args if not a.startswith("--")]
    bad = "WHERE feedback = -1 OR error IS NOT NULL" if "--bad" in args else ""
    with engine_from_env().connect() as c:
        if "--gold" in args:
            hint = "check route, answerable and sources, then add each line to eval/gold.jsonl"
            print(f"# {hint} (one question) or eval/conversations.jsonl (turns)", file=sys.stderr)
            for case in test_cases(c):
                print(json.dumps(case))
        elif ids:
            t = c.execute(text("SELECT * FROM traces WHERE id = :id"), {"id": ids[0]}).mappings()
            row = t.first()
            print(show(dict(row), full="--full" in args) if row else f"no trace {ids[0]}")
        else:
            cols = "id, created_at, route, answered, latency_ms, feedback, error, question"
            for t in c.execute(
                text(f"SELECT {cols} FROM traces {bad} ORDER BY created_at DESC LIMIT 20")
            ):
                outcome = "FAILED" if t.error else ("answered" if t.answered else "no answer")
                mark = {1: " +1", -1: " -1"}.get(t.feedback, "")
                print(f"{t.id}  {t.created_at:%m-%d %H:%M}  {t.route or '-':6}  {outcome:9}  "
                      f"{t.latency_ms / 1000:5.1f} s{mark}  {t.question[:70]}")  # fmt: skip
