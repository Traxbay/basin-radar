from ingest.regs import chunk, chunk_sections


def test_chunk_overlaps_and_covers_text_without_a_duplicate_tail():
    words = [f"w{i}" for i in range(1000)]
    parts = [p.split() for p in chunk(" ".join(words), size=500, overlap=80)]

    assert [len(p) for p in parts] == [500, 500, 160]
    assert parts[1][:80] == parts[0][-80:]  # 80-word overlap between neighbours
    assert parts[-1][-1] == "w999"  # nothing dropped at the end
    assert chunk(" ".join(words[:500]), size=500, overlap=80) == [" ".join(words[:500])]
    assert chunk("   ") == []


def test_chunk_sections_splits_on_code_headings_and_labels_continuations():
    long_body = " ".join(f"w{i}" for i in range(30))
    text = (
        "CHAPTER 38-08 preamble\n"
        "38-08-06.4. Flaring of gas restricted.\nGas may be flared for one year; see 38-08-04.\n"
        f"38-08-06.5. Long section.\n{long_body}"
    )
    parts = chunk_sections(text, size=20, overlap=5)

    assert parts[0] == "CHAPTER 38-08 preamble"
    assert parts[1].startswith("38-08-06.4. Flaring") and "one year" in parts[1]
    assert "38-08-06.5" not in parts[1]  # mid-line cross-reference did not split; next did
    assert parts[2].startswith("38-08-06.5. Long section.")
    assert parts[3].startswith("38-08-06.5. Long section. (cont.)")
    assert chunk_sections("no headings here") == ["no headings here"]
