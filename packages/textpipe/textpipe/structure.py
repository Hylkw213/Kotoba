"""Chapter/TOC detection.

Three tiers, tried in order, first non-empty result wins:

1. The PDF's own outline (``extract.get_toc``, carried on ``RawDocument.toc``).
2. ``title``/``section-header`` boxes as classified by the PDF backend's
   layout heuristics (``pdf_heuristic.py``; already includes a computed
   ``header_level``) or by ``epub.py``, excluding
   candidates that read like a fragment quoted out of running prose
   (``_looks_like_body_fragment``: opens with a quotation mark, or ends in a
   comma/semicolon) or that carry font-size/weight info indistinguishable
   from body text (``_indistinguishable_from_body``: not bold and under
   1.3x the modal body font size) -- layout classification sometimes
   misfiles a short, isolated line from the body (e.g. a letter's
   salutation or sign-off) as a section-header.
3. Font-size clustering: "text" boxes whose max font size is >= 1.3x the
   document's modal body font size, short (<=80 chars, <=2 lines), and
   either bold or matching ``^(chapter|part|book)\\s+<number>``.

If none of the three find anything, the caller (pipeline.py) creates a
single synthetic "Document" chapter spanning everything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .clean import strip_superscript_markers
from .extract import Box, RawDocument, modal_font_size

_NUMBER_WORDS = (
    "one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty "
    "thirty forty fifty"
).split()

_CHAPTER_HEADING_RE = re.compile(
    r"^(chapter|part|book)\s+(\d+|[ivxlc]+|" + "|".join(_NUMBER_WORDS) + r")\b",
    re.IGNORECASE,
)

# A number on its own line can be the first half of an EPUB chapter
# heading. Require a valid Roman numeral so words like "Civil" stay titles.
_CHAPTER_NUMBER_RE = re.compile(
    r"(?:chapter\s+)?(?:\d+|(?=[mdclxvi])m{0,3}(?:cm|cd|d?c{0,3})"
    r"(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3}))[.:]?",
    re.IGNORECASE,
)

# Opening quotation marks (straight and curly). A "heading" that starts with
# one of these is almost always a quoted line from the body (dialogue, a
# letter's salutation/sign-off) that layout classification misfiled as
# title/section-header -- e.g. a short, isolated, indented sign-off line like
# `"Your friend,` or `"H.J.` at the end of an in-text letter. Real chapter
# headings don't open with a quote mark.
_OPENING_QUOTE_CHARS = "\"'“‘"


def _looks_like_body_fragment(text: str) -> bool:
    """True for candidate heading text that reads like a fragment quoted out
    of running prose rather than an actual heading: opens with a quotation
    mark, or trails off with a comma/semicolon (a sign-off or a clause that
    continues on the next line)."""
    stripped = text.strip()
    if not stripped:
        return False
    if stripped[0] in _OPENING_QUOTE_CHARS:
        return True
    if stripped[-1] in (",", ";"):
        return True
    return False


def _is_bold(box: Box) -> bool:
    for line in box.lines:
        for span in line.spans:
            if "bold" in span.font.lower():
                return True
    return False


def _indistinguishable_from_body(box: Box, modal_size: float) -> bool:
    """True when we *do* have font-size/weight info for this box (not every
    box carries it -- see extract.py) and that info says the box reads like
    body text rather than a heading: not bold, and not meaningfully larger
    than the document's modal body font size. Boxes with no font info return
    False (signal unavailable -> don't reject on this basis)."""
    if not box.max_fontsize:
        return False
    if _is_bold(box):
        return False
    return box.max_fontsize < modal_size * 1.3


@dataclass
class ChapterSeed:
    title: str
    level: int
    start_page: int  # 0-based
    box_ref: tuple[int, int] | None = None  # (page_index, box_index) if precisely known


def looks_like_chapter_heading(text: str) -> bool:
    return bool(_CHAPTER_HEADING_RE.match(text.strip()))


def from_toc(raw: RawDocument) -> list[ChapterSeed]:
    seeds: list[ChapterSeed] = []
    for level, title, page1 in raw.toc:
        seeds.append(ChapterSeed(title=title.strip(), level=level, start_page=max(page1 - 1, 0)))
    _attach_toc_box_refs(raw, seeds)
    return seeds


def _normalize_title(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _title_matches_box(box_text: str, title: str) -> bool:
    bt = _normalize_title(box_text)
    tt = _normalize_title(title)
    if not tt:
        return False
    if bt == tt:
        return True
    # headings are frequently rendered as "<number(s)> Title", e.g. the PDF
    # outline says "Introduction" but the on-page heading reads
    # "1 Introduction" or "3.2.1 Scaled Dot-Product Attention".
    return bt.endswith(tt) or bt.endswith(tt + ".")


def _attach_toc_box_refs(raw: RawDocument, seeds: list[ChapterSeed]) -> None:
    """Multiple TOC entries frequently share the same PDF page (a section
    and several of its subsections all starting on one page), so a plain
    page-number threshold can't tell them apart — it would dump all of
    them onto whichever draft block first reaches that page. Try to find
    each seed's actual heading box (on its TOC page or the next one, in
    case of an off-by-one from front matter/rounding) by text match, so
    ``pipeline._assign_chapters`` can use exact box identity like it does
    for the heading-box/font-clustering tiers. Falls back to the page
    threshold (box_ref left None) for any seed with no matching box.

    Two passes: every seed first gets a shot at its *own* page, and only
    the seeds still unmatched then try the next page -- and a next-page
    candidate is accepted only if it keeps the seeds in document order
    (after the previous seed's box, before the next seed's). Otherwise a
    front-matter entry with no literal heading on its page (a
    "Dedication" whose page just reads "For X and Y") would latch onto
    its own line in the book's printed table of contents on the following
    page, *behind* the "Contents" heading -- which used to leave
    ``_assign_chapters`` waiting for a "Contents" box it had already
    walked past and filing the entire rest of the book under
    "Dedication"."""
    flat: list[tuple[int, int, str]] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role != "speak":
                continue
            flat.append((page.page_number, bi, box.raw_text))

    used: set[tuple[int, int]] = set()

    def find(seed: ChapterSeed, page_number: int) -> tuple[int, int] | None:
        for pn, bi, text in flat:
            if pn != page_number or (pn, bi) in used:
                continue
            if _title_matches_box(text, seed.title):
                return (pn, bi)
        return None

    for seed in seeds:
        ref = find(seed, seed.start_page)
        if ref is not None:
            seed.box_ref = ref
            used.add(ref)

    for i, seed in enumerate(seeds):
        if seed.box_ref is not None:
            continue
        ref = find(seed, seed.start_page + 1)
        if ref is None:
            continue
        prev_ref = next((s.box_ref for s in reversed(seeds[:i]) if s.box_ref is not None), None)
        next_ref = next((s.box_ref for s in seeds[i + 1 :] if s.box_ref is not None), None)
        if prev_ref is not None and ref <= prev_ref:
            continue
        if next_ref is not None and ref >= next_ref:
            continue
        seed.box_ref = ref
        used.add(ref)


def from_heading_boxes(raw: RawDocument) -> list[ChapterSeed]:
    modal = modal_font_size(raw)
    seeds: list[ChapterSeed] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role != "speak":
                continue
            if box.boxclass not in ("title", "section-header"):
                continue
            text = strip_superscript_markers(box.raw_text).strip()
            if not text:
                continue
            if _looks_like_body_fragment(text):
                continue
            if _indistinguishable_from_body(box, modal):
                continue
            # Some EPUBs split a single heading across e.g. <h2>I</h2>
            # and <h3>Marseille</h3>. Keep the number's position and level
            # so both boxes still belong to the chapter when read aloud.
            if (
                raw.metadata.get("format") == "epub"
                and seeds
                and seeds[-1].box_ref == (page.page_number, bi - 1)
                and _CHAPTER_NUMBER_RE.fullmatch(seeds[-1].title)
                and not _CHAPTER_NUMBER_RE.fullmatch(text)
                and not looks_like_chapter_heading(text)
            ):
                number = seeds[-1].title.rstrip(".:")
                seeds[-1].title = f"{number}. {text}"
                continue
            level = box.header_level or 1
            seeds.append(
                ChapterSeed(
                    title=text,
                    level=level,
                    start_page=page.page_number,
                    box_ref=(page.page_number, bi),
                )
            )
    return seeds


def from_font_clustering(raw: RawDocument) -> list[ChapterSeed]:
    modal = modal_font_size(raw)
    threshold = modal * 1.3
    seeds: list[ChapterSeed] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role != "speak" or box.boxclass != "text":
                continue
            text = strip_superscript_markers(box.raw_text).strip()
            if not text or len(text) > 80 or len(box.lines) > 2:
                continue
            big_font = bool(box.max_fontsize and box.max_fontsize >= threshold)
            if big_font and (_is_bold(box) or looks_like_chapter_heading(text)):
                seeds.append(
                    ChapterSeed(
                        title=text,
                        level=1,
                        start_page=page.page_number,
                        box_ref=(page.page_number, bi),
                    )
                )
    return seeds


def detect_chapters(raw: RawDocument) -> list[ChapterSeed]:
    seeds = from_toc(raw)
    if seeds:
        return seeds
    seeds = from_heading_boxes(raw)
    if seeds:
        return seeds
    seeds = from_font_clustering(raw)
    if seeds:
        return seeds
    return []
