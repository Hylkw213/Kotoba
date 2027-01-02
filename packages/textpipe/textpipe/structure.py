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

A chapter's number and its title in two headings become one chapter
(``_join_numbers``).

If none of the three find anything, the caller (pipeline.py) creates a
single synthetic "Document" chapter spanning everything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .clean import strip_superscript_markers
from .extract import Box, RawDocument, modal_font_size
from .language import cjk_chapter, one_line

_NUMBER_WORDS = (
    "one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty "
    "thirty forty fifty"
).split()

_CHAPTER_HEADING_RE = re.compile(
    r"^(chapter|part|book)\s+(\d+|[ivxlc]+|" + "|".join(_NUMBER_WORDS) + r")\b",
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
        seeds.append(ChapterSeed(title=one_line(title), level=level, start_page=max(page1 - 1, 0)))
    _attach_toc_box_refs(raw, seeds)
    return seeds


def _normalize_title(s: str) -> str:
    return one_line(s).lower()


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
            text = one_line(strip_superscript_markers(box.raw_text))
            if not text:
                continue
            if _looks_like_body_fragment(text):
                continue
            if _indistinguishable_from_body(box, modal):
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
            text = one_line(strip_superscript_markers(box.raw_text))
            if not text or len(text) > 80 or len(box.lines) > 2 or text.isdigit():
                continue  # (a number that is a chapter is a heading already)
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


# A heading that is only a chapter's number: "I", "12.", "Chapter IV",
# "Chapitre premier", "第三章". "Part"/"Book" are left out on purpose: those
# group chapters, and stay a chapter of their own.
_NUMBER_ONLY_RE = re.compile(
    r"(?:(?P<word>chapter|chapitre|kapitel|hoofdstuk|cap[ií]tulo|capitolo)\s+)?"
    r"(?:\d{1,3}|(?=[ivxlc])(?:c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})|(?P<spelled>premier|"
    + "|".join(_NUMBER_WORDS)
    + r"))\s*[.:]?",
    re.IGNORECASE,
)


def _is_chapter_number(text: str) -> bool:
    text = text.strip()
    cjk = cjk_chapter(text)
    if cjk:
        return cjk["word"] in "章話话回" and not cjk["rest"]
    m = _NUMBER_ONLY_RE.fullmatch(text)
    # Bare "One" is as likely a title, and a bare "C" or "L" a letter of an index.
    return bool(m) and (bool(m["word"]) or (not m["spelled"] and text.rstrip(" .:").lower() not in ("c", "l")))


def _names_a_chapter(text: str) -> bool:
    """A heading that starts a chapter (or part) by itself, so isn't the title
    that goes with the number before it."""
    return _is_chapter_number(text) or looks_like_chapter_heading(text) or bool(cjk_chapter(text))


def _join_numbers(raw: RawDocument, seeds: list[ChapterSeed]) -> list[ChapterSeed]:
    """``<h2>I</h2><h3>Marseille</h3>`` is one chapter, "I. Marseille", not an
    empty "I" and a "Marseille" (#355). Only with nothing to read between the
    two, and not when the book's numbers mostly have several headings below
    them: then they number its parts. (Mostly: a last chapter can have "The
    End" as a second one.)"""
    boxes = [
        (page.page_number, bi)
        for page in raw.pages
        for bi, box in enumerate(page.boxes)
        if box.role != "drop" and box.raw_text.strip()
    ]
    order = {ref: i for i, ref in enumerate(boxes)}
    # An e-book's "page" is one of its files: what the next one starts with
    # is something else. In a PDF the title can be on the next page.
    epub = raw.metadata.get("format") == "epub"

    def goes_with_title(seed: ChapterSeed, title: ChapterSeed) -> bool:
        return (
            _is_chapter_number(seed.title)
            and seed.box_ref in order
            and title.box_ref in order
            and order[title.box_ref] == order[seed.box_ref] + 1
            and not (epub and title.box_ref[0] != seed.box_ref[0])
            and title.level >= seed.level
            and not _names_a_chapter(title.title)
        )

    def has_several_below(i: int) -> bool:
        for later in seeds[i + 2 :]:
            if later.level <= seeds[i].level:
                return False
            if later.level <= seeds[i + 1].level:
                return True
        return False

    numbers = {i for i in range(len(seeds) - 1) if goes_with_title(seeds[i], seeds[i + 1])}
    if 2 * sum(has_several_below(i) for i in numbers) >= max(len(numbers), 1):
        return seeds
    out: list[ChapterSeed] = []
    for i, seed in enumerate(seeds):
        if i - 1 in numbers:
            continue  # the title of the number before it
        if i in numbers:
            number, title = seed.title.rstrip(" .:"), seeds[i + 1].title
            seed = replace(seed, title=f"{number}\u3000{title}" if cjk_chapter(number) else f"{number}. {title}")
        out.append(seed)
    return out


def detect_chapters(raw: RawDocument) -> list[ChapterSeed]:
    seeds = from_toc(raw) or from_heading_boxes(raw) or from_font_clustering(raw)
    return _join_numbers(raw, seeds)
