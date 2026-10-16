"""Cover-thumbnail extraction for the library grid (Calibre-shelf style
cover art) -- one small image per document, generated once at extraction
time and served by `apps/api`'s `GET /api/docs/{id}/cover`.

Both `extract_pdf_cover` and `extract_epub_cover` are defensive end to end
(a broad `try/except` around the whole body): a cover is a nice-to-have
for the library grid, never allowed to fail extraction as a whole the way
a genuinely missing/unreadable source file would. Callers (`apps/api/app/
services/extraction.py`) already treat `None` as "no cover, that's fine".

Reuses this package's existing image-handling conventions rather than
reinventing them: `extract.py::_try_attach_pdf_image`'s pymupdf pixmap-
rendering pattern for PDFs, and `epub.py`'s ebooklib manifest-resolution
helpers (`_resolve_manifest_item`, `_get_href`, `_local_tagname`,
`IMAGE_EXT_BY_MEDIA_TYPE`) for EPUBs.
"""

from __future__ import annotations

import logging
from pathlib import Path

from ebooklib import ITEM_COVER, epub
from lxml import html as lxml_html

from . import images as _images
from .epub import (
    IMAGE_EXT_BY_MEDIA_TYPE,
    _get_href,
    _local_tagname,
    _resolve_manifest_item,
    read_epub_tolerant,
)

_log = logging.getLogger(__name__)

# A library-grid tile is small (a few hundred px at most on the longer
# side even on a dense/hi-DPI layout) -- there's no benefit to shipping a
# multi-megapixel scan for something displayed at thumbnail size, so
# covers get a much tighter cap than `images.MAX_DIMENSION` (2000, used
# for images embedded *within* a document's own reading content).
COVER_MAX_DIMENSION = 480


def extract_pdf_cover(path: Path) -> tuple[bytes, str] | None:
    """Renders page 0 of the PDF at `path` to a cover thumbnail (PNG),
    downscaled via `images.downscale_if_needed`. Returns `(bytes, ext)`,
    or `None` if the PDF can't be opened, has no pages, or anything else
    goes wrong (encrypted/corrupt file, render failure).

    Opens its own `pymupdf.Document` independently of extraction's main
    pipeline (which may already have closed its own `Document` by the
    time this runs, or never opened one at all for a re-extraction from a
    cached source file) -- cheap, a single-page render is a few hundred ms
    at most.
    """
    try:
        from .extract import pdf_backend

        if pdf_backend() == "pdfium":
            data = _render_pdf_page0_pdfium(path)
            if not data:
                return None
            data, ext, _w, _h = _images.downscale_if_needed(data, "png", max_dimension=COVER_MAX_DIMENSION)
            return data, ext
        import pymupdf

        doc = pymupdf.open(str(path))
        try:
            if doc.page_count < 1:
                return None
            page = doc.load_page(0)
            pix = page.get_pixmap(dpi=110)
            data = pix.tobytes("png")
        finally:
            doc.close()
        if not data:
            return None
        data, ext, _w, _h = _images.downscale_if_needed(data, "png", max_dimension=COVER_MAX_DIMENSION)
        return data, ext
    except Exception:
        _log.warning("failed to extract PDF cover from %s", path, exc_info=True)
        return None


def _render_pdf_page0_pdfium(path: Path) -> bytes | None:
    """Page 0 at 110 dpi as PNG bytes via pypdfium2 (None if no pages)."""
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    try:
        if len(pdf) < 1:
            return None
        pil = pdf[0].render(scale=110 / 72.0).to_pil()
    finally:
        pdf.close()
    buf = io.BytesIO()
    pil.save(buf, format="PNG")
    return buf.getvalue()


def _cover_item_from_opf_meta(book: "epub.EpubBook"):
    """EPUB2-style cover declaration: `<meta name="cover"
    content="<item-id>"/>` in the OPF `<metadata>` block.

    Deliberately does NOT use `book.get_metadata("OPF", "cover")`: ebooklib
    only buckets a `<meta name="...">` element under its `name` attribute
    (`"cover"`) when the `<metadata>` element has NO default XML namespace
    in scope (`epub.EpubReader._load_metadata`'s `t.tag == default_ns +
    "meta"` check compares an un-braced string against `t.tag`, which is
    `"{ns}meta"` whenever a default namespace *is* in scope -- so it never
    matches, and the entry silently falls into a generic `"meta"` bucket
    instead). Real EPUBs commonly declare `<package xmlns="...opf...">`
    (a default namespace) at the package level, which every `<metadata>`
    child inherits -- so relying on ebooklib's own name-bucketing would
    silently miss the cover meta for a large fraction of real files.
    Instead, this scans every `(value, others)` entry ebooklib recorded
    (regardless of which bucket it landed in) for one whose raw XML
    attributes (`others`, always the full `dict(t.items())` either way)
    carry `name="cover"`, and reads `others["content"]` as the item id."""
    for tag_entries in book.metadata.values():
        for entries in tag_entries.values():
            for _value, others in entries:
                if (others or {}).get("name") != "cover":
                    continue
                item_id = others.get("content")
                if not item_id:
                    continue
                item = book.get_item_with_id(item_id)
                if item is not None:
                    return item
    return None


def _cover_item_from_manifest_property(book: "epub.EpubBook"):
    """EPUB3-style cover declaration: a manifest item with
    `properties="cover-image"` -- `ebooklib` parses that into an
    `EpubCover` item whose `get_type()` is `ebooklib.ITEM_COVER`."""
    for item in book.get_items():
        if item.get_type() == ITEM_COVER:
            return item
    return None


def _cover_item_from_first_spine_image(book: "epub.EpubBook"):
    """Last-resort fallback: the first raster image referenced (`<img
    src>` or an inline SVG's `<image xlink:href>`) by the EPUB's first
    spine CONTENT document -- covers EPUBs with no `<meta name="cover">`
    and no `cover-image` manifest property, which do exist in the wild
    (e.g. exported from tools that only ever set a guide-type "cover"
    page, no formal metadata).

    "First spine document" here means the same thing it means to
    `extract_epub`'s own `spine_items` (the EPUB nav document, and any
    non-`EpubHtml` spine entry, is never a real content page) -- NOT
    literally `book.spine[0]`, which is very often the nav document
    itself. Only that one document is consulted; if it has no image, this
    returns `None` rather than scanning forward into later chapters
    (a "cover" pulled from page 3 would be a much worse guess than no
    cover at all)."""
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or isinstance(item, epub.EpubNav) or not isinstance(item, epub.EpubHtml):
            continue
        root = lxml_html.fromstring(item.get_content())
        for el in root.iter():
            tag = _local_tagname(el)
            if tag not in ("img", "image"):
                continue
            href = _get_href(el, tag)
            candidate = _resolve_manifest_item(book, item.file_name, href)
            if candidate is not None:
                return candidate
        break  # only the first spine CONTENT document is consulted
    return None


def extract_epub_cover(path: Path) -> tuple[bytes, str] | None:
    """Finds the EPUB's designated cover image via `ebooklib`, trying
    three resolution strategies in order (see the helpers above): the OPF
    `<meta name="cover">` declaration, the EPUB3 `cover-image` manifest
    property, and finally the first raster image referenced by the first
    spine document. Returns `(item.get_content(), ext)` (downscaled via
    `images.downscale_if_needed`), or `None` if no cover can be found at
    all, or anything goes wrong (corrupt/unreadable EPUB, unresolvable
    media type, decode failure).
    """
    try:
        book = read_epub_tolerant(str(path))

        item = (
            _cover_item_from_opf_meta(book)
            or _cover_item_from_manifest_property(book)
            or _cover_item_from_first_spine_image(book)
        )
        if item is None:
            return None

        media_type = getattr(item, "media_type", "") or ""
        ext = IMAGE_EXT_BY_MEDIA_TYPE.get(media_type.lower())
        if ext is None:
            return None  # unresolvable extension (e.g. SVG -- see epub.py's module docstring)

        data = item.get_content()
        if not data:
            return None
        data, ext, _w, _h = _images.downscale_if_needed(bytes(data), ext, max_dimension=COVER_MAX_DIMENSION)
        return data, ext
    except Exception:
        _log.warning("failed to extract EPUB cover from %s", path, exc_info=True)
        return None
