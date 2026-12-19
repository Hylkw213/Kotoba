"""Picks the reader for a reflowable book: EPUB or MOBI. Both readers have
the same interface, so callers only see "a book"."""

from __future__ import annotations

from pathlib import Path

from .epub_reader import EpubBook, open_epub
from .mobi_reader import MobiBook

EBOOK_SUFFIXES = frozenset({".epub", ".mobi"})


def is_ebook(path: str | Path) -> bool:
    return Path(path).suffix.lower() in EBOOK_SUFFIXES


def open_book(path: str | Path) -> EpubBook | MobiBook:
    """Opens the book at ``path`` by its suffix. Raises ``ValueError``
    (``EpubError``/``MobiError``) if it isn't readable."""
    if Path(path).suffix.lower() == ".mobi":
        return MobiBook(path)
    return open_epub(path)
