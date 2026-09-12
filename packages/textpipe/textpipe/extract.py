"""Layout extraction via pymupdf4llm's built-in layout model.

Actual installed API (pymupdf4llm==1.28.2) differs from the plan's initial
description (``to_json(doc, page_chunks=True)`` with a ``boxclass`` kwarg).
The real API is:

    pymupdf4llm.to_json(doc, pages=None, ...) -> str

which JSON-serializes a ``ParsedDocument`` dataclass tree: top-level
``pages: [PageLayout, ...]``, each with ``boxes: [LayoutBox, ...]``. Each
``LayoutBox`` already carries ``boxclass`` (one of ``title``,
``section-header``, ``text``, ``list-item``, ``caption``, ``footnote``,
``table``, ``page-header``, ``page-footer``, ``picture``, ``formula``),
a bbox (``x0,y0,x1,y1``), ``max_fontsize``, ``header_level`` (already
computed heading level 1..6, or 0), and ``textlines`` — a list of
PyMuPDF-dict-style lines, each with ``spans`` carrying per-span ``text``,
``size``, ``font``, ``flags`` (bit 0 = superscript) and ``bbox``.

There is no separate ``page_chunks=True`` "boxclass" mode producing plain
text with offsets for this layout backend: ``to_markdown(doc,
page_chunks=True)`` exists but returns *markdown* text (``#`` headers,
blank-line paragraph separators), which is not suitable as our clean-text
source of truth. We instead use the raw ``to_json`` box/line/span tree and
reconstruct plain text ourselves in ``layout.py``/``clean.py``, which gives
us exact control over whitespace, offsets, and font-size heuristics.

``doc.get_toc()`` is unaffected by any of this — it's the regular PyMuPDF
outline API and is exposed here as ``get_toc``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
import pymupdf4llm

# Private-use sentinels wrapped around superscript span text so clean.py can
# reliably find and strip citation/footnote markers (e.g. "text.<sup>12</sup>")
# without guessing from plain digits alone.
SUPERSCRIPT_START = ""
SUPERSCRIPT_END = ""


@dataclass
class Span:
    text: str
    size: float
    font: str
    flags: int
    bbox: tuple[float, float, float, float]

    @property
    def is_superscript(self) -> bool:
        return bool(self.flags & 1)


@dataclass
class Line:
    text: str
    bbox: tuple[float, float, float, float]
    spans: list[Span] = field(default_factory=list)
    max_size: float = 0.0


@dataclass
class Box:
    index: int
    boxclass: str
    bbox: tuple[float, float, float, float]
    max_fontsize: float | None
    header_level: int
    lines: list[Line] = field(default_factory=list)
    has_table: bool = False
    # Filled in by layout.py: "drop" | "skippable" | "speak"
    role: str = "speak"
    drop_reason: str | None = None

    @property
    def raw_text(self) -> str:
        return "\n".join(l.text for l in self.lines if l.text)


@dataclass
class Page:
    page_number: int  # 0-based
    width: float
    height: float
    boxes: list[Box] = field(default_factory=list)
    full_ocred: bool = False


@dataclass
class RawDocument:
    page_count: int
    pages: list[Page]
    toc: list[tuple[int, str, int]]  # (level, title, 1-based page)
    metadata: dict


def _span_text(span: dict) -> str:
    txt = span.get("text", "")
    if span.get("flags", 0) & 1:  # superscript
        txt = txt.strip()
    return txt


def _line_from_dict(line: dict) -> Line:
    spans = [
        Span(
            text=s.get("text", ""),
            size=float(s.get("size") or 0.0),
            font=s.get("font", ""),
            flags=int(s.get("flags") or 0),
            bbox=tuple(s.get("bbox") or (0, 0, 0, 0)),
        )
        for s in line.get("spans", [])
    ]
    # Join non-superscript spans with a single space; superscript markers
    # (citation refs, footnote markers) are glued on without a preceding
    # space so clean.py's citation stripper can recognize them.
    text = ""
    for s in spans:
        if not s.text:
            continue
        if s.is_superscript:
            text = text.rstrip() + SUPERSCRIPT_START + s.text.strip() + SUPERSCRIPT_END
        else:
            if text and not text.endswith(" ") and not text.endswith("\n"):
                text += " "
            text += s.text
    text = re.sub(r" {2,}", " ", text)
    max_size = max((s.size for s in spans), default=0.0)
    bbox = tuple(line.get("bbox") or (0, 0, 0, 0))
    return Line(text=text.strip(), bbox=bbox, spans=spans, max_size=max_size)


def _box_from_dict(index: int, b: dict) -> Box:
    lines = [_line_from_dict(l) for l in (b.get("textlines") or [])]
    return Box(
        index=index,
        boxclass=b.get("boxclass", "text"),
        bbox=tuple(b.get("bbox") if "bbox" in b else (b["x0"], b["y0"], b["x1"], b["y1"])),
        max_fontsize=b.get("max_fontsize"),
        header_level=int(b.get("header_level") or 0),
        lines=lines,
        has_table=b.get("table") is not None,
    )


def extract_document(
    pdf_path: str | Path,
    pages: list[int] | None = None,
    use_ocr: bool = True,
    force_ocr: bool = False,
    ocr_language: str = "eng",
) -> RawDocument:
    """Run the pymupdf4llm layout model over a PDF and return a simplified tree.

    ``use_ocr``/``force_ocr`` are threaded straight through to
    ``pymupdf4llm.to_json`` (its own internal per-region hybrid-OCR
    behavior, "auto" by default). ``pipeline.py`` sets these from
    ``PipelineOptions.ocr`` ("off" -> use_ocr=False, "auto" -> use_ocr=True,
    "force" -> force_ocr=True) so the option actually controls OCR instead
    of pymupdf4llm silently OCR-ing regardless; ``ocr.py``'s own
    detect/OCR pass then runs afterward as a second, page-level pass for
    anything still under-texted (its OCR happens to also go through
    PyMuPDF+Tesseract, so results agree either way).
    """
    pdf_path = str(pdf_path)
    with pymupdf.open(pdf_path) as doc:
        toc_raw = doc.get_toc(simple=True)  # [[level, title, page], ...] 1-based page
        page_count = doc.page_count
        js = pymupdf4llm.to_json(
            doc,
            pages=pages,
            use_ocr=use_ocr,
            force_ocr=force_ocr,
            ocr_language=ocr_language,
        )
    data = json.loads(js)
    raw_pages: list[Page] = []
    for p in data.get("pages", []):
        boxes = [_box_from_dict(i, b) for i, b in enumerate(p.get("boxes") or [])]
        # pymupdf4llm's own JSON numbers pages 1-based; normalize to 0-based
        # here so it matches plain PyMuPDF page indexing (doc[i]) used by
        # ocr.py and every other module in this package.
        raw_pages.append(
            Page(
                page_number=int(p.get("page_number", 1)) - 1,
                width=float(p.get("width", 0.0)),
                height=float(p.get("height", 0.0)),
                boxes=boxes,
                full_ocred=bool(p.get("full_ocred", False)),
            )
        )
    toc = [(int(lvl), str(title), int(pg)) for lvl, title, pg in toc_raw]
    return RawDocument(
        page_count=page_count,
        pages=raw_pages,
        toc=toc,
        metadata=data.get("metadata") or {},
    )


def get_toc(pdf_path: str | Path) -> list[tuple[int, str, int]]:
    with pymupdf.open(str(pdf_path)) as doc:
        return [(int(l), str(t), int(p)) for l, t, p in doc.get_toc(simple=True)]


def modal_font_size(raw: RawDocument) -> float:
    """The most common max_fontsize among 'text' boxes (proxy for body text)."""
    from collections import Counter

    counter: Counter[float] = Counter()
    for page in raw.pages:
        for box in page.boxes:
            if box.boxclass == "text" and box.max_fontsize:
                counter[round(box.max_fontsize, 1)] += 1
    if not counter:
        return 11.0
    return counter.most_common(1)[0][0]
