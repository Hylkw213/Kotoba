from textpipe.extract import Box, Line, Page, RawDocument
from textpipe.structure import (
    detect_chapters,
    from_font_clustering,
    from_heading_boxes,
    from_toc,
    looks_like_chapter_heading,
)


def _line(text: str, size: float = 11.0) -> Line:
    return Line(text=text, bbox=(0, 0, 100, 10), spans=[], max_size=size)


def _box(boxclass: str, text: str, index: int = 0, max_fontsize=None, header_level=0, role="speak") -> Box:
    b = Box(
        index=index,
        boxclass=boxclass,
        bbox=(0, 0, 100, 10),
        max_fontsize=max_fontsize,
        header_level=header_level,
        lines=[_line(text, max_fontsize or 11.0)],
    )
    b.role = role
    return b


def test_from_toc_uses_pdf_outline():
    raw = RawDocument(
        page_count=3,
        pages=[Page(page_number=i, width=600, height=800, boxes=[]) for i in range(3)],
        toc=[(1, "Chapter One", 1), (1, "Chapter Two", 2)],
        metadata={},
    )
    seeds = from_toc(raw)
    assert [s.title for s in seeds] == ["Chapter One", "Chapter Two"]
    assert [s.start_page for s in seeds] == [0, 1]

    # detect_chapters should prefer TOC over anything else
    all_seeds = detect_chapters(raw)
    assert all_seeds == seeds


def test_from_heading_boxes_fallback():
    p0 = Page(
        page_number=0,
        width=600,
        height=800,
        boxes=[
            _box("section-header", "Introduction", header_level=1),
            _box("text", "Body text goes here.", index=1),
        ],
    )
    p1 = Page(
        page_number=1,
        width=600,
        height=800,
        boxes=[_box("section-header", "Conclusion", header_level=1)],
    )
    raw = RawDocument(page_count=2, pages=[p0, p1], toc=[], metadata={})
    seeds = from_heading_boxes(raw)
    assert [s.title for s in seeds] == ["Introduction", "Conclusion"]
    assert seeds[0].box_ref == (0, 0)
    assert seeds[1].box_ref == (1, 0)

    # detect_chapters falls back to this tier since there's no TOC
    assert detect_chapters(raw) == seeds


def test_from_heading_boxes_ignores_dropped_boxes():
    p0 = Page(
        page_number=0,
        width=600,
        height=800,
        boxes=[_box("section-header", "Should be ignored", role="drop")],
    )
    raw = RawDocument(page_count=1, pages=[p0], toc=[], metadata={})
    assert from_heading_boxes(raw) == []


def test_font_clustering_fallback():
    p0 = Page(
        page_number=0,
        width=600,
        height=800,
        boxes=[
            _box("text", "Chapter One", max_fontsize=20.0, index=0),
            _box("text", "Regular body paragraph text at normal size.", max_fontsize=11.0, index=1),
            _box("text", "Regular body paragraph text at normal size.", max_fontsize=11.0, index=2),
            _box("text", "Regular body paragraph text at normal size.", max_fontsize=11.0, index=3),
        ],
    )
    raw = RawDocument(page_count=1, pages=[p0], toc=[], metadata={})
    # no TOC, no title/section-header boxes -> should fall to font clustering
    seeds = detect_chapters(raw)
    assert len(seeds) == 1
    assert seeds[0].title == "Chapter One"

    direct = from_font_clustering(raw)
    assert len(direct) == 1


def test_detect_chapters_empty_when_nothing_found():
    p0 = Page(
        page_number=0,
        width=600,
        height=800,
        boxes=[_box("text", "Just a plain paragraph with nothing special about it.", max_fontsize=11.0)],
    )
    raw = RawDocument(page_count=1, pages=[p0], toc=[], metadata={})
    assert detect_chapters(raw) == []


def test_from_heading_boxes_rejects_quoted_letter_sign_off():
    """Regression test for book.pdf: pymupdf4llm classified a letter's
    quoted sign-off ("“Your friend," / "“H.J.") as section-header boxes at
    the same font size as body text, which used to split a real chapter
    into three bogus ones. A candidate heading that opens with a quotation
    mark, or one with font-size/weight info indistinguishable from body
    text, must be rejected -- even though the layout classification itself calls
    it a section-header."""
    p0 = Page(
        page_number=0,
        width=600,
        height=800,
        boxes=[
            _box("section-header", "Chapter: Dr. Lanyon’s Narrative", max_fontsize=16.0, header_level=1),
            _box("text", "Body paragraph one, plain prose at the normal size.", index=1, max_fontsize=11.0),
            _box("text", "Body paragraph two, plain prose at the normal size.", index=2, max_fontsize=11.0),
            # The quoted sign-off lines: same font size as body text, not
            # bold, but pymupdf4llm still classified them as section-header.
            _box("section-header", "“Your friend,", index=3, max_fontsize=11.0, header_level=2),
            _box("section-header", "“H.J.", index=4, max_fontsize=11.0, header_level=2),
            _box("text", "Body paragraph three, plain prose at the normal size.", index=5, max_fontsize=11.0),
        ],
    )
    raw = RawDocument(page_count=1, pages=[p0], toc=[], metadata={})

    seeds = from_heading_boxes(raw)

    assert [s.title for s in seeds] == ["Chapter: Dr. Lanyon’s Narrative"]


def test_looks_like_chapter_heading():
    assert looks_like_chapter_heading("Chapter 1")
    assert looks_like_chapter_heading("chapter one")
    assert looks_like_chapter_heading("Part IV")
    assert not looks_like_chapter_heading("This is just a sentence.")


def test_from_toc_box_ref_lookahead_keeps_document_order():
    """Regression: a front-matter TOC entry with no literal heading on its
    own page (a Dedication page that just reads "For Arda") must NOT
    latch onto its own line in the book's printed Contents on the next
    page, since that box sits *behind* the "Contents" heading -- the
    out-of-order box_ref used to stall ``pipeline._assign_chapters`` and
    file the whole rest of the book under "Dedication"."""
    ded = Page(page_number=0, width=600, height=800, boxes=[_box("text", "For Arda and Asu")])
    contents = Page(
        page_number=1,
        width=600,
        height=800,
        boxes=[
            _box("section-header", "CONTENTS", header_level=1),
            _box("text", "Cover", index=1),
            _box("text", "Dedication", index=2),
            _box("text", "Preface", index=3),
        ],
    )
    preface = Page(page_number=2, width=600, height=800, boxes=[_box("section-header", "PREFACE", header_level=1)])
    raw = RawDocument(
        page_count=3,
        pages=[ded, contents, preface],
        toc=[(1, "Dedication", 1), (1, "Contents", 2), (1, "Preface", 3)],
        metadata={},
    )
    seeds = from_toc(raw)
    assert [s.box_ref for s in seeds] == [None, (1, 0), (2, 0)]


def test_from_toc_box_ref_lookahead_still_used_when_in_order():
    """The +1 page lookahead (PDF outline off-by-one) keeps working when
    the next-page box does come before the following seed's box."""
    p0 = Page(page_number=0, width=600, height=800, boxes=[_box("text", "front matter")])
    p1 = Page(
        page_number=1,
        width=600,
        height=800,
        boxes=[
            _box("section-header", "Introduction", header_level=1),
            _box("text", "body", index=1),
            _box("section-header", "Methods", header_level=1, index=2),
        ],
    )
    raw = RawDocument(
        page_count=2,
        pages=[p0, p1],
        toc=[(1, "Introduction", 1), (1, "Methods", 2)],
        metadata={},
    )
    seeds = from_toc(raw)
    assert [s.box_ref for s in seeds] == [(1, 0), (1, 2)]


def test_heading_title_drops_superscript_markers():
    """A footnote marker on a heading is wrapped in superscript sentinels
    by extraction; it must not reach the chapter title (it showed as
    private-use glyphs: "XIII.\\ue000[~ 2]\\ue001")."""
    from textpipe.extract import SUPERSCRIPT_END, SUPERSCRIPT_START

    raw = RawDocument(
        page_count=1,
        pages=[
            Page(
                page_number=0,
                width=600,
                height=800,
                boxes=[_box("section-header", f"XIII.{SUPERSCRIPT_START}[~ 2]{SUPERSCRIPT_END}", max_fontsize=16, header_level=1)],
            )
        ],
        toc=[],
        metadata={},
    )
    assert [s.title for s in from_heading_boxes(raw)] == ["XIII."]


def test_wrapped_titles_are_on_one_line():
    box = _box("section-header", "Specialization for Dynamic\nLanguages", max_fontsize=16, header_level=1)
    page = Page(page_number=0, width=600, height=800, boxes=[box])
    toc = [(1, "The boy\n        who  lived", 1), (1, "\u7b2c\u4e00\u7ae0 \u660e\n  \u767d", 1)]
    raw = RawDocument(page_count=1, pages=[page], toc=toc, metadata={})
    assert [s.title for s in from_toc(raw)] == ["The boy who lived", "\u7b2c\u4e00\u7ae0 \u660e\u767d"]
    assert [s.title for s in from_heading_boxes(raw)] == ["Specialization for Dynamic Languages"]


def _headings(*boxes: tuple[int, str] | str) -> list[str]:
    """The chapters of a page of headings (level, text) and body text."""
    page = Page(
        page_number=0,
        width=600,
        height=800,
        boxes=[
            _box("text", b, i) if isinstance(b, str) else _box("section-header", b[1], i, header_level=b[0])
            for i, b in enumerate(boxes)
        ],
    )
    return [s.title for s in detect_chapters(RawDocument(page_count=1, pages=[page], toc=[], metadata={}))]


def test_number_and_title_in_two_headings_are_one_chapter():
    assert _headings((2, "I"), (3, "Marseille"), "Text.", (2, "II"), (3, "Le père et le fils."), "Text.") == [
        "I. Marseille",
        "II. Le père et le fils.",
    ]
    # A closing line below the last one doesn't make it a part.
    assert _headings(
        (2, "I"), (3, "Marseille"), "Text.", (2, "II"), (3, "Le père"), "Text.",
        (2, "III"), (3, "Italie"), "Text.", (3, "FIN"),
    ) == ["I. Marseille", "II. Le père", "III. Italie", "FIN"]  # fmt: skip
    assert _headings((2, "Chapter 4."), (2, "The Sea"), "Text.") == ["Chapter 4. The Sea"]
    assert _headings((2, "第三章"), (3, "海"), "Text.") == ["第三章\u3000海"]


def test_joined_chapter_starts_at_its_number_also_from_the_toc():
    page = Page(
        page_number=0,
        width=600,
        height=800,
        boxes=[_box("section-header", "I"), _box("section-header", "Marseille", 1), _box("text", "Text.", 2)],
    )
    raw = RawDocument(page_count=1, pages=[page], toc=[(1, "I", 1), (2, "Marseille", 1)], metadata={})
    (seed,) = detect_chapters(raw)
    assert (seed.title, seed.level, seed.box_ref) == ("I. Marseille", 1, (0, 0))


def test_numbers_that_stay_a_chapter_of_their_own():
    for boxes in (
        [(1, "BOOK ONE: 1805"), (2, "CHAPTER I"), "Text."],  # a part
        [(1, "Part 1"), (2, "The Sea"), "Text."],
        [(1, "I"), (2, "The Sea"), "Text.", (2, "The Land"), "Text."],  # a part, by what is below it
        [(2, "I"), "Text.", (2, "The Sea"), "Text."],  # text between
        [(2, "I"), (2, "II"), "Text."],
        [(3, "I"), (2, "The Sea"), "Text."],  # the title is the higher heading
        [(2, "C"), (3, "Cat"), "Text."],  # an index
        [(2, "Mix"), (3, "The Sea"), "Text."],
    ):
        assert _headings(*boxes) == [b[1] for b in boxes if not isinstance(b, str)]
