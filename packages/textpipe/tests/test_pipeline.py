"""Unit tests for pipeline.py's title-guessing fallback.

``_guess_title`` prefers the PDF's own ``/Title`` metadata; when that's
empty (samples/paper.pdf has none) it falls back to the first
title/section-header box that looks like a real heading rather than
running-header noise. See the docstring on ``_first_heading_title`` /
``_looks_like_title`` for the exact rule. When neither exists, it falls
back to whatever ``fallback_title`` the caller passed in (empty string by
default) -- NEVER to the on-disk pdf path's own stem, since the API always
runs this against the stored copy `data/docs/<id>/source.pdf` (see
CLAUDE.md's "Documents get the title 'source'" bug writeup).
"""

from __future__ import annotations

from pathlib import Path

from textpipe import pipeline
from textpipe.extract import Box, Line, Page, RawDocument
from textpipe.types import PipelineOptions

from .conftest import run_sample, sample_group


def _box(boxclass: str, text: str, role: str = "speak") -> Box:
    b = Box(index=0, boxclass=boxclass, bbox=(0, 0, 0, 0), max_fontsize=None, header_level=0)
    b.lines = [Line(text=text, bbox=(0, 0, 0, 0))]
    b.role = role
    return b


def _raw(boxes: list[Box], metadata: dict | None = None) -> RawDocument:
    page = Page(page_number=0, width=612, height=792, boxes=boxes)
    return RawDocument(page_count=1, pages=[page], toc=[], metadata=metadata or {})


def test_guess_title_prefers_metadata():
    raw = _raw([_box("title", "Some Heading")], metadata={"title": "Real Title"})
    assert pipeline._guess_title(raw, "irrelevant fallback") == "Real Title"


def test_guess_title_falls_back_to_first_heading_box():
    raw = _raw(
        [
            _box("text", "some body text, not a heading"),
            _box("section-header", "Attention Is All You Need"),
            _box("text", "Ashish Vaswani ... avaswani@google.com"),
        ],
        metadata={"title": ""},
    )
    assert pipeline._guess_title(raw, "fallback") == "Attention Is All You Need"


def test_guess_title_skips_dropped_and_all_caps_boxes():
    raw = _raw(
        [
            _box("title", "RUNNING HEADER BANNER", role="drop"),
            _box("section-header", "SHOUTY ALL CAPS HEADING"),
            _box("section-header", "A Real Title"),
        ],
        metadata={"title": ""},
    )
    assert pipeline._guess_title(raw, "fallback") == "A Real Title"


def test_guess_title_skips_pieces_of_cover_lettering():
    raw = _raw([_box("section-header", "ST"), _box("section-header", "BA")])
    assert pipeline._guess_title(raw, "100 Baggers") == "100 Baggers"


def test_looks_like_title():
    for text in ("DNA and RNA", "坊っちゃん", "1984", "iPhone", "Attention Is All You Need"):
        assert pipeline._looks_like_title(text), text
    for text in ("ST", "S", "RUNNING HEADER", "JOEL GREENBLATT v ANDREW TOBIAS", ""):
        assert not pipeline._looks_like_title(text), text


def test_guess_title_reads_only_the_first_page_of_a_pdf():
    raw = _raw([_box("section-header", "BAGGERS")])
    raw.pages.append(Page(page_number=1, width=612, height=792, boxes=[_box("section-header", "Laissez Faire Books")]))
    assert pipeline._guess_title(raw, "100 Baggers") == "100 Baggers"
    raw.metadata["format"] = "epub"  # its "pages" are files: the first may be only the cover
    assert pipeline._guess_title(raw, "100 Baggers") == "Laissez Faire Books"


def test_guess_title_falls_back_to_explicit_fallback_title_when_no_heading():
    raw = _raw([_box("text", "just body text")], metadata={"title": ""})
    assert pipeline._guess_title(raw, "my-document") == "my-document"


def test_guess_title_returns_empty_string_when_no_fallback_given():
    """No metadata, no heading, and no explicit fallback_title -> empty
    string, NOT the on-disk pdf path's stem (that's the bug: the API
    always runs this against a stored `source.pdf` copy, so a stem
    fallback derived from `pdf_path` would always be the literal string
    "source"). `resolve_title` (apps/api) then keeps whatever title is
    already stored rather than overwriting it with this empty string."""
    raw = _raw([_box("text", "just body text")], metadata={"title": ""})
    assert pipeline._guess_title(raw) == ""
    assert pipeline._guess_title(raw, "") == ""


@sample_group("paper.pdf")
def test_paper_pdf_title_comes_from_first_heading_box():
    """paper.pdf's PDF metadata carries no title at all; the fallback should
    land on the actual paper title, not any filename-derived stem (the pdf
    is opened here via its real samples/ path, but _guess_title must not
    rely on that path at all -- see the empty-fallback test above)."""
    document_text, _ = run_sample("paper.pdf")
    assert document_text.title == (
        "Knowledge-Infused LLM-Powered Conversational Health Agent: A Case Study for Diabetes Patients"
    )


def test_assign_chapters_does_not_stall_on_a_seed_whose_box_was_passed():
    """A seed whose ``box_ref`` sits *before* the previous seed's box (or
    was stitched away) must be skipped over in document order, not waited
    on forever -- otherwise every later block inherits the current chapter."""
    from textpipe.structure import ChapterSeed

    def d(page: int, bi: int) -> pipeline.DraftBlock:
        return pipeline.DraftBlock(kind="text", page=page, skippable=False, text="x", box_ref=(page, bi))

    drafts = [d(0, 0), d(1, 0), d(1, 1), d(1, 2), d(2, 0), d(3, 0)]
    seeds = [
        ChapterSeed(title="A", level=1, start_page=1, box_ref=(1, 2)),  # out of order
        ChapterSeed(title="B", level=1, start_page=1, box_ref=(1, 0)),
        ChapterSeed(title="C", level=1, start_page=2, box_ref=(2, 0)),
        ChapterSeed(title="D", level=1, start_page=3, box_ref=(3, 0)),
    ]
    pipeline._assign_chapters(drafts, seeds)
    assert [x.chapter_index for x in drafts] == [-1, -1, -1, 1, 2, 3]


def test_stitch_cross_page_chains_across_several_breaks():
    def draft(page, text):
        return pipeline.DraftBlock(kind="text", page=page, skippable=False, text=text, box_ref=(page, 0))

    out = pipeline._stitch_cross_page(
        [draft(0, "a sentence that runs on"), draft(1, "and on through"), draft(2, "the third page.")]
    )
    assert [d.text for d in out] == ["a sentence that runs on and on through the third page."]


def test_a_language_the_user_set_goes_for_every_chunk():
    """Also over a chapter's own detected language; what was detected stays
    in the document."""
    source = Path(__file__).resolve().parents[3] / "samples" / "outline.epub"
    doc, _ = pipeline.run(source)
    fixed, chunks = pipeline.run(source, PipelineOptions(language="nl"))
    assert {c.language for c in chunks} == {"nl"}
    assert fixed.language == doc.language
    assert [ch.language for ch in fixed.chapters] == [ch.language for ch in doc.chapters]
