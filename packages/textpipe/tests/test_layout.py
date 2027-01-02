import pytest

from textpipe.extract import Box, Line, Page, RawDocument
from textpipe.layout import (
    base_role,
    classify,
    is_page_number_line,
    mark_epub_front_matter,
    mark_page0_front_matter,
    strip_running_headers_footers,
)


def _line(text: str) -> Line:
    return Line(text=text, bbox=(0, 0, 100, 10), spans=[])


def _page(page_number: int, header: str, footer: str, body: str, height: float = 800.0) -> Page:
    header_box = Box(index=0, boxclass="text", bbox=(0, 5, 400, 15), max_fontsize=9, header_level=0, lines=[_line(header)])
    body_box = Box(index=1, boxclass="text", bbox=(0, 100, 400, 700), max_fontsize=11, header_level=0, lines=[_line(body)])
    footer_box = Box(index=2, boxclass="text", bbox=(0, height - 15, 400, height - 5), max_fontsize=9, header_level=0, lines=[_line(footer)])
    return Page(page_number=page_number, width=400, height=height, boxes=[header_box, body_box, footer_box])


def test_base_role_mapping():
    assert base_role("page-header") == "drop"
    assert base_role("page-footer") == "drop"
    assert base_role("picture") == "drop"
    assert base_role("formula") == "drop"
    assert base_role("caption") == "skippable"
    assert base_role("footnote") == "skippable"
    assert base_role("reference") == "skippable"
    assert base_role("table") == "skippable"
    assert base_role("text") == "speak"
    assert base_role("title") == "speak"
    assert base_role("section-header") == "speak"
    assert base_role("list-item") == "speak"


def test_is_page_number_line():
    assert is_page_number_line("42")
    assert is_page_number_line("xiv")
    assert is_page_number_line("Page 12")
    assert is_page_number_line("12 of 340")
    assert is_page_number_line("-42-")
    assert not is_page_number_line("This is a real sentence.")
    assert not is_page_number_line("")


def test_repeated_header_footer_detection_by_position_not_boxclass():
    # Not classified as page-header/page-footer by the layout model (still
    # "text"), but repeated at the top/bottom band across most pages ->
    # should be caught by the hashing heuristic.
    pages = []
    for i in range(10):
        pages.append(_page(i, "MY BOOK TITLE", str(i + 1), f"Body paragraph on page {i}."))
    raw = RawDocument(page_count=10, pages=pages, toc=[], metadata={})
    for page in raw.pages:
        for box in page.boxes:
            box.role = "speak"
    strip_running_headers_footers(raw)
    for page in raw.pages:
        header_box, body_box, footer_box = page.boxes
        assert header_box.role == "drop"
        assert footer_box.role == "drop"
        assert body_box.role == "speak"


def test_header_with_page_number_still_detected_after_digit_normalization():
    pages = []
    for i in range(6):
        pages.append(_page(i, f"CHAPTER {i + 1}", "", f"Body text {i}."))
    raw = RawDocument(page_count=6, pages=pages, toc=[], metadata={})
    for page in raw.pages:
        for box in page.boxes:
            box.role = "speak"
    strip_running_headers_footers(raw)
    # "CHAPTER 1", "CHAPTER 2", ... normalize (digits stripped) to the same
    # hash and should be recognized as a repeated running header even
    # though the literal text differs per page.
    for page in raw.pages:
        header_box = page.boxes[0]
        assert header_box.role == "drop"


def test_a_scanned_running_head_with_a_number_is_not_a_chapter():
    """The type size on a page read with OCR is a guess, and can be a heading's."""
    for scanned in (True, False):
        raw = RawDocument(page_count=6, pages=[_page(i, f"Chapter {i + 1}", "", "Words.") for i in range(6)], toc=[], metadata={})
        for page in raw.pages:
            page.full_ocred = scanned
            head, body, _ = page.boxes
            head.boxclass, head.max_fontsize, head.role, body.role = "section-header", 18, "speak", "speak"
        strip_running_headers_footers(raw)
        assert {page.boxes[0].role for page in raw.pages} == {"drop" if scanned else "speak"}


def test_non_repeated_text_is_not_dropped():
    headings = [
        "On the Nature of Things",
        "A Study in Contrasts",
        "The Long Road Home",
        "Beneath the Willow Tree",
        "Notes from the Field",
        "A Quiet Afternoon",
    ]
    pages = []
    for i, heading in enumerate(headings):
        pages.append(_page(i, heading, "", f"Body text {i}."))
    raw = RawDocument(page_count=6, pages=pages, toc=[], metadata={})
    for page in raw.pages:
        for box in page.boxes:
            box.role = "speak"
    strip_running_headers_footers(raw)
    for page in raw.pages:
        header_box = page.boxes[0]
        assert header_box.role == "speak"


def test_first_and_last_lines_of_a_three_page_document_are_kept():
    # One page in three is a third of the pages, but repeats nothing.
    lines = [("My Summer Essay", "She was not alone."), ("Second Part", "Then it rained."), ("Conclusion", "Goodbye.")]
    pages = [_page(i, top, bottom, f"Body text {i}.") for i, (top, bottom) in enumerate(lines)]
    raw = RawDocument(page_count=3, pages=pages, toc=[], metadata={})
    for page in raw.pages:
        for box in page.boxes:
            box.role = "speak"
    strip_running_headers_footers(raw)
    assert {box.role for page in raw.pages for box in page.boxes} == {"speak"}


def test_classify_drops_page_number_only_boxes():
    page_num_box = Box(index=0, boxclass="text", bbox=(0, 0, 20, 10), max_fontsize=9, header_level=0, lines=[_line("42")])
    real_box = Box(index=1, boxclass="text", bbox=(0, 20, 400, 100), max_fontsize=11, header_level=0, lines=[_line("Real content here.")])
    page = Page(page_number=0, width=400, height=800, boxes=[page_num_box, real_box])
    raw = RawDocument(page_count=1, pages=[page], toc=[], metadata={})
    classify(raw)
    assert page_num_box.role == "drop"
    assert real_box.role == "speak"


def _paper_title_page() -> RawDocument:
    """A minimal stand-in for a paper's page 0 (shaped like the
    "Attention Is All You Need" PDF samples/paper.pdf used to be): a copyright
    footnote above the title, an author/email byline, then "Abstract"."""
    copyright_box = Box(
        index=0, boxclass="text", bbox=(0, 0, 400, 20), max_fontsize=None, header_level=0,
        lines=[_line("Google hereby grants permission to reproduce the tables and figures.")],
    )
    title_box = Box(
        index=1, boxclass="section-header", bbox=(0, 30, 400, 50), max_fontsize=17, header_level=0,
        lines=[_line("Attention Is All You Need")],
    )
    byline_box = Box(
        index=2, boxclass="text", bbox=(0, 60, 400, 80), max_fontsize=None, header_level=0,
        lines=[_line("Ashish Vaswani Noam Shazeer avaswani@google.com noam@google.com")],
    )
    abstract_box = Box(
        index=3, boxclass="section-header", bbox=(0, 90, 400, 100), max_fontsize=12, header_level=0,
        lines=[_line("Abstract")],
    )
    body_box = Box(
        index=4, boxclass="text", bbox=(0, 110, 400, 200), max_fontsize=11, header_level=0,
        lines=[_line("The dominant sequence transduction models are based on ...")],
    )
    page = Page(
        page_number=0, width=400, height=800,
        boxes=[copyright_box, title_box, byline_box, abstract_box, body_box],
    )
    return RawDocument(page_count=1, pages=[page], toc=[], metadata={})


def test_mark_page0_front_matter_flags_copyright_and_byline():
    raw = classify_or_mark(_paper_title_page())
    copyright_box, title_box, byline_box, abstract_box, body_box = raw.pages[0].boxes

    # Both the copyright/permission notice and the author/affiliation
    # byline are "metadata" -- neither is a footnote -- folded under the
    # same skip_footnotes toggle on the API side (see scheduler.py).
    assert copyright_box.boxclass == "metadata"
    assert copyright_box.role == "skippable"

    assert byline_box.boxclass == "metadata"
    assert byline_box.role == "skippable"

    # the title itself and everything from "Abstract" onward is untouched
    assert title_box.role == "speak"
    assert abstract_box.role == "speak"
    assert body_box.role == "speak"


def classify_or_mark(raw: RawDocument) -> RawDocument:
    classify(raw)
    return raw


def test_mark_page0_front_matter_noop_without_abstract_heading():
    """Documents with no "Abstract" heading on page 0 (novels, outlines --
    the overwhelming majority) must not have any page-0 box touched by this
    heuristic, even if it happens to mention an email or "rights"."""
    box = Box(
        index=0, boxclass="text", bbox=(0, 0, 400, 20), max_fontsize=None, header_level=0,
        lines=[_line("Contact the author at author@example.com, all rights reserved.")],
    )
    page = Page(page_number=0, width=400, height=800, boxes=[box])
    raw = RawDocument(page_count=1, pages=[page], toc=[], metadata={})
    mark_page0_front_matter(raw)
    assert box.boxclass == "text"
    assert box.role == "speak"


# --------------------------------------------------------------------------
# mark_epub_front_matter: heuristic EPUB front-matter classification
# --------------------------------------------------------------------------
#
# Regression coverage for a real-world EPUB ("Harry Potter and the Goblet
# of Fire", 40 spine docs, no epub:type anywhere) whose whole front matter
# -- plain <p> lines before the first TOC chapter -- was being read aloud
# verbatim. See samples/outline-plain.epub for an end-to-end fixture
# (covered by test_golden.py); these tests exercise the classification
# rules directly against hand-built RawDocument trees.


def _epub_text_box(index: int, text: str, *, boxclass: str = "text", header_level: int = 0) -> Box:
    return Box(
        index=index, boxclass=boxclass, bbox=(0, index * 20.0, 1000, index * 20.0 + 18),
        max_fontsize=12.0, header_level=header_level, lines=[_line(text)],
    )


def _epub_raw(pages_boxes: list[list[Box]], toc, title: str = "") -> RawDocument:
    pages = [
        Page(page_number=i, width=1000, height=1000, boxes=boxes)
        for i, boxes in enumerate(pages_boxes)
    ]
    return RawDocument(
        page_count=len(pages), pages=pages, toc=toc,
        metadata={"format": "epub", "title": title},
    )


@pytest.mark.parametrize(
    "text",
    [
        "Text copyright © 2024 by Aldea Samples",
        "All rights reserved. Published by Aldea Press.",
        "ISBN 0-000-00000-0",
        "Library of Congress Cataloging-in-Publication Data Available",
        "Library of Congress catalog card number: 24-000000",
        "Printed in the U.S.A. 55",
        "First American edition, July 2024",
        "An Imprint Of Aldea Press.",
        "are trademarks and/or registered trademarks of Aldea Samples.",
        (
            "No part of this publication may be reproduced, stored in a "
            "retrieval system, or transmitted without the prior written "
            "permission of the publisher."
        ),
        "Visit us at www.example.com for more.",
    ],
)
def test_epub_front_matter_regex_family_reclassified_as_metadata(text):
    fm_box = _epub_text_box(0, text)
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw([[fm_box], [chapter_heading]], toc=[(1, "Chapter One", 2)])
    classify(raw)
    assert fm_box.boxclass == "metadata"
    assert fm_box.role == "skippable"


@pytest.mark.parametrize(
    "text",
    [
        "Sequel to: The First Annex",
        "Summary: A wizard returns to school for a dangerous tournament.",
        "Illustrations by Test Illustrator",
        "Translated by Jane Doe",
        "Edited by John Smith",
        "Designed by Some Studio",
        "Cover art by Someone Else",
        "Jacket illustration by Someone",
    ],
)
def test_epub_front_matter_prefix_family_reclassified_as_metadata(text):
    fm_box = _epub_text_box(0, text)
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw([[fm_box], [chapter_heading]], toc=[(1, "Chapter One", 2)])
    classify(raw)
    assert fm_box.boxclass == "metadata"
    assert fm_box.role == "skippable"


def test_epub_front_matter_printing_number_line_reclassified_as_metadata():
    fm_box = _epub_text_box(0, "40 39 38 37 36 35 34 33 05 06 07 08 09 10 11 12")
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw([[fm_box], [chapter_heading]], toc=[(1, "Chapter One", 2)])
    classify(raw)
    assert fm_box.boxclass == "metadata"
    assert fm_box.role == "skippable"


def test_epub_front_matter_short_byline_reclassified_when_window_small():
    boxes = [_epub_text_box(i, t) for i, t in enumerate(["by", "J. K. Rowling", "To Peter,"])]
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw([boxes, [chapter_heading]], toc=[(1, "Chapter One", 2)])
    classify(raw)
    for box in boxes:
        assert box.boxclass == "metadata", box.raw_text
        assert box.role == "skippable"


def test_epub_front_matter_short_line_not_reclassified_when_window_large():
    """The short-byline/dedication rule is gated behind the window having
    <=40 total blocks specifically so a longer front-matter/preface section
    with many short-ish lines isn't swept up wholesale -- only a genuinely
    small front-matter block (like a real title/byline/dedication page)
    qualifies."""
    filler = [_epub_text_box(i, f"Filler line number {i}") for i in range(45)]
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw([filler, [chapter_heading]], toc=[(1, "Chapter One", 2)])
    classify(raw)
    for box in filler:
        assert box.boxclass == "text"
        assert box.role == "speak"


def test_epub_front_matter_long_prose_without_pattern_stays_text():
    preface = (
        "This edition begins with a short note from the archivists describing how "
        "these pages were found, sorted, and prepared for readers, offering context "
        "that later chapters build upon without repeating any of it here so that "
        "newcomers can follow along without difficulty."
    )
    assert len(preface) >= 200
    fm_box = _epub_text_box(0, preface)
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw([[fm_box], [chapter_heading]], toc=[(1, "Chapter One", 2)])
    classify(raw)
    assert fm_box.boxclass == "text"
    assert fm_box.role == "speak"


def test_epub_front_matter_window_boundary_matching_line_inside_chapter_stays_text():
    """A copyright-flavored line that lands on/after the first TOC
    chapter's own page (i.e. actually inside chapter 1, not front matter)
    must be left alone even though its text would otherwise match the
    front-matter regex family."""
    fm_box = _epub_text_box(0, "An ordinary front-matter line.")
    in_chapter_box = _epub_text_box(1, "All rights reserved, said the character in the story.")
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw(
        [[fm_box], [chapter_heading, in_chapter_box]], toc=[(1, "Chapter One", 2)]
    )
    classify(raw)
    assert in_chapter_box.boxclass == "text"
    assert in_chapter_box.role == "speak"


def test_epub_first_block_matching_opf_title_promoted_to_title():
    title_box = _epub_text_box(0, "'The Annex Diaries'")
    chapter_heading = _epub_text_box(0, "Chapter One", boxclass="title", header_level=1)
    raw = _epub_raw(
        [[title_box], [chapter_heading]], toc=[(1, "Chapter One", 2)], title="The Annex Diaries"
    )
    classify(raw)
    assert title_box.boxclass == "title"
    assert title_box.role == "speak"


def test_epub_no_toc_window_falls_back_to_first_heading_box():
    """With no level-1 TOC entry at all, the front-matter window is bounded
    by the first h1/h2 heading box (boxclass title/section-header,
    header_level 1 or 2) instead of a TOC page -- and boxes on the same
    page as that heading but appearing before it are still in-window."""
    before_heading = _epub_text_box(0, "by")
    heading = _epub_text_box(1, "Chapter One", boxclass="title", header_level=1)
    after_heading = _epub_text_box(2, "Real chapter prose, published by nobody in particular.")
    raw = _epub_raw([[before_heading, heading, after_heading]], toc=[])
    classify(raw)
    assert before_heading.boxclass == "metadata"
    assert before_heading.role == "skippable"
    assert after_heading.boxclass == "text"
    assert after_heading.role == "speak"


def test_epub_mark_front_matter_noop_with_no_toc_and_no_heading():
    """No TOC and no heading box anywhere -- there's no safe boundary to
    bound a window by, so nothing is reclassified even if it would
    otherwise match a front-matter pattern."""
    box = _epub_text_box(0, "All rights reserved. ISBN 0-000-00000-0.")
    raw = _epub_raw([[box]], toc=[])
    mark_epub_front_matter(raw)
    assert box.boxclass == "text"


def test_epub_front_matter_boundary_by_title_match():
    """When a TOC anchor sits at the end of the front-matter file and the
    chapter heading is in the next file (Calibre-style EPUB pattern), the
    boundary-by-title-match path should find the heading box and exclude
    everything after it from the window, so only front-matter boxes get
    reclassified."""
    fm_box1 = _epub_text_box(0, "by Aldea Samples")
    fm_box2 = _epub_text_box(1, "Text copyright © 2024")
    chapter_heading = _epub_text_box(0, "Chapter One: The Discovery", boxclass="title", header_level=1)
    in_chapter_box = _epub_text_box(1, "In the year 1999, Dr. Alvarez began cataloguing...")
    raw = _epub_raw(
        [[fm_box1, fm_box2], [chapter_heading, in_chapter_box]],
        toc=[(1, "Chapter One: The Discovery", 2)],
    )
    classify(raw)
    # Front-matter boxes before the heading should be metadata
    assert fm_box1.boxclass == "metadata"
    assert fm_box1.role == "skippable"
    assert fm_box2.boxclass == "metadata"
    assert fm_box2.role == "skippable"
    # Heading and text after it should not be touched
    assert chapter_heading.boxclass == "title"
    assert chapter_heading.role == "speak"
    assert in_chapter_box.boxclass == "text"
    assert in_chapter_box.role == "speak"


def test_epub_front_matter_boundary_fallback_when_no_title_match():
    """When the TOC entry's title doesn't match any box (unusual but
    possible), the boundary falls back to the page-based rule: all boxes
    before the TOC page itself."""
    fm_box = _epub_text_box(0, "All rights reserved.")
    # Heading text doesn't match the TOC title
    weird_heading = _epub_text_box(0, "Something Completely Different", boxclass="title", header_level=1)
    in_chapter_box = _epub_text_box(1, "Real chapter text.")
    raw = _epub_raw(
        [[fm_box], [weird_heading, in_chapter_box]],
        toc=[(1, "Chapter One: The Discovery", 2)],  # doesn't match any box
    )
    classify(raw)
    # Front-matter box on page 0 should still be reclassified by fallback rule
    assert fm_box.boxclass == "metadata"
    assert fm_box.role == "skippable"
    # Heading and text are on the TOC page itself, so untouched
    assert weird_heading.boxclass == "title"
    assert in_chapter_box.boxclass == "text"


# --- reference lists --------------------------------------------------------


def _boxes(*items: tuple, fmt: str | None = None) -> RawDocument:
    """`(boxclass, text)` or `(boxclass, text, header_level)` per box, 30 pages'
    worth of nothing around them: only order and words matter here."""
    boxes = [
        Box(index=i, boxclass=kind, bbox=(0, 300, 400, 320), max_fontsize=11,
            header_level=level[0] if level else 0, lines=[_line(text)])
        for i, (kind, text, *level) in enumerate(items)
    ]
    return RawDocument(
        pages=[Page(page_number=0, width=400, height=800, boxes=boxes)],
        toc=[], metadata={"format": fmt} if fmt else {}, page_count=1,
    )


REF = "[1] J. Smith and A. Jones. A study of things. Journal of Studies, 4:1-9, 2014."
REF2 = "Bourdev, L. (2009). Poselets. In Proceedings of ICCV, pp. 13-24."
PROSE = "The proof follows from the lemma by induction over the length of the word."


def _kinds(raw: RawDocument) -> list[str]:
    classify(raw)
    return [b.boxclass for b in raw.pages[0].boxes]


@pytest.mark.parametrize(
    "heading",
    ["References", "REFERENCES", "7. References", "VII. REFERENCES", "Bibliography:", "Works Cited",
     "Literatuurlijst", "Literaturverzeichnis", "Références bibliographiques", "参考文献"],
)
@pytest.mark.parametrize("heading_kind", ["section-header", "page-header", "text"])
def test_reference_list_is_marked_whatever_its_heading_came_out_as(heading, heading_kind):
    raw = _boxes(("section-header", "6. Conclusion", 2), ("text", PROSE), (heading_kind, heading, 2),
                 ("list-item", REF), ("text", REF2))
    assert _kinds(raw) == ["section-header", "text", heading_kind, "reference", "reference"]
    assert [b.role for b in raw.pages[0].boxes[3:]] == ["skippable", "skippable"]


def test_appendix_after_the_references_is_still_read():
    with_heading = _boxes(("section-header", "References", 2), ("list-item", REF), ("list-item", REF2),
                          ("section-header", "A. Proofs", 3), ("text", PROSE), ("text", "Shown in 2014."))
    assert _kinds(with_heading)[3:] == ["section-header", "text", "text"]
    # Its heading not recognized as one: the prose itself ends the list.
    without = _boxes(("section-header", "References", 2), ("list-item", REF), ("list-item", REF2), ("list-item", REF),
                     ("text", "Proofs"), ("text", PROSE), ("text", PROSE), ("text", "Shown in 2014."))
    assert _kinds(without)[1:] == ["reference"] * 3 + ["text"] * 4


def test_entry_without_details_inside_the_list_is_marked_too():
    raw = _boxes(("section-header", "References", 2), ("list-item", REF), ("text", "Darknet: open source networks in C."),
                 ("list-item", REF2))
    assert _kinds(raw)[1:] == ["reference"] * 3


def test_chapter_about_literature_is_read():
    raw = _boxes(("title", "Literature", 1), ("text", PROSE), ("text", "In 1914 he moved to Paris."), ("text", PROSE), fmt="epub")
    assert _kinds(raw)[1:] == ["text"] * 3
    long = "He read all winter. " * 40 + "It was 1914."
    assert _kinds(_boxes(("title", "Bibliography", 1), ("text", long), fmt="epub"))[1:] == ["text"]


def test_epub_bibliography_with_parts():
    raw = _boxes(("title", "Bibliography", 1), ("section-header", "Primary sources", 2), ("text", REF2),
                 ("section-header", "Secondary sources", 2), ("text", REF), ("title", "Index", 1), ("text", "apples, 1999"), fmt="epub")
    assert _kinds(raw)[1:] == ["section-header", "reference", "section-header", "reference", "title", "text"]


def test_author_biographies_after_a_numbered_list_are_read():
    bio = "K. H. Smith retired from the University of Cambridge in 2015 after a long career."
    raw = _boxes(("section-header", "References", 2), ("list-item", REF), ("list-item", REF.replace("[1]", "[2]")),
                 ("text", bio), ("text", bio))
    assert _kinds(raw)[1:] == ["reference", "reference", "text", "text"]


@pytest.mark.parametrize(
    "entry",
    [
        "Einstein, A. (1905). Zur Elektrodynamik bewegter Körper. Annalen der Physik, 322(10), 891-921.",
        "3. Jansen, P. Geschiedenis van de molen. Amsterdam, 1987.",
        "Толстой Л. Н. Война и мир. М.: Наука, 1981.",
        "夏目漱石『こころ』岩波書店、1914年。",
        "[Kn84] Knuth. The TeXbook.",
        "Smith, J. Collected letters. Oxford University Press, n.d.",
    ],
)
def test_reference_styles(entry):
    assert _kinds(_boxes(("section-header", "References", 2), ("text", entry), ("text", entry)))[1:] == ["reference"] * 2
