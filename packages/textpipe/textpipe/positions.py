"""Where each sentence of a PDF stands on its pages (ADR 40).

``text.json`` holds cleaned text: lines are joined, hyphens at line ends,
citations, footnote numbers and links are gone. So a sentence's offsets say
nothing about the page. This module cleans every block once more, with the
functions of ``clean.py``, but remembers for each character which line and
which character of it it came from; a sentence's rectangles follow from that,
one for every line it touches.

The result is written next to ``text.json``::

    {"version": 1,
     "pages": [[width, height], ...],
     "sentences": {"b12:s0": [[page, x0, y0, x1, y1], ...], ...}}

Pages count from 0. Sizes and rectangles are in PDF points, with the origin
at the top left of the page as a viewer shows it (/Rotate and the CropBox
applied). A sentence whose place isn't known is left out.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path

from . import clean
from .extract import Box, Line, Page, RawDocument
from .types import Block

VERSION = 1

Rect = list[float]  # [page, x0, y0, x1, y1]

# A character's origin: (index of its line in the block, index in that line).
_Origin = tuple[int, int]
_Tracked = tuple[str, list[_Origin]]


def _clean_line(text: str, line: int) -> _Tracked:
    """`clean.clean_line_text` plus origins."""
    cleaned = clean.clean_line_text(text)
    if cleaned == text:
        return text, [(line, i) for i in range(len(text))]
    # NFKC works on a character with the combining marks after it.
    out: list[str] = []
    origins: list[_Origin] = []
    wide = clean.keeps_wide(text)
    i = 0
    while i < len(text):
        j = i + 1
        while j < len(text) and unicodedata.combining(text[j]):
            j += 1
        part = clean.clean_line_text(text[i:j], wide)
        out.append(part)
        origins += [(line, i)] * len(part)
        i = j
    joined = "".join(out)
    if joined != cleaned:  # composed across clusters (Hangul jamo)
        last = max(1, len(cleaned))
        return cleaned, [(line, k * len(text) // last) for k in range(len(cleaned))]
    return cleaned, origins


def _strip(t: _Tracked) -> _Tracked:
    text, origins = t
    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    return text[start:end], origins[start:end]


# What `clean.dehyphenate_join` looks at before the break, and some.
_TAIL = 200


def _join(a: _Tracked, b: _Tracked, word_counts: Mapping[str, int] | None) -> _Tracked:
    """`clean.dehyphenate_join` plus origins. Extends ``a``'s list."""
    prev, nxt = a[0].rstrip(), b[0].lstrip()
    prev_o, next_o = a[1], b[1][len(b[0]) - len(nxt) :]
    del prev_o[len(prev) :]
    if not prev:
        return nxt, next_o
    if not nxt:
        return prev, prev_o
    tail = prev[-_TAIL:]
    extra = len(clean.dehyphenate_join(tail, nxt, word_counts)) - len(tail) - len(nxt)
    if extra < 0:  # the hyphen goes
        prev_o.pop()
        prev = prev[:-1]
    elif extra > 0:
        prev_o.append(prev_o[-1])
        prev += " "
    prev_o += next_o
    return prev + nxt, prev_o


def _delete(t: _Tracked, pattern) -> _Tracked:
    text, origins = t
    out: list[str] = []
    kept: list[_Origin] = []
    at = 0
    for m in pattern.finditer(text):
        out.append(text[at : m.start()])
        kept += origins[at : m.start()]
        at = m.end()
    if not at:
        return t
    return "".join(out) + text[at:], kept + origins[at:]


def _collapse_spaces(t: _Tracked) -> _Tracked:
    text, origins = t
    if clean.collapse_whitespace(text) == text:
        return t
    out: list[str] = []
    kept: list[_Origin] = []
    for ch, o in zip(text, origins):
        if ch in " \t":
            if out and out[-1] == " ":
                continue
            ch = " "
        out.append(ch)
        kept.append(o)
    return _strip(("".join(out), kept))


def _clean_box(box: Box, first_line: int, word_counts: Mapping[str, int] | None) -> _Tracked:
    """`clean.clean_box_text` plus origins."""
    t: _Tracked = ("", [])
    for k, line in enumerate(box.lines):
        cleaned = _strip(_clean_line(line.text, first_line + k))
        if cleaned[0]:
            t = _join(t, cleaned, word_counts) if t[0] else cleaned
    for pattern in clean.DELETED_PATTERNS:
        t = _delete(t, pattern)
    return _collapse_spaces(t)


def _to_display(page: Page, x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
    """From the page's reading frame to the page as a viewer shows it."""
    w, h = page.width, page.height
    if page.turn == 90:
        return h - y1, x0, h - y0, x1
    if page.turn == 180:
        return w - x1, h - y1, w - x0, h - y0
    if page.turn == 270:
        return y0, w - x1, y1, w - x0
    return x0, y0, x1, y1


def _line_rect(page: Page, line: Line, first: int, last: int) -> Rect | None:
    """The part of ``line`` from character ``first`` up to and including ``last``."""
    e = line.extent
    if e is not None and last < len(e.left):
        box = (min(e.left[first : last + 1]), e.top, max(e.right[first : last + 1]), e.bottom)
    else:
        box = line.bbox
        # `ocr.py`'s second pass only has the page's text, not its place.
        if box[2] - box[0] >= page.width and box[3] - box[1] >= page.height:
            return None
    x0, y0, x1, y1 = _to_display(page, *box)
    return [page.page_number, round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]


def _block_rects(
    block: Block, boxes: Sequence[tuple[Page, Box]], word_counts: Mapping[str, int] | None
) -> dict[str, list[Rect]]:
    lines: list[tuple[Page, Line]] = []
    t: _Tracked = ("", [])
    for page, box in boxes:
        cleaned = _clean_box(box, len(lines), word_counts)
        lines += [(page, line) for line in box.lines]
        t = _join(t, cleaned, word_counts) if t[0] else cleaned
    text, origins = t
    if text != block.text or len(origins) != len(text):
        return {}  # better no place than a wrong one
    out: dict[str, list[Rect]] = {}
    for s in block.sentences:
        touched: dict[int, list[int]] = {}  # line -> [first, last] character
        for k in range(s.char_start - block.char_start, s.char_end - block.char_start):
            if text[k].isspace():
                continue
            line, at = origins[k]
            span = touched.setdefault(line, [at, at])
            span[0], span[1] = min(span[0], at), max(span[1], at)
        rects: list[Rect] = []
        for line, (first, last) in touched.items():
            rect = _line_rect(*lines[line], first, last)
            if rect is not None and rect not in rects:
                rects.append(rect)
        if rects:
            out[s.id] = rects
    return out


def locate(
    raw: RawDocument,
    blocks: Sequence[Block],
    box_refs: Sequence[Sequence[tuple[int, int]]],
    word_counts: Mapping[str, int] | None = None,
) -> dict:
    """The positions of all sentences of ``blocks``. ``box_refs`` holds, per
    block, the (page number, box index) of the boxes it was made from."""
    page_of = {p.page_number: p for p in raw.pages}
    found: dict[str, list[Rect]] = {}
    for block, refs in zip(blocks, box_refs):
        if block.sentences and refs:
            boxes = [(page_of[p], page_of[p].boxes[b]) for p, b in refs]
            found.update(_block_rects(block, boxes, word_counts))
    sizes = []
    for p in raw.pages:
        w, h = (p.height, p.width) if p.turn in (90, 270) else (p.width, p.height)
        sizes.append([round(w, 2), round(h, 2)])
    return {"version": VERSION, "pages": sizes, "sentences": found}


def write(positions: dict, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(positions, separators=(",", ":")), encoding="utf-8")
