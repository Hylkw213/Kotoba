"""Golden-file tests: run the full pipeline on each committed sample PDF and
structurally compare text.json/chunks.json against stored golden fixtures.

Run with ``--update-golden`` to (re)write the golden fixtures after a
deliberate, reviewed change to the pipeline's output.
"""

from __future__ import annotations

import json

import pytest

from textpipe import pipeline
from textpipe.types import PipelineOptions

from .conftest import GOLDEN_DIR, SAMPLES_DIR

SAMPLES = [
    "outline.pdf",
    "paper.pdf",
    "scanned.pdf",
    "book.pdf",
    "outline.epub",
    "outline-plain.epub",
    "outline-calibre.epub",
    "outline-images.epub",
]


def _run_sample(name: str):
    pdf_path = SAMPLES_DIR / name
    opts = PipelineOptions()
    # No assets_dir: image bytes are never written to disk here, but
    # every "image" block still gets its `image_path` set (see
    # pipeline._finalize_images) -- image DETECTION is exercised by this
    # golden run regardless; only the "does it actually reach disk" half
    # needs a real assets_dir, which apps/api always supplies (see
    # test_extraction.py-equivalent coverage on the API side).
    document_text, chunks = pipeline.run(pdf_path, opts)
    return document_text, chunks


def _project_text(document_text) -> dict:
    """A structural projection: stable across incidental id renumbering,
    but sensitive to anything that actually matters (chapter titles/order,
    block kinds/text/page, sentence counts)."""
    return {
        "title": document_text.title,
        "page_count": document_text.page_count,
        "chapters": [
            {"title": c.title, "level": c.level, "start_page": c.start_page, "n_blocks": len(c.block_ids)}
            for c in document_text.chapters
        ],
        "blocks": [
            {
                "chapter_title": next(
                    c.title for c in document_text.chapters if c.id == b.chapter_id
                ),
                "kind": b.kind,
                "page": b.page,
                "skippable": b.skippable,
                "text": b.text,
                "n_sentences": len(b.sentences),
            }
            for b in document_text.blocks
        ],
    }


def _project_chunks(chunks) -> list[dict]:
    return [
        {
            "chapter_id": c.chapter_id,
            "block_id": c.block_id,
            "text": c.text,
            "normalized_text": c.normalized_text,
            "gap_before_ms": c.gap_before_ms,
            "is_heading": c.is_heading,
        }
        for c in chunks
    ]


@pytest.mark.parametrize("sample", SAMPLES)
def test_golden(sample, update_golden):
    document_text, chunks = _run_sample(sample)
    projected_text = _project_text(document_text)
    projected_chunks = _project_chunks(chunks)

    golden_dir = GOLDEN_DIR / sample
    text_path = golden_dir / "text.json"
    chunks_path = golden_dir / "chunks.json"

    if update_golden:
        golden_dir.mkdir(parents=True, exist_ok=True)
        text_path.write_text(json.dumps(projected_text, indent=2, ensure_ascii=False))
        chunks_path.write_text(json.dumps(projected_chunks, indent=2, ensure_ascii=False))
        pytest.skip(f"golden fixtures updated for {sample}")

    assert text_path.exists(), f"missing golden fixture {text_path}; run with --update-golden"
    assert chunks_path.exists(), f"missing golden fixture {chunks_path}; run with --update-golden"

    expected_text = json.loads(text_path.read_text())
    expected_chunks = json.loads(chunks_path.read_text())

    assert projected_text == expected_text
    assert projected_chunks == expected_chunks


@pytest.mark.parametrize("sample", SAMPLES)
def test_golden_invariants(sample):
    """Structural invariants that must hold regardless of the exact golden
    snapshot (guards against silent regressions even before golden review)."""
    document_text, chunks = _run_sample(sample)

    assert document_text.page_count > 0
    assert len(document_text.chapters) >= 1
    assert len(document_text.blocks) >= 1

    block_ids = {b.id for b in document_text.blocks}
    chapter_ids = {c.id for c in document_text.chapters}
    for b in document_text.blocks:
        assert b.chapter_id in chapter_ids
        # An "image" block carries no spoken text at all (see
        # types.BoxKind's "image" docstring) -- char_start == char_end for
        # it is expected, not a bug.
        if b.kind == "image":
            assert b.char_start == b.char_end
            assert b.text == ""
        else:
            assert b.char_start < b.char_end
        for s in b.sentences:
            assert b.char_start <= s.char_start < s.char_end <= b.char_end

    seen_ids = set()
    for i, c in enumerate(chunks):
        assert c.index == i
        assert c.id not in seen_ids
        seen_ids.add(c.id)
        assert c.block_id in block_ids
        assert c.char_start < c.char_end
        assert len(c.text) > 0
        assert len(c.normalized_text) > 0

    if chunks:
        assert chunks[0].gap_before_ms == 0

    # no un-stripped bracket citations or bare http(s) urls should survive
    # into chunk text for our citation-heavy sample
    if sample == "paper.pdf":
        joined = " ".join(c.text for c in chunks)
        import re

        assert not re.search(r"\[\d+\]", joined)
        assert "https://" not in joined


def test_book_chapters_exclude_misdetected_letter_lines():
    """Regression test: book.pdf has no PDF outline, so its chapters come
    from ``structure.from_heading_boxes``, which trusts pymupdf4llm's
    boxclass classification. pymupdf4llm used to misclassify two short,
    isolated lines from an in-text letter -- its salutation/sign-off,
    quoted in the body ("“Your friend," / "“H.J.") -- as
    section-headers, splitting one real chapter ("Dr. Lanyon's Narrative")
    into three bogus ones. Assert those two never come back as chapter
    titles, and that all 11 real chapters (10 numbered + the title page)
    are still detected."""
    document_text, _ = _run_sample("book.pdf")
    titles = [c.title for c in document_text.chapters]

    assert "“Your friend," not in titles
    assert "“H.J." not in titles

    assert titles == [
        "The Strange Case of Dr. Jekyll and Mr. Hyde",
        "Chapter: Story Of The Door",
        "Chapter: Search For Mr. Hyde",
        "Chapter: Dr. Jekyll Was Quite At Ease",
        "Chapter: The Carew Murder Case",
        "Chapter: Incident Of The Letter",
        "Chapter: Incident Of Dr. Lanyon",
        "Chapter: Incident At The Window",
        "Chapter: The Last Night",
        "Chapter: Dr. Lanyon’S Narrative",
        "Chapter: Henry Jekyll’S Full Statement Of The Case",
    ]
