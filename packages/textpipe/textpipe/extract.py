"""PDF extraction: the ``RawDocument`` tree every later stage works on.

The tree is Page -> Box (``boxclass`` -- one of ``title``,
``section-header``, ``text``, ``list-item``, ``caption``, ``footnote``,
``table``, ``page-header``, ``page-footer``, ``picture``/``image``,
``formula`` -- plus bbox, ``max_fontsize`` and ``header_level`` 1..6 or 0)
-> Line -> Span (per-span ``text``, ``size``, ``font``, ``flags`` with bit
0 = superscript, and ``bbox``). ``layout.py``/``clean.py`` reconstruct plain
text from it themselves, which gives exact control over whitespace,
offsets and font-size heuristics. ``epub.py`` produces the same tree for
EPUBs.

For PDFs the tree is built by ``pdf_heuristic.py`` (pypdfium2 + our own
layout heuristics + Tesseract OCR for scanned pages; ADR 0026 -- it
replaced the AGPL PyMuPDF/pymupdf4llm layout model). This module keeps the
shared dataclasses and the stable public entry points (``extract_document``,
``get_toc``, ``modal_font_size``) so callers don't depend on the backend
module directly.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from pathlib import Path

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
class LineExtent:
    """Where a line's characters stand on the page, for ``positions.py``:
    the left and right edge of each character of ``Line.text`` (arrays, a
    long book has millions) and the height of the line, all in the page's
    reading frame."""

    left: array
    right: array
    top: float
    bottom: float


@dataclass
class Line:
    text: str
    bbox: tuple[float, float, float, float]
    spans: list[Span] = field(default_factory=list)
    max_size: float = 0.0
    extent: LineExtent | None = None  # None: only ``bbox`` is known


@dataclass
class Box:
    index: int
    boxclass: str
    bbox: tuple[float, float, float, float]
    max_fontsize: float | None
    header_level: int
    lines: list[Line] = field(default_factory=list)
    has_table: bool = False
    # Italic/bold parts of the box's one line of text, as (start, end,
    # "italic" | "bold"). EPUB only (emphasis.py).
    emphasis: list[tuple[int, int, str]] = field(default_factory=list)
    # Filled in by layout.py: "drop" | "skippable" | "speak"
    role: str = "speak"
    drop_reason: str | None = None
    # Only ever set when boxclass == "image" (pdf_heuristic.py/epub.py set
    # these at extraction time when they could resolve real image bytes for a
    # <img>/SVG <image>/PDF "picture" box; see each module's docstring).
    # `image_data`/`image_ext` are in-memory only -- pipeline._finalize_images
    # hashes/dedupes/downscales-if-needed/writes them and fills in
    # `image_path` (what actually ends up on Block.image_path); never
    # serialized itself.
    image_data: bytes | None = None
    image_ext: str | None = None
    image_path: str | None = None
    alt: str | None = None
    img_width: int | None = None
    img_height: int | None = None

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
    ocr_error: str | None = None  # why the page could not be OCR'd
    # Clockwise quarter turn (0/90/180/270) from the reading frame, in which
    # all boxes are given, to the page as a viewer shows it. Only a page
    # whose text runs sideways or top to bottom has one.
    turn: int = 0


@dataclass
class RawDocument:
    page_count: int
    pages: list[Page]
    toc: list[tuple[int, str, int]]  # (level, title, 1-based page)
    metadata: dict
    ocr_language: str = "eng"  # Tesseract model its scanned pages were read with


def extract_document(
    pdf_path: str | Path,
    pages: list[int] | None = None,
    use_ocr: bool = True,
    force_ocr: bool = False,
    ocr_language: str | None = None,
) -> RawDocument:
    """Extract a PDF's layout tree (see the module docstring).

    ``pages`` limits extraction to those 0-based page indices. ``use_ocr``
    OCRs pages with too little native text (scanned pages); ``force_ocr``
    OCRs every page. ``ocr_language`` is a Tesseract model name; by default
    it is detected (``ocr_language.py``). ``pipeline.py`` sets these from
    ``PipelineOptions.ocr`` ("off" -> use_ocr=False, "auto" ->
    use_ocr=True, "force" -> force_ocr=True); ``ocr.py`` then runs a
    page-level top-up pass for anything still under-texted."""
    # Imported lazily: pdf_heuristic imports this module's dataclasses.
    from . import pdf_heuristic

    return pdf_heuristic.extract_document(pdf_path, pages, use_ocr, force_ocr, ocr_language)


def get_toc(pdf_path: str | Path) -> list[tuple[int, str, int]]:
    """The PDF outline (bookmarks) as ``(level, title, 1-based page)``."""
    from . import pdf_heuristic

    return pdf_heuristic.get_toc(pdf_path)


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
