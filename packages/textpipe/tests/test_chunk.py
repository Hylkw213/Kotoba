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
