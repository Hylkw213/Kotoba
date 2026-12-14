from textpipe.chunk import chunk_block, split_long_text
from textpipe.types import Block, PipelineOptions, Sentence


def _make_block(block_id: str, chapter_id: str, kind: str, sentences_text: list[str], base_offset: int = 0) -> tuple[Block, str]:
    """Build a Block + the slice of "document text" it corresponds to, with
    sentence offsets already shifted by base_offset (mimicking pipeline.py)."""
    text = " ".join(sentences_text)
    block = Block(
        id=block_id,
        chapter_id=chapter_id,
        kind=kind,
        page=0,
        skippable=False,
        text=text,
        char_start=base_offset,
        char_end=base_offset + len(text),
        sentences=[],
    )
    pos = 0
    for i, s in enumerate(sentences_text):
        start = text.index(s, pos)
        end = start + len(s)
        block.sentences.append(
            Sentence(id=f"{block_id}:s{i}", block_id=block_id, char_start=base_offset + start, char_end=base_offset + end)
        )
        pos = end
    return block, text


def test_chunk_respects_max_chars():
    sentences_text = [f"This is sentence number {i} in the paragraph." for i in range(20)]
    block, _ = _make_block("b0", "ch0", "text", sentences_text)
    document_text = "\n\n".join([block.text])  # matches char_start=0 offset used above
    opts = PipelineOptions(max_chunk_chars=100, min_chunk_chars=30)
    chunks = chunk_block(document_text, block, opts)
    assert chunks
    for c in chunks:
        # single unsplit sentences may exceed max slightly (up to 350) but
        # none of our sentences here individually exceed 100, so every
        # packed chunk must respect the ceiling.
        assert len(c.text) <= 100


def test_chunk_never_crosses_block_boundary():
    sentences_text = ["Short one.", "Short two.", "Short three."]
    block, text = _make_block("b0", "ch0", "text", sentences_text)
    opts = PipelineOptions(max_chunk_chars=300, min_chunk_chars=60)
    chunks = chunk_block(text, block, opts)
    for c in chunks:
        assert c.block_id == "b0"
        assert c.char_start >= block.char_start
        assert c.char_end <= block.char_end


def test_chunk_packs_short_sentences_to_reach_min():
    sentences_text = ["Hi.", "Ok.", "Yes.", "No.", "Sure thing then."]
    block, text = _make_block("b0", "ch0", "text", sentences_text)
    opts = PipelineOptions(max_chunk_chars=300, min_chunk_chars=20)
    chunks = chunk_block(text, block, opts)
    # short sentences should have been packed together rather than each
    # becoming its own tiny chunk
    assert len(chunks) < len(sentences_text)


def test_chunk_gap_before_ms_heading_vs_paragraph():
    heading_block, heading_text = _make_block("b0", "ch0", "title", ["Chapter One"])
    opts = PipelineOptions()
    heading_chunks = chunk_block(heading_text, heading_block, opts)
    assert heading_chunks[0].gap_before_ms == 1000
    assert heading_chunks[0].is_heading is True

    para_block, para_text = _make_block("b1", "ch0", "text", ["A normal paragraph starts here."])
    para_chunks = chunk_block(para_text, para_block, opts)
    assert para_chunks[0].gap_before_ms == 400
    assert para_chunks[0].is_heading is False


def test_chunk_mid_paragraph_chunks_have_zero_gap():
    sentences_text = [f"Sentence {i} adds more content to force a split point here." for i in range(10)]
    block, text = _make_block("b0", "ch0", "text", sentences_text)
    opts = PipelineOptions(max_chunk_chars=80, min_chunk_chars=20)
    chunks = chunk_block(text, block, opts)
    assert len(chunks) > 1
    for c in chunks[1:]:
        assert c.gap_before_ms == 0


def test_text_hash_matches_normalized_text():
    import hashlib

    block, text = _make_block("b0", "ch0", "text", ["It happened in 1999."])
    chunks = chunk_block(text, block, PipelineOptions())
    c = chunks[0]
    assert c.text_hash == hashlib.sha256(c.normalized_text.encode("utf-8")).hexdigest()


def test_split_long_text_tiles_fully():
    text = "word " * 100  # 500 chars, well over 350
    ranges = split_long_text(text, max_len=350)
    assert ranges[0][0] == 0
    assert ranges[-1][1] == len(text)
    for a, b in ranges:
        assert b - a <= 350
    # contiguous, no gaps/overlaps
    for (a1, b1), (a2, b2) in zip(ranges, ranges[1:]):
        assert b1 == a2


def test_oversized_sentence_gets_split_across_chunks_with_shared_sentence_id():
    long_sentence = (
        "This is an extremely long sentence that goes on and on; it just keeps "
        "adding clauses and ideas, which makes it very hard to speak in one "
        "breath, and eventually it must be split into more than one piece "
        "because it is far longer than the three hundred and fifty character "
        "budget that the chunker enforces for any single unsplit sentence, "
        "no matter how it is phrased or punctuated in the end."
    )
    assert len(long_sentence) > 350
    block, text = _make_block("b0", "ch0", "text", [long_sentence])
    opts = PipelineOptions(max_chunk_chars=300, min_chunk_chars=60)
    chunks = chunk_block(text, block, opts)
    assert len(chunks) >= 2
    sentence_ids = {sid for c in chunks for sid in c.sentence_ids}
    assert sentence_ids == {"b0:s0"}
    for c in chunks:
        assert "b0:s0" in c.sentence_ids


def test_normalized_length_respects_budget():
    """Chunks are budgeted by NORMALIZED length: number/abbreviation expansion
    must not push a chunk past the engine's max_chars (regression: Kokoro 400s)."""
    from textpipe.chunk import chunk_block
    from textpipe.normalize import normalize
    from textpipe.types import Block, PipelineOptions, Sentence

    text = (
        "In the year 1999, Dr. Alvarez began cataloguing the old manuscripts left "
        "behind in the library's northern annex. It was, e.g., a task nobody else "
        "wanted, costing $12,345.67 and 15% of the annual budget by the 3rd of "
        "September, 2011, according to Mr. Grant and Mrs. St. Clair."
    )
    sentences, pos = [], 0
    for i, part in enumerate(text.split(". ")):
        frag = part if part.endswith(".") else part + "."
        start = text.index(part, pos)
        sentences.append(Sentence(id=f"s{i}", block_id="b1", char_start=start, char_end=start + len(frag)))
        pos = start + len(part)
    block = Block(
        id="b1", chapter_id="c1", kind="text", page=0, skippable=False,
        text=text, char_start=0, char_end=len(text), sentences=sentences,
    )
    opts = PipelineOptions(max_chunk_chars=300)
    chunks = chunk_block(text, block, opts)
    assert chunks
    for c in chunks:
        assert len(c.normalized_text) <= opts.max_chunk_chars, (
            f"normalized chunk is {len(c.normalized_text)} chars "
            f"(> {opts.max_chunk_chars}): {c.normalized_text!r}"
        )
        assert len(normalize(c.text).text) == len(c.normalized_text)


# ---- long-sentence splitting (balanced, phrase-aware) ----

_LONG = (
    "Some critics argue that the cultural prominence of violence in modern fiction is "
    "functioning as a form of societal therapy – perhaps to compensate for the bloodless "
    "comfort of Western life or for the blood-spattered guilt of the Western past and a great "
    "many other things that observers of every persuasion have pointed to over the decades "
    "with varying degrees of confidence in their own conclusions about it all."
)


def _frags(text, max_len):
    return [text[s:e].strip() for s, e in split_long_text(text, max_len)]


def _long_block(text):
    block = Block(
        id="b1", chapter_id="c", kind="text", page=0, skippable=False, text=text,
        char_start=0, char_end=len(text),
        sentences=[Sentence(id="s1", block_id="b1", char_start=0, char_end=len(text))],
    )
    return block


def test_en_dash_is_a_cut_point():
    text = ("alpha beta gamma delta epsilon " * 4).strip() + " – " + ("zeta eta theta iota kappa " * 4).strip()
    frags = _frags(text, len(text) - 20)
    assert len(frags) == 2
    assert frags[0].endswith("–")


def test_spaced_hyphen_is_a_cut_point():
    text = ("alpha beta gamma delta epsilon " * 4).strip() + " - " + ("zeta eta theta iota kappa " * 4).strip()
    frags = _frags(text, len(text) - 20)
    assert len(frags) == 2
    assert frags[0].endswith("-")


def test_no_orphan_fragment_for_436_char_sentence():
    text = _LONG + "..."  # ~436 chars
    block = _long_block(text)
    chunks = chunk_block(text, block, PipelineOptions())
    assert len(chunks) == 2
    assert all(c.sentence_ids == ["s1"] for c in chunks)
    assert all(len(c.text) >= 80 for c in chunks)
    assert all(len(c.normalized_text) <= 300 for c in chunks)


def test_no_dangling_function_word_at_cut():
    # no punctuation anywhere: the midpoint lands right after "for"
    words = ("word " * 20 + "for the " + "word " * 20).split()
    for pad in range(0, 6):
        text = " ".join(["pad"] * pad + words)
        for frag in _frags(text, len(text) // 2 + 10)[:-1]:
            assert frag.split()[-1] not in {"for", "the", "a", "an", "of", "to", "in", "on", "with", "and", "or", "but", "at", "by", "from", "as", "that"}


def test_conjunction_cut_is_before_the_conjunction():
    text = ("one two three four five six seven eight nine ten " * 3).strip() + ", and " + ("a1 b2 c3 d4 e5 f6 g7 h8 " * 4).strip()
    frags = _frags(text, len(text) - 20)
    assert frags[0].endswith(",")
    assert frags[1].startswith("and ")


def test_fuzz_fragments_tile_and_fit():
    import random

    rng = random.Random(1234)
    vocab = ["the", "of", "for", "cat", "walked", "slowly", "–", ";", "and", "but", "a", "extraordinarily", "x"]
    for _ in range(300):
        n = rng.randint(30, 400)
        parts = []
        for _ in range(n):
            w = rng.choice(vocab)
            if rng.random() < 0.08:
                w += ","
            if rng.random() < 0.02:
                w += "..."
            parts.append(w)
        text = " ".join(parts)
        max_len = rng.randint(60, 300)
        ranges = split_long_text(text, max_len)
        assert ranges[0][0] == 0 and ranges[-1][1] == len(text)
        for (s1, e1), (s2, _) in zip(ranges, ranges[1:]):
            assert e1 == s2
        assert all(e - s <= max_len for s, e in ranges)
        assert "".join(text[s:e] for s, e in ranges) == text
        assert "".join(_frags(text, max_len)).replace(" ", "") == text.replace(" ", "")


def test_one_huge_sentence_splits_in_linear_time():
    """A sentence splitter that returns one giant sentence used to make
    `split_long_text` recurse once per piece (quadratic, and a
    RecursionError from ~170k characters): docs/chaos-findings-2026-12-14.md
    F-8."""
    import time

    for unit in ("word ", "$5 ", "Dr. "):
        text = unit * (300_000 // len(unit))
        t0 = time.monotonic()
        ranges = split_long_text(text, max_len=350)
        assert time.monotonic() - t0 < 5.0, unit
        assert ranges[0][0] == 0 and ranges[-1][1] == len(text)
        assert all(a[1] == b[0] for a, b in zip(ranges, ranges[1:]))
        assert all(0 < e - s <= 350 for s, e in ranges)
