# ingest/producer.py
"""Ingesters publish raw documents to the event log; only workers write to the DB."""

import hashlib
import json
import os
from functools import cache

from kafka import KafkaProducer
from kafka.admin import KafkaAdminClient, NewTopic

RAW = "raw.documents"
ENRICHED = "enriched.documents"
DEAD = "raw.documents.dlq"  # messages that can never be processed (bad shape, not outages)


def bootstrap() -> str:
    return os.environ.get("KAFKA_BOOTSTRAP", "localhost:9092")


def ensure_topics() -> None:
    admin = KafkaAdminClient(bootstrap_servers=bootstrap())
    try:
        existing = set(admin.list_topics())
        missing = [t for t in (RAW, ENRICHED, DEAD) if t not in existing]
        if missing:
            admin.create_topics(
                [NewTopic(t, num_partitions=1, replication_factor=1) for t in missing]
            )
    finally:
        admin.close()


def encode_key(key: str | None) -> bytes | None:
    return key.encode() if key is not None else None  # kafka-python calls this for None too


@cache
def producer() -> KafkaProducer:
    """Created on first use, so importing this module never needs a running broker."""
    return KafkaProducer(
        bootstrap_servers=bootstrap(),
        key_serializer=encode_key,
        value_serializer=lambda v: json.dumps(v).encode(),
        acks="all",
        retries=5,
        linger_ms=50,
    )


def send(topic: str, value: dict, key: str | None = None) -> None:
    # .get() waits for the broker's ack: at-least-once, and failures raise here
    producer().send(topic, value, key=key).get(timeout=10)


def document(
    source: str, url: str | None, text: str, doc_type: str, title: str | None = None
) -> dict:
    """One raw.documents message; the sha256 of its text is its id."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    return {"source": source, "source_url": url, "doc_type": doc_type, "title": title,
            "text": text, "sha256": digest}  # fmt: skip


def publish(
    source: str, url: str | None, text: str, doc_type: str, title: str | None = None
) -> str:
    """Publish one raw document; returns its sha256 (also the message key)."""
    doc = document(source, url, text, doc_type, title)
    send(RAW, doc, key=doc["sha256"])
    return doc["sha256"]
