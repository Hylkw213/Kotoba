"""Bibliographic metadata (title, author, series, series index) read straight from
a source file, without extracting any text.

Used by the api both on a fresh extraction and for the one-off backfill of
books that were extracted before these columns existed. Defensive end to
end: anything unreadable gives an empty result, never an exception.

* EPUB: ``<dc:creator>`` values; series from Calibre's
  ``<meta name="calibre:series" content=...>`` / ``calibre:series_index``,
  or EPUB3 ``<meta property="belongs-to-collection" id="c1">`` refined by
  ``group-position`` (and ``collection-type`` = ``series`` when given).
* MOBI: the EXTH author records (no series).
* Text, Markdown, Word: what the file itself says (no series).
* PDF: the info dictionary's ``/Title`` and ``/Author``, unless they are
  leftovers of the program that made it (``pdf_info``; no series).
"""

from __future__ import annotations

import logging
from pathlib import Path

from .ebook import AnyBook, is_ebook, open_book
from .language import one_line
from .pdf_info import pdf_author, pdf_title

_log = logging.getLogger(__name__)


def _empty() -> dict:
    return {"title": None, "authors": [], "author": None, "series": None, "series_index": None}


def _parse_index(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        value = float(str(raw).strip().replace(",", "."))
    except ValueError:
        return None
    if value != value or value < 0 or value in (float("inf"),):
        return None
    return value


def epub_series(book: AnyBook) -> tuple[str | None, float | None]:
    """``(series, index)`` from a parsed EPUB, Calibre meta first."""
    calibre_name = calibre_index = None
    for attrs, _text in book.meta_elements:
        name = attrs.get("name")
        if name == "calibre:series" and (attrs.get("content") or "").strip():
            calibre_name = one_line(attrs["content"])
        elif name == "calibre:series_index":
            calibre_index = _parse_index(attrs.get("content"))
    if calibre_name:
        return calibre_name, calibre_index

    collections: list[tuple[str | None, str]] = []  # (id, name)
    refines: dict[str, dict[str, str]] = {}
    for attrs, text in book.meta_elements:
        prop = attrs.get("property")
        if prop == "belongs-to-collection" and text:
            collections.append((attrs.get("id"), one_line(text)))
        elif prop and attrs.get("refines", "").startswith("#"):
            refines.setdefault(attrs["refines"][1:], {})[prop] = text
    # Prefer a collection explicitly typed "series"; fall back to the first.
    chosen = None
    for cid, name in collections:
        ctype = refines.get(cid or "", {}).get("collection-type", "series").lower()
        if ctype == "series":
            chosen = (cid, name)
            break
    if chosen is None:
        return None, None
    cid, name = chosen
    return name, _parse_index(refines.get(cid or "", {}).get("group-position"))


def _read_epub(path: Path) -> dict:
    out = _empty()
    with open_book(path) as book:
        out["title"] = (book.metadata_values("title") or [None])[0]
        out["authors"] = [name for v in book.metadata_values("creator") if (name := one_line(v or ""))]
        out["series"], out["series_index"] = epub_series(book)
    return out


def _read_pdf(path: Path) -> dict:
    import pypdfium2 as pdfium

    out = _empty()
    pdf = pdfium.PdfDocument(str(path))
    try:
        info = pdf.get_metadata_dict(skip_empty=True) or {}
    finally:
        pdf.close()
    out["title"] = pdf_title(info.get("Title"))
    raw = pdf_author(info.get("Author"))
    if raw:
        out["authors"] = [raw]
    return out


def read_metadata(path: str | Path) -> dict:
    """``{"title": str | None, "authors": [...], "author": "A; B" | None, "series": str | None,
    "series_index": float | None}`` for the book at ``path``."""
    path = Path(path)
    try:
        if is_ebook(path):
            out = _read_epub(path)
        else:
            out = _read_pdf(path)
    except Exception:
        _log.warning("could not read metadata from %s", path, exc_info=True)
        out = _empty()
    out["title"] = one_line(out["title"] or "") or None
    out["author"] = ", ".join(out["authors"]) or None
    if out["series"] is not None:
        out["series"] = out["series"].strip() or None
    if out["series"] is None:
        out["series_index"] = None
    return out
