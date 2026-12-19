# ingest/ai.py
"""Which AI serves the radar: local Ollama (default) or Amazon Bedrock (the cloud deployment).

AI_PROVIDER=bedrock switches both answer generation and embeddings. The embedding size
follows the provider, and must match the database column chunks.embedding:
ollama/nomic-embed-text -> vector(768), bedrock/titan-embed-text-v2 -> vector(1024).
"""

import os
from functools import cache

from dotenv import load_dotenv

load_dotenv()
PROVIDER = os.environ.get("AI_PROVIDER", "ollama").lower()
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
# Qwen3 32B and Titan V2 run in-Region in eu-north-1 (no cross-Region inference profile).
# Chosen by a bake-off on the radar's own SQL and answer prompts; Nova Lite also passed.
BEDROCK_MODEL = os.environ.get("BEDROCK_MODEL", "qwen.qwen3-32b-v1:0")
BEDROCK_EMBED_MODEL = os.environ.get("BEDROCK_EMBED_MODEL", "amazon.titan-embed-text-v2:0")
EMBED_DIM = 1024 if PROVIDER == "bedrock" else 768


@cache
def bedrock():
    """bedrock-runtime client; imported lazily so local Ollama use never needs boto3."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "bedrock-runtime",
        region_name=os.environ.get("AWS_REGION", "eu-north-1"),
        config=Config(retries={"max_attempts": 5, "mode": "adaptive"}, read_timeout=60),
    )
