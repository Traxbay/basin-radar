# api/history.py
"""Chat history per conversation, so each LLM call sees the earlier turns.

Kept in Postgres (table chat_sessions), not process memory: on Lambda consecutive requests can
land on different instances. The system prompt is never stored: router.generate adds it per call.

Messages use Ollama's /api/chat shape:
  {"role": "user" | "assistant", "content": "..."}
  {"role": "assistant", "content": "", "tool_calls": [{"function": {"name", "arguments"}}]}
  {"role": "tool", "tool_name": "...", "content": "..."}
"""

import json
from datetime import timedelta

from sqlalchemy import Engine, text

from api.router import bedrock_messages, generate
from ingest.dataset import D

KEEP = 20  # messages kept verbatim after a compaction
COMPACT_AT = 30  # compact once past this, not every turn: each compaction is an extra LLM call
EXPIRE_AFTER = timedelta(days=30)  # a conversation idle this long is never loaded, then deleted

SUMMARY_PROMPT = f"""Summarize this conversation with a {D['region']} oil and gas assistant in at
most 120 words. Keep every operator, well, county, formation, date range and number that was
asked about or answered, so later questions can refer back to them. Output only the summary.

{{transcript}}"""


def load(engine: Engine, session_id: str) -> list[dict]:
    with engine.connect() as c:
        row = c.execute(
            text("""
                SELECT messages FROM chat_sessions
                WHERE session_id = :id AND updated_at > now() - :expire
            """),
            {"id": session_id, "expire": EXPIRE_AFTER},
        ).first()
    return row[0] if row else []


def save(engine: Engine, session_id: str, messages: list[dict]) -> None:
    # ponytail: last write wins if one session sends two questions at once; add a version
    # column and retry if clients ever do that
    with engine.begin() as c:
        # every save prunes expired conversations, so no cron job. ponytail: a full scan of
        # chat_sessions; add an index on updated_at (a migration) past ~100k conversations
        c.execute(
            text("DELETE FROM chat_sessions WHERE updated_at <= now() - :expire"),
            {"expire": EXPIRE_AFTER},
        )
        c.execute(
            text("""
                INSERT INTO chat_sessions (session_id, messages) VALUES (:id, CAST(:m AS jsonb))
                ON CONFLICT (session_id)
                DO UPDATE SET messages = EXCLUDED.messages, updated_at = now()
            """),
            {"id": session_id, "m": json.dumps(messages)},
        )


def record_tool(messages: list[dict], name: str, arguments: dict, result: str) -> None:
    """Append one tool call and its result."""
    call = {"function": {"name": name, "arguments": arguments}}
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
    messages.append({"role": "tool", "tool_name": name, "content": result})


def transcript(messages: list[dict]) -> str:
    """Plain text of a conversation, tool calls included, for the summary prompt."""
    return "\n\n".join(
        f"{m['role']}: " + "\n".join(part["text"] for part in m["content"])
        for m in bedrock_messages(messages)
    )


def compact(messages: list[dict]) -> list[dict]:
    """Past COMPACT_AT messages, replace all but the last ~KEEP with a model-written summary.

    The cut moves back to a user message, so a kept turn never starts mid-way (a tool result
    without its call). An earlier summary is among the old messages, so it rolls forward.
    """
    if len(messages) <= COMPACT_AT:
        return messages
    cut = len(messages) - KEEP
    while cut > 0 and messages[cut]["role"] != "user":
        cut -= 1
    if cut == 0:
        return messages
    prompt = SUMMARY_PROMPT.format(transcript=transcript(messages[:cut]))
    summary = generate(prompt, 300, step="summary")
    note = {"role": "user", "content": f"(Summary of the earlier conversation) {summary}"}
    return [note, *messages[cut:]]
