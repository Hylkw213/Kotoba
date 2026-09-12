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

SAMPLES = ["outline.pdf", "paper.pdf", "scanned.pdf", "book.pdf"]


def _run_sample(name: str):
    pdf_path = SAMPLES_DIR / name
    opts = PipelineOptions()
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
