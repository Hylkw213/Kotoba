"""Cover-thumbnail extraction for the library grid (Calibre-shelf style
cover art) -- one small image per document, generated once at extraction
time and served by `apps/api`'s `GET /api/docs/{id}/cover`.

Both `extract_pdf_cover` and `extract_epub_cover` are defensive end to end
(a broad `try/except` around the whole body): a cover is a nice-to-have
for the library grid, never allowed to fail extraction as a whole the way
a genuinely missing/unreadable source file would. Callers (`apps/api/app/
services/extraction.py`) already treat `None` as "no cover, that's fine".

Reuses this package's existing image-handling conventions rather than
reinventing them: a pypdfium2 page render at 110 dpi for PDFs (the same
resolution `pdf_heuristic._attach_image` renders figures at), and `epub.py`'s manifest-resolution helpers
(`_resolve_manifest_item`, `_get_href`, `_local_tagname`,
`IMAGE_EXT_BY_MEDIA_TYPE`) plus `epub_reader.resolve_href` for EPUBs.
"""

from __future__ import annotations

import logging
from pathlib import Path

from . import images as _images
from .ebook import AnyBook, open_book
from .epub import (
    IMAGE_EXT_BY_MEDIA_TYPE,
    _get_href,
    _local_tagname,
    _resolve_manifest_item,
    spine_content_items,
)
from .epub_reader import ManifestItem, parse_html_document, resolve_href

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

    Opens its own `pypdfium2.PdfDocument` independently of extraction's
    main pipeline (which may already have closed its own document by the
    time this runs, or never opened one at all for a re-extraction from a
    cached source file) -- cheap, a single-page render is a few hundred ms
    at most.
    """
    try:
        data = _render_pdf_page0(path)
        if not data:
            return None
        data, ext, _w, _h = _images.downscale_if_needed(data, "png", max_dimension=COVER_MAX_DIMENSION)
        return data, ext
    except Exception:
        _log.warning("failed to extract PDF cover from %s", path, exc_info=True)
        return None


def _render_pdf_page0(path: Path) -> bytes | None:
    """Page 0 at 110 dpi as PNG bytes via pypdfium2 (None if no pages)."""
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    try:
        if len(pdf) < 1:
            return None
        pil = pdf[0].render(scale=110 / 72.0).to_pil()  # pyright: ignore[reportArgumentType] -- takes a float; the type is guessed from its default
    finally:
        pdf.close()
    buf = io.BytesIO()
    pil.save(buf, format="PNG")
    return buf.getvalue()


def _cover_item_from_opf_meta(book: AnyBook) -> ManifestItem | None:
    """EPUB2-style cover declaration: `<meta name="cover"
    content="<item-id>"/>` in the OPF `<metadata>` block (matched by
    local name, whatever namespace prefix -- or default namespace -- the
    OPF uses; see `epub_reader.EpubBook._load_metadata`). The first
    declaration naming a real manifest item wins."""
    for item_id in book.cover_meta_ids:
        item = book.get_item_with_id(item_id)
        if item is not None:
            return item
    return None


def _cover_item_from_manifest_property(book: AnyBook) -> ManifestItem | None:
    """EPUB3-style cover declaration: a manifest item with
    `properties="cover-image"`."""
    for item in book.items:
        if item.is_cover_image:
            return item
    return None


def _first_image_in_document(book: AnyBook, item: ManifestItem) -> ManifestItem | None:
    """Parses the content document `item` and returns the manifest item
    for the first raster image it references (`<img src>` or an inline
    SVG's `<image xlink:href>`), or `None` if it references none (or its
    content can't be read/parsed). Shared by `_cover_item_from_guide`'s
    "guide href points at an XHTML cover page" case and
    `_cover_item_from_first_spine_image` below -- same scan, two different
    sources for which document to scan."""
    data = book.read(item)
    if not data.strip():
        return None
    root = parse_html_document(data)
    for el in root.iter():
        tag = _local_tagname(el)
        if tag not in ("img", "image"):
            continue
        href = _get_href(el, tag)
        candidate = _resolve_manifest_item(book, item.path, href)
        if candidate is not None:
            return candidate
    return None


def _cover_item_from_guide(book: AnyBook) -> ManifestItem | None:
    """EPUB2-style cover declaration via the OPF `<guide><reference
    type="cover" href="..."/></guide>` -- an explicit authored statement
    of which page is the cover, so it outranks the first-spine-image guess
    below, but ranks below both formal metadata declarations above (a
    book can carry a stale/approximate guide alongside a correct EPUB3
    `cover-image` property).

    The href resolves (against the OPF, like any manifest href) to either
    a raster image manifest item directly, or -- the common case -- an
    XHTML "cover page" wrapper document, which is scanned in turn via
    `_first_image_in_document` for its first raster image. `None` for no
    `type="cover"` guide reference, or one whose href is dangling/
    unresolvable."""
    href = book.guide.get("cover")
    if not href:
        return None
    image_item = _resolve_manifest_item(book, book.opf_path, href)
    if image_item is not None:
        return image_item
    resolved = resolve_href(book.opf_path, href)
    if resolved is None:
        return None
    page_item = book.get_item_with_path(resolved[0])
    if page_item is None:
        return None
    return _first_image_in_document(book, page_item)


def _cover_item_from_first_spine_image(book: AnyBook) -> ManifestItem | None:
    """Last-resort fallback: the first raster image referenced by the
    EPUB's first spine CONTENT document -- covers EPUBs with no `<meta
    name="cover">`, no `cover-image` manifest property, and no `<guide>`
    cover reference either, which do exist in the wild (minimal/malformed
    EPUBs with no cover declaration of any kind).

    "First spine document" here means the same thing it means to
    `extract_epub`'s own `spine_items` (`epub.spine_content_items`: the
    EPUB nav document is never a real content page) -- NOT literally
    `book.spine[0]`, which is very often the nav document itself. Only
    that one document is consulted; if it has no image, this returns
    `None` rather than scanning forward into later chapters (a "cover"
    pulled from page 3 would be a much worse guess than no cover at
    all)."""
    items = spine_content_items(book)
    if not items:
        return None
    return _first_image_in_document(book, items[0])


def extract_epub_cover(path: Path) -> tuple[bytes, str] | None:
    """Finds the EPUB's (or MOBI's) designated cover image, trying four resolution
    strategies in order (see the helpers above): the OPF `<meta
    name="cover">` declaration, the EPUB3 `cover-image` manifest property,
    the OPF `<guide>` `type="cover"` reference, and finally the first
    raster image referenced by the first spine document. Returns `(bytes,
    ext)` (downscaled via `images.downscale_if_needed`), or `None` if no
    cover can be found at all, or anything goes wrong (corrupt/unreadable
    EPUB, unresolvable media type, decode failure).
    """
    try:
        with open_book(path) as book:
            item = (
                _cover_item_from_opf_meta(book)
                or _cover_item_from_manifest_property(book)
                or _cover_item_from_guide(book)
                or _cover_item_from_first_spine_image(book)
            )
            if item is None:
                return None

            ext = IMAGE_EXT_BY_MEDIA_TYPE.get(item.media_type)
            if ext is None:
                return None  # unresolvable extension (e.g. SVG -- see epub.py's module docstring)

            data = book.read(item)
        if not data:
            return None
        data, ext, _w, _h = _images.downscale_if_needed(bytes(data), ext, max_dimension=COVER_MAX_DIMENSION)
        return data, ext
    except Exception:
        _log.warning("failed to extract EPUB cover from %s", path, exc_info=True)
        return None
