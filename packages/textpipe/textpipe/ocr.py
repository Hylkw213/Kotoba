"""Scanned-page detection and Tesseract OCR (pypdfium2 render + tesseract).

Detection: a page is "scanned" if its layout-extracted text (excluding
picture/formula boxes) is under 50 characters while a picture, outlines or an
unreadable font can hold more (``short_page_has_its_text``), or its "picture"
boxes cover more than 80% of the page area.

OCR: the page rendered by pypdfium2 at 300 dpi (grayscale) and passed to
Tesseract via ``textpipe.tesseract`` (stdin/stdout, no temp files), one page per task in a
``ProcessPoolExecutor``. This is a top-up pass: ``pdf_heuristic`` already
OCRs scanned pages during extraction when Tesseract is available, so this
only fills in pages that are still under-texted afterwards.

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
# A scanned page with less native text than this has a stamp or a running
# head, not a text layer (~10 times as much is a full page).
_SPARSE_TEXT_CHARS = 200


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


def needs_ocr_retry(page: Page) -> bool:
    """True for a page that still lacks its text: next to nothing on it, or
    a scan whose OCR failed and that has no real text layer to fall back on
    (a library's "Digitised by ..." stamp used to hide that)."""
    if is_scanned_page(page):
        return True
    return page.ocr_error is not None and page_text_length(page) < _SPARSE_TEXT_CHARS


def detect_scanned_pages_pdf(pdf_path: str | Path) -> list[int]:
    """Cheap scanned-page detection directly against the PDF's native
    text/image layers (no layout pass): a page is scanned if its native
    text layer is under ``_SCAN_MIN_CHARS`` characters (and the page has
    something else that can hold its text) or raster images
    cover more than ``_SCAN_IMAGE_COVERAGE`` of it.

    Used for the "scanned pages" report and as the top-up OCR trigger
    list -- since ``extract_document`` already OCRs such pages itself
    (``use_ocr=True``), by the time ``RawDocument`` boxes exist they
    typically already have text and ``is_scanned_page`` on them would
    (correctly, but unhelpfully for reporting) say "not scanned" anymore.
    """
    import pypdfium2 as pdfium

    from .pdf_heuristic import page_image_coverage as _pdfium_image_coverage
    from .pdf_heuristic import short_page_has_its_text

    scanned: list[int] = []
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        for pi in range(len(pdf)):
            page = pdf[pi]
            tp = page.get_textpage()
            text_len = len(tp.get_text_range().strip())
            tp.close()
            coverage = _pdfium_image_coverage(page)
            if coverage > _SCAN_IMAGE_COVERAGE or (
                text_len < _SCAN_MIN_CHARS and not short_page_has_its_text(page, coverage)
            ):
                scanned.append(pi)
            page.close()  # or pdfium keeps its decoded images
    finally:
        pdf.close()
    return scanned


def _ocr_one_page(args: tuple[str, int, int, str]) -> tuple[int, str]:
    pdf_path, page_index, dpi, lang = args
    import pypdfium2 as pdfium

    from textpipe import tesseract

    pdf = pdfium.PdfDocument(pdf_path)
    try:
        img = pdf[page_index].render(scale=dpi / 72.0, grayscale=True).to_pil()  # pyright: ignore[reportArgumentType] -- takes a float; the type is guessed from its default
    finally:
        pdf.close()
    return page_index, tesseract.image_to_string(img, lang)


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
    ``extract_document``'s own ``use_ocr``/``force_ocr`` pass didn't
    already fill in (e.g. its OCR attempt failed for a page). Mutates raw in place.
    Raises if that fails too: a book that is silently missing pages is worse
    than an import that says what is wrong.
    Returns the list of page indices considered scanned (for reporting),
    regardless of whether a top-up OCR pass was needed."""
    if opts.ocr == "off":
        return []
    if opts.ocr == "force":
        reported = [p.page_number for p in raw.pages]
    else:
        reported = detect_scanned_pages_pdf(pdf_path)
    still_needed = [
        pi for pi in reported if pi < len(raw.pages) and needs_ocr_retry(raw.pages[pi])
    ]
    if still_needed:
        results = ocr_pages(pdf_path, still_needed, lang=raw.ocr_language)
        apply_ocr_results(raw, results)
    return reported
