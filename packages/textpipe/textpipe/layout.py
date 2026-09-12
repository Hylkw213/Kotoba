"""Classify layout boxes and strip running headers/footers & page numbers.

Per the plan:
- drop: page-header, page-footer, picture, formula
- skippable (user-toggleable, not dropped): caption, footnote, table
- speak: title, section-header, text, list-item

On top of the layout model's own classification we run a repeated
first/last-line hashing heuristic across pages (digits and roman numerals
stripped before hashing) to catch running headers/footers that the layout
model mis-classified as plain "text", and drop lines that are only page
numbers (``12``, ``Page 12``, ``12 of 340``, roman numerals).
"""

from __future__ import annotations

import re
from collections import Counter

from .extract import Box, Page, RawDocument

DROP_CLASSES = {"page-header", "page-footer", "picture", "formula"}
SKIPPABLE_CLASSES = {"caption", "footnote", "table"}
SPEAK_CLASSES = {"title", "section-header", "text", "list-item"}

_ROMAN_RE = re.compile(r"^[ivxlcdm]+$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"\d+")

_PAGE_NUM_RES = [
    re.compile(r"^\d+$"),
    re.compile(r"^[ivxlcdm]+$", re.IGNORECASE),
    re.compile(r"^page\s+\d+$", re.IGNORECASE),
    re.compile(r"^\d+\s*(?:of|/)\s*\d+$", re.IGNORECASE),
    re.compile(r"^-\s*\d+\s*-$"),
]

# Boxes considered for the header/footer band heuristic (fraction of page height)
_BAND_FRACTION = 0.15
_REPEAT_THRESHOLD = 0.30


def base_role(boxclass: str) -> str:
    if boxclass in DROP_CLASSES:
        return "drop"
    if boxclass in SKIPPABLE_CLASSES:
        return "skippable"
    return "speak"


def is_page_number_line(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    return any(rx.match(t) for rx in _PAGE_NUM_RES)


def _normalize_for_hash(text: str) -> str:
    t = _DIGITS_RE.sub("#", text.strip().lower())
    tokens = [
        "#" if _ROMAN_RE.match(tok.strip(".,")) else tok for tok in t.split()
    ]
    return " ".join(tokens)


def _band_candidates(page: Page) -> tuple[Box | None, Box | None]:
    """Return (top_candidate, bottom_candidate): short, single/few-line boxes
    sitting in the top/bottom band of the page, among boxes not already
    dropped and not tables/pictures."""
    band_top = page.height * _BAND_FRACTION
    band_bottom = page.height * (1 - _BAND_FRACTION)
    top_candidate = None
    bottom_candidate = None
    for box in page.boxes:
        if box.role == "drop":
            continue
        text = box.raw_text.strip()
        if not text or len(text) > 80 or len(box.lines) > 2:
            continue
        y0, y1 = box.bbox[1], box.bbox[3]
        if y0 <= band_top:
            if top_candidate is None or y0 < top_candidate.bbox[1]:
                top_candidate = box
        if y1 >= band_bottom:
            if bottom_candidate is None or y1 > bottom_candidate.bbox[3]:
                bottom_candidate = box
    return top_candidate, bottom_candidate


def strip_running_headers_footers(raw: RawDocument) -> None:
    """Mutates raw in place: marks repeated header/footer band boxes as dropped."""
    n_pages = len(raw.pages)
    if n_pages < 3:
        return
    top_hashes: Counter[str] = Counter()
    bottom_hashes: Counter[str] = Counter()
    per_page: list[tuple[Box | None, Box | None]] = []
    for page in raw.pages:
        top, bottom = _band_candidates(page)
        per_page.append((top, bottom))
        if top is not None:
            top_hashes[_normalize_for_hash(top.raw_text)] += 1
        if bottom is not None:
            bottom_hashes[_normalize_for_hash(bottom.raw_text)] += 1

    top_repeated = {
        h for h, c in top_hashes.items() if h and c / n_pages > _REPEAT_THRESHOLD
    }
    bottom_repeated = {
        h for h, c in bottom_hashes.items() if h and c / n_pages > _REPEAT_THRESHOLD
    }

    for top, bottom in per_page:
        if top is not None and _normalize_for_hash(top.raw_text) in top_repeated:
            top.role = "drop"
            top.drop_reason = "running-header"
        if bottom is not None and _normalize_for_hash(bottom.raw_text) in bottom_repeated:
            bottom.role = "drop"
            bottom.drop_reason = "running-footer"


def strip_page_number_lines(box: Box) -> None:
    """Remove lines that are only page numbers from a box's lines, in place."""
    box.lines = [l for l in box.lines if not is_page_number_line(l.text)]


def classify(raw: RawDocument) -> None:
    """Full layout classification pass, mutating raw.pages[*].boxes[*].role.

    1. base classification from boxclass
    2. running header/footer band heuristic
    3. drop lines that are pure page numbers from remaining boxes; if that
       empties a box, drop the whole box.
    """
    for page in raw.pages:
        for box in page.boxes:
            box.role = base_role(box.boxclass)

    strip_running_headers_footers(raw)

    for page in raw.pages:
        for box in page.boxes:
            if box.role == "drop":
                continue
            strip_page_number_lines(box)
            if not box.raw_text.strip():
                box.role = "drop"
                box.drop_reason = box.drop_reason or "empty-after-page-number-strip"
