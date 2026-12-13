"""The Bedrock provider path, with a fake client: no AWS account or network needed."""

import io
import json

import pytest

from api import router
from ingest import ai, regs


class FakeBedrock:
    def __init__(self, dims: int = 1024):
        self.calls: list[dict] = []
        self.dims = dims

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        return {"output": {"message": {"content": [{"text": "  2 permits [1]. "}]}}}

    def invoke_model(self, **kwargs):
        self.calls.append(kwargs)
        return {"body": io.BytesIO(json.dumps({"embedding": [0.1] * self.dims}).encode())}


@pytest.fixture
def bedrock(monkeypatch):
    fake = FakeBedrock()
    monkeypatch.setattr(ai, "PROVIDER", "bedrock")
    monkeypatch.setattr(ai, "EMBED_DIM", 1024)
    monkeypatch.setattr(ai, "bedrock", lambda: fake)
    return fake


def test_generate_uses_converse_with_explicit_max_tokens(bedrock):
    assert router.generate("question", max_tokens=5) == "2 permits [1]."
    call = bedrock.calls[0]
    assert call["modelId"] == ai.BEDROCK_MODEL
    # unset maxTokens makes Bedrock reserve the model maximum against the quota
    assert call["inferenceConfig"] == {"maxTokens": 5, "temperature": 0}
    assert call["system"] == [{"text": router.SYSTEM_PROMPT}]  # sent fresh, outside messages


def test_embed_uses_titan_without_nomic_prefixes(bedrock):
    vectors = regs.embed(["gas capture"], prefix="search_query: ")
    assert len(vectors) == 1 and len(vectors[0]) == 1024
    body = json.loads(bedrock.calls[0]["body"])
    assert body == {"inputText": "gas capture", "dimensions": 1024, "normalize": True}


def test_embed_rejects_vectors_of_the_wrong_size(bedrock):
    bedrock.dims = 768  # e.g. a model change that no longer matches vector(1024)
    with pytest.raises(RuntimeError, match="1024-dimensional"):
        regs.embed(["gas capture"])
