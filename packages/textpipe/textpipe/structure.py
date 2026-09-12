"""Chapter/TOC detection.

Three tiers, tried in order, first non-empty result wins:

1. The PDF's own outline (``doc.get_toc()``).
2. ``title``/``section-header`` boxes as classified by the pymupdf4llm
   layout model (already includes a computed ``header_level``).
3. Font-size clustering: "text" boxes whose max font size is >= 1.3x the
   document's modal body font size, short (<=80 chars, <=2 lines), and
   either bold or matching ``^(chapter|part|book)\\s+<number>``.

If none of the three find anything, the caller (pipeline.py) creates a
single synthetic "Document" chapter spanning everything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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
    threshold (box_ref left None) for any seed with no matching box."""
    flat: list[tuple[int, int, str]] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role != "speak":
                continue
            flat.append((page.page_number, bi, box.raw_text))

    used: set[tuple[int, int]] = set()
    for seed in seeds:
        for page_number, bi, text in flat:
            if (page_number, bi) in used:
                continue
            if not (seed.start_page <= page_number <= seed.start_page + 1):
                continue
            if _title_matches_box(text, seed.title):
                seed.box_ref = (page_number, bi)
                used.add((page_number, bi))
                break


def from_heading_boxes(raw: RawDocument) -> list[ChapterSeed]:
    seeds: list[ChapterSeed] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role != "speak":
                continue
            if box.boxclass not in ("title", "section-header"):
                continue
            text = box.raw_text.strip()
            if not text:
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


def _is_bold(box: Box) -> bool:
    for line in box.lines:
        for span in line.spans:
            if "bold" in span.font.lower():
                return True
    return False


def from_font_clustering(raw: RawDocument) -> list[ChapterSeed]:
    modal = modal_font_size(raw)
    threshold = modal * 1.3
    seeds: list[ChapterSeed] = []
    for page in raw.pages:
        for bi, box in enumerate(page.boxes):
            if box.role != "speak" or box.boxclass != "text":
                continue
            text = box.raw_text.strip()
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
