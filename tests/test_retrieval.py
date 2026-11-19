"""Hybrid search on hand-made chunks (no model needed); everything is rolled back."""

from sqlalchemy import text

from api import retrieval
from api.main import engine
from ingest.ai import EMBED_DIM


def vec(i: int) -> str:
    """A unit vector along axis i: chunks on different axes are unrelated."""
    v = [0.0] * EMBED_DIM
    v[i] = 1.0
    return str(v)


def test_named_section_comes_first_and_section_numbers_match_whole():
    with engine.connect() as c, c.begin() as tx:
        doc = c.execute(
            text("INSERT INTO documents (source, title, sha256) "
                 "VALUES ('test', 'Test code', 'retrieval-test') RETURNING id")
        ).scalar()  # fmt: skip
        chunks = [
            (0, "99-99-99-60.2. Flaring exemption. Infeasible connections.", vec(0)),
            (1, "99-99-99-60. Natural gas utilization. Gas use rules.", vec(1)),
            (2, "99-99-99-61. Storage gas. Storage rules.", vec(2)),
        ]
        for ordinal, content, v in chunks:
            c.execute(
                text("INSERT INTO chunks (document_id, ordinal, content, embedding) "
                     "VALUES (:d, :o, :c, CAST(:v AS vector))"),
                {"d": doc, "o": ordinal, "c": content, "v": v},
            )  # fmt: skip

        # the question's vector points at the 60. chunk, but it names 60.2
        rows = retrieval.hybrid(c, "What does section 99-99-99-60.2 say?", vec(1), k=3)
        assert rows[0]["content"].startswith("99-99-99-60.2. ")

        named = retrieval.cited_sections(c, "Explain 99-99-99-60.", vec(1))
        assert [r["content"][:12] for r in named] == ["99-99-99-60."]
        tx.rollback()


def test_fuse_rewards_chunks_both_lists_agree_on():
    a, b, c = ({"id": i} for i in "abc")
    assert [r["id"] for r in retrieval.fuse([a, b], [b, c])][0] == "b"
