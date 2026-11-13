# workers/enrich.py
"""Consume raw.documents -> chunk, embed, store -> emit enriched.documents.

At-least-once: the offset is committed only after the document is stored (or dead-lettered),
and storing is idempotent on sha256, so redelivered messages are harmless.
"""

import json
import logging
import signal
import sys
import time

from kafka import KafkaConsumer
from kafka.serializer import Deserializer
from sqlalchemy import Engine, text

from ingest.db import engine_from_env
from ingest.producer import DEAD, ENRICHED, RAW, bootstrap, ensure_topics, send
from ingest.regs import chunk_sections, embed

log = logging.getLogger("enrich")

# a message with these will fail the same way every time: dead-letter it, don't retry
POISON = (KeyError, TypeError, ValueError)
MAX_BACKOFF_S = 60


def store(engine: Engine, doc: dict) -> tuple[int, bool]:
    """Insert document + embedded chunks. Returns (document_id, created)."""
    with engine.connect() as conn:
        existing = conn.execute(
            text("SELECT id FROM documents WHERE sha256 = :h"), {"h": doc["sha256"]}
        ).scalar()
    if existing is not None:
        return existing, False

    pieces = chunk_sections(doc["text"])
    if not pieces:
        raise ValueError("document has no text")
    vectors = embed(pieces)  # slow network call: done before opening the transaction

    with engine.begin() as conn:
        doc_id = conn.execute(
            text("""
            INSERT INTO documents (source, doc_type, title, source_url, raw_text, sha256)
            VALUES (:source, :doc_type, :title, :url, :body, :h)
            ON CONFLICT (sha256) DO NOTHING RETURNING id
        """),
            {
                "source": doc["source"],
                "doc_type": doc.get("doc_type"),
                "title": doc.get("title"),
                "url": doc.get("source_url"),
                "body": doc["text"],
                "h": doc["sha256"],
            },
        ).scalar()
        if doc_id is None:  # another worker stored it between our check and insert
            return conn.execute(
                text("SELECT id FROM documents WHERE sha256 = :h"), {"h": doc["sha256"]}
            ).scalar_one(), False
        conn.execute(
            text("""
            INSERT INTO chunks (document_id, ordinal, content, token_count, embedding)
            VALUES (:doc, :ord, :content, :tokens, CAST(:emb AS vector))
        """),
            [
                {
                    "doc": doc_id,
                    "ord": i,
                    "content": c,
                    "tokens": round(len(c.split()) * 1.3),
                    "emb": str(v),
                }
                for i, (c, v) in enumerate(zip(pieces, vectors, strict=True))
            ],
        )
    return doc_id, True


def handle(engine: Engine, doc: dict, sleep=time.sleep) -> str:
    """Process one message until it is stored or dead-lettered. Returns what happened."""
    attempt = 0
    while True:
        attempt += 1
        try:
            doc_id, created = store(engine, doc)
        except POISON as e:
            log.error("dead-lettering malformed message: %s: %s", type(e).__name__, e)
            send(DEAD, {"error": f"{type(e).__name__}: {e}", "message": doc})
            return "dead"
        except Exception:
            # outage (Ollama, DB): keep retrying this message; later ones wait behind it
            delay = min(2**attempt, MAX_BACKOFF_S)
            log.exception("enrichment failed (attempt %d), retrying in %ds", attempt, delay)
            sleep(delay)
            continue
        # sent on duplicates too: if we crashed after storing, the event still goes out
        send(
            ENRICHED,
            {
                "document_id": doc_id,
                "sha256": doc["sha256"],
                "source": doc["source"],
                "doc_type": doc.get("doc_type"),
                "new": created,
            },
            key=doc["sha256"],
        )
        return "stored" if created else "duplicate"


def parse(raw: bytes) -> dict | None:
    try:
        return json.loads(raw)
    except ValueError:
        return None  # store() then raises TypeError -> dead-lettered


class SafeJson(Deserializer):
    def deserialize(self, topic, headers, data):
        return parse(data)


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    engine = engine_from_env()
    ensure_topics()
    # ponytail: an outage longer than max_poll_interval (5 min) drops us from the group;
    # the commit then fails, the process exits, and the restart re-reads safely (idempotent).
    consumer = KafkaConsumer(
        RAW,
        bootstrap_servers=bootstrap(),
        group_id="enrichers",
        auto_offset_reset="earliest",
        enable_auto_commit=False,  # commit only after the message is fully handled
        value_deserializer=SafeJson(),
        max_poll_records=1,  # one message per commit
    )
    # docker stop sends SIGTERM: exit through `finally` so we leave the group now, instead of
    # the restart waiting ~30s for our session to expire. Uncommitted work is just redelivered.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log.info("waiting for messages on %s", RAW)
    try:
        for msg in consumer:
            status = handle(engine, msg.value)
            consumer.commit()
            log.info("offset %d: %s", msg.offset, status)
    finally:
        consumer.close()


if __name__ == "__main__":
    run()
