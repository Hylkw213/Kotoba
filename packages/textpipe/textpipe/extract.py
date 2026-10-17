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
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

# SPIKE: PyMuPDF/pymupdf4llm are AGPL-3.0 and are being replaced by the
# permissive pypdfium2 + heuristics backend in ``pdf_heuristic.py``. The old
# path stays selectable for diffing: TEXTPIPE_PDF_BACKEND=pymupdf4llm. Its
# imports are lazy so the package works with PyMuPDF uninstalled.
PDF_BACKEND_ENV = "TEXTPIPE_PDF_BACKEND"


def pdf_backend() -> str:
    return (os.environ.get(PDF_BACKEND_ENV) or "pdfium").strip().lower()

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
    # Only ever set when boxclass == "image" (extract.py/epub.py set these
    # at extraction time when they could resolve real image bytes for a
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


@dataclass
class RawDocument:
    page_count: int
    pages: list[Page]
    toc: list[tuple[int, str, int]]  # (level, title, 1-based page)
    metadata: dict


# "picture" boxes smaller than this (in PDF points -- close enough to
# pixels at the common 72dpi baseline for a "is this even worth speaking
# of/embedding" cutoff) in either dimension are decorations (rules,
# bullets, tiny icons), not real figures -- never embedded.
_MIN_PICTURE_DIM = 60.0


def _try_attach_pdf_image(box: "Box", doc, page) -> None:
    """Mutates `box` in place: if a real, embeddable image can be found for
    this "picture" box's bbox, sets boxclass="image" plus image_data/
    image_ext/img_width/img_height. Otherwise leaves the box untouched (it
    stays boxclass="picture", which `layout.DROP_CLASSES` drops as before).

    Two extraction strategies, per the plan:
    1. A single embedded XObject whose own bbox on the page overlaps this
       box's bbox well (IoU > 0.6, and no other embedded image overlaps
       almost as well -- i.e. an unambiguous one-box-one-image match):
       extract those original bytes verbatim via `doc.extract_image`
       (keeps the source format, no re-encoding).
    2. Otherwise, render the box's own clip rect at a fixed 110dpi -- covers
       vector art, multi-image composites, and anything else that isn't a
       clean single-XObject match.
    """
    import pymupdf

    x0, y0, x1, y1 = box.bbox
    width, height = x1 - x0, y1 - y0
    if width < _MIN_PICTURE_DIM or height < _MIN_PICTURE_DIM:
        return

    box_rect = pymupdf.Rect(box.bbox)
    best_xref: int | None = None
    best_iou = 0.0
    second_best_iou = 0.0
    try:
        image_infos = page.get_image_info(xrefs=True)
    except Exception:
        image_infos = []
    for info in image_infos:
        xref = info.get("xref") or 0
        if not xref:
            continue
        img_rect = pymupdf.Rect(info.get("bbox") or (0, 0, 0, 0))
        inter = box_rect & img_rect
        union_area = box_rect.get_area() + img_rect.get_area() - inter.get_area()
        iou = (inter.get_area() / union_area) if union_area > 0 else 0.0
        if iou > best_iou:
            second_best_iou = best_iou
            best_iou = iou
            best_xref = xref
        elif iou > second_best_iou:
            second_best_iou = iou

    data: bytes | None = None
    ext = "png"
    if best_xref is not None and best_iou > 0.6 and second_best_iou < 0.4:
        try:
            extracted = doc.extract_image(best_xref)
            data = extracted.get("image")
            ext = (extracted.get("ext") or "png").lower()
        except Exception:
            data = None

    if data is None:
        try:
            pix = page.get_pixmap(clip=box_rect, dpi=110)
            data = pix.tobytes("png")
            ext = "png"
        except Exception:
            return

    if not data:
        return

    from . import images as _images

    data, ext, w, h = _images.downscale_if_needed(data, ext)
    if not data:
        return
    box.boxclass = "image"
    box.image_data = data
    box.image_ext = ext
    box.img_width = w or None
    box.img_height = h or None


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


def _box_from_dict(
    index: int,
    b: dict,
    *,
    doc=None,
    page=None,
    full_ocred: bool = False,
) -> Box:
    lines = [_line_from_dict(l) for l in (b.get("textlines") or [])]
    box = Box(
        index=index,
        boxclass=b.get("boxclass", "text"),
        bbox=tuple(b.get("bbox") if "bbox" in b else (b["x0"], b["y0"], b["x1"], b["y1"])),
        max_fontsize=b.get("max_fontsize"),
        header_level=int(b.get("header_level") or 0),
        lines=lines,
        has_table=b.get("table") is not None,
    )
    # A "picture" box on a fully-OCR'd page is (almost always) the whole
    # rasterized page itself, not a real embedded figure -- never try to
    # extract/embed it (see module docstring / CLAUDE.md's image-handling
    # notes).
    if box.boxclass == "picture" and doc is not None and page is not None and not full_ocred:
        _try_attach_pdf_image(box, doc, page)
    return box


def extract_document(
    pdf_path: str | Path,
    pages: list[int] | None = None,
    use_ocr: bool = True,
    force_ocr: bool = False,
    ocr_language: str = "eng",
    backend: str | None = None,
) -> RawDocument:
    """Dispatch to the selected PDF backend (``backend`` argument, else
    $TEXTPIPE_PDF_BACKEND, else "pdfium")."""
    backend = (backend or pdf_backend()).lower()
    if backend == "pymupdf4llm":
        return _extract_document_pymupdf4llm(pdf_path, pages, use_ocr, force_ocr, ocr_language)
    if backend == "pdfium":
        from . import pdf_heuristic

        return pdf_heuristic.extract_document(pdf_path, pages, use_ocr, force_ocr, ocr_language)
    raise ValueError(f"unknown PDF backend: {backend!r}")


def _extract_document_pymupdf4llm(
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
    import pymupdf
    import pymupdf4llm

    pdf_path = str(pdf_path)
    pdf_lang: str | None = None
    with pymupdf.open(pdf_path) as doc:
        toc_raw = doc.get_toc(simple=True)  # [[level, title, page], ...] 1-based page
        page_count = doc.page_count

        # Try to extract /Lang from PDF catalog while doc is open
        try:
            lang_entry = doc.xref_get_key(doc.pdf_catalog(), "Lang")
            if lang_entry:
                typ, val = lang_entry
                if typ == "string" and val:
                    # Strip surrounding parens/quotes if present
                    lang_str = str(val).strip("()")
                    if lang_str:
                        pdf_lang = lang_str
        except Exception:
            # If PDF is malformed or doesn't support xref_get_key, just skip
            pass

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
            # pymupdf4llm's own JSON numbers pages 1-based; normalize to
            # 0-based here so it matches plain PyMuPDF page indexing
            # (doc[i]) used by ocr.py and every other module in this
            # package -- also needed below to look up the real `pymupdf.
            # Page` object for image extraction while `doc` is still open.
            page_number = int(p.get("page_number", 1)) - 1
            full_ocred = bool(p.get("full_ocred", False))
            pdf_page = doc[page_number] if 0 <= page_number < doc.page_count else None
            boxes = [
                _box_from_dict(i, b, doc=doc, page=pdf_page, full_ocred=full_ocred)
                for i, b in enumerate(p.get("boxes") or [])
            ]
            raw_pages.append(
                Page(
                    page_number=page_number,
                    width=float(p.get("width", 0.0)),
                    height=float(p.get("height", 0.0)),
                    boxes=boxes,
                    full_ocred=full_ocred,
                )
            )
    toc = [(int(lvl), str(title), int(pg)) for lvl, title, pg in toc_raw]
    metadata = dict(data.get("metadata") or {})
    metadata["format"] = "pdf"

    # Add PDF /Lang if we extracted it
    if pdf_lang:
        metadata["language"] = pdf_lang

    return RawDocument(
        page_count=page_count,
        pages=raw_pages,
        toc=toc,
        metadata=metadata,
    )


def get_toc(pdf_path: str | Path) -> list[tuple[int, str, int]]:
    if pdf_backend() == "pdfium":
        from . import pdf_heuristic

        return pdf_heuristic.get_toc(pdf_path)
    import pymupdf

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
