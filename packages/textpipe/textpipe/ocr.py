"""Scanned-page detection and Tesseract OCR via PyMuPDF.

Detection: a page is "scanned" if its layout-extracted text (excluding
picture/formula boxes) is under 50 characters, or its "picture" boxes cover
more than 80% of the page area.

OCR: ``page.get_textpage_ocr(full=True, dpi=300, language="eng")`` (PyMuPDF's
Tesseract integration) run per page in a ``ProcessPoolExecutor`` — this is
the approach that reliably works here (pymupdf4llm's own hybrid OCR path
also runs Tesseract under the hood via the same PyMuPDF binding, so calling
it directly gives us the identical text with a simpler, page-parallel
control surface for the "auto/force/off" toggle).

OCR'd pages have their box list replaced with a single synthetic "text" box
spanning the page, one line per non-empty OCR'd text line; the regular
layout/clean/structure passes then run over it exactly as for real pages.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from .extract import Box, Line, Page, RawDocument
from .types import PipelineOptions

_SCAN_MIN_CHARS = 50
_SCAN_IMAGE_COVERAGE = 0.8


def page_text_length(page: Page) -> int:
    return sum(len(b.raw_text) for b in page.boxes if b.boxclass not in ("picture", "formula"))


def page_image_coverage(page: Page) -> float:
    area = page.width * page.height
    if area <= 0:
        return 0.0
    covered = 0.0
    for b in page.boxes:
        if b.boxclass == "picture":
            x0, y0, x1, y1 = b.bbox
            covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return min(covered / area, 1.0)


def is_scanned_page(page: Page) -> bool:
    return page_text_length(page) < _SCAN_MIN_CHARS or page_image_coverage(page) > _SCAN_IMAGE_COVERAGE


def detect_scanned_pages(raw: RawDocument) -> list[int]:
    return [p.page_number for p in raw.pages if is_scanned_page(p)]


def detect_scanned_pages_pdf(pdf_path: str | Path) -> list[int]:
    """Cheap, pre-extraction scanned-page detection directly against the
    PDF's native text/image layers (plain PyMuPDF, no layout ML inference).

    Used for the "scanned pages" report and as the fallback-OCR trigger
    list — since pymupdf4llm's own layout pass runs with ``use_ocr=True``
    by default and already fills in OCR'd text internally for such pages
    (see extract.py's docstring), by the time ``RawDocument`` boxes exist
    they typically already have text and ``is_scanned_page`` on them would
    (correctly, but unhelpfully for reporting) say "not scanned" anymore.
    """
    from .extract import pdf_backend

    if pdf_backend() == "pdfium":
        return _detect_scanned_pages_pdfium(pdf_path)
    import pymupdf

    scanned: list[int] = []
    with pymupdf.open(str(pdf_path)) as doc:
        for page in doc:
            text_len = len(page.get_text().strip())
            rect = page.rect
            area = rect.width * rect.height
            covered = 0.0
            if area > 0:
                for img in page.get_image_info():
                    bbox = img.get("bbox")
                    if not bbox:
                        continue
                    x0, y0, x1, y1 = bbox
                    covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
            coverage = min(covered / area, 1.0) if area > 0 else 0.0
            if text_len < _SCAN_MIN_CHARS or coverage > _SCAN_IMAGE_COVERAGE:
                scanned.append(page.number)
    return scanned


def _detect_scanned_pages_pdfium(pdf_path: str | Path) -> list[int]:
    """pypdfium2 twin of the PyMuPDF detection above (same thresholds):
    native text-layer length and raster-image coverage per page."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as R

    scanned: list[int] = []
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        for pi in range(len(pdf)):
            page = pdf[pi]
            tp = page.get_textpage()
            text_len = len(tp.get_text_range().strip())
            tp.close()
            w, h = page.get_size()
            area = w * h
            covered = 0.0
            for obj in page.get_objects(filter=[R.FPDF_PAGEOBJ_IMAGE], max_depth=3):
                x0, y0, x1, y1 = obj.get_bounds()
                covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
            coverage = min(covered / area, 1.0) if area > 0 else 0.0
            if text_len < _SCAN_MIN_CHARS or coverage > _SCAN_IMAGE_COVERAGE:
                scanned.append(pi)
    finally:
        pdf.close()
    return scanned


def _ocr_one_page(args: tuple[str, int, int, str]) -> tuple[int, str]:
    pdf_path, page_index, dpi, lang = args
    from .extract import pdf_backend

    if pdf_backend() == "pdfium":
        import pypdfium2 as pdfium
        import pytesseract

        pdf = pdfium.PdfDocument(pdf_path)
        try:
            img = pdf[page_index].render(scale=dpi / 72.0, grayscale=True).to_pil()
        finally:
            pdf.close()
        return page_index, pytesseract.image_to_string(img, lang=lang)
    import pymupdf

    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        tp = page.get_textpage_ocr(flags=0, full=True, dpi=dpi, language=lang)
        text = page.get_text(textpage=tp)
    return page_index, text


def ocr_pages(
    pdf_path: str | Path,
    page_indices: list[int],
    dpi: int = 300,
    lang: str = "eng",
    max_workers: int = 4,
) -> dict[int, str]:
    if not page_indices:
        return {}
    pdf_path = str(pdf_path)
    results: dict[int, str] = {}
    workers = min(max_workers, max(1, len(page_indices)))
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futures = {
            ex.submit(_ocr_one_page, (pdf_path, pi, dpi, lang)): pi for pi in page_indices
        }
        for fut in as_completed(futures):
            page_index, text = fut.result()
            results[page_index] = text
    return results


def apply_ocr_results(raw: RawDocument, ocr_texts: dict[int, str]) -> None:
    by_page = {p.page_number: p for p in raw.pages}
    for page_index, text in ocr_texts.items():
        page = by_page.get(page_index)
        if page is None:
            continue
        lines = [
            Line(text=t.strip(), bbox=(0.0, 0.0, page.width, page.height), spans=[], max_size=0.0)
            for t in text.splitlines()
            if t.strip()
        ]
        if not lines:
            continue
        synthetic = Box(
            index=0,
            boxclass="text",
            bbox=(0.0, 0.0, page.width, page.height),
            max_fontsize=None,
            header_level=0,
            lines=lines,
        )
        page.boxes = [synthetic]


def run_ocr_if_needed(pdf_path: str | Path, raw: RawDocument, opts: PipelineOptions) -> list[int]:
    """Reports which pages are scanned and tops up OCR for any that
    ``extract_document``'s own ``use_ocr``/``force_ocr`` pass (pymupdf4llm's
    internal hybrid OCR) didn't already fill in. Mutates raw in place.
    Returns the list of page indices considered scanned (for reporting),
    regardless of whether a top-up OCR pass was needed."""
    if opts.ocr == "off":
        return []
    if opts.ocr == "force":
        reported = [p.page_number for p in raw.pages]
    else:
        reported = detect_scanned_pages_pdf(pdf_path)
    still_needed = [
        pi for pi in reported if pi < len(raw.pages) and is_scanned_page(raw.pages[pi])
    ]
    if still_needed:
        results = ocr_pages(pdf_path, still_needed)
        apply_ocr_results(raw, results)
    return reported
