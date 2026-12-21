"""Picks the reader for a reflowable book: EPUB, MOBI, plain text, Markdown
or Word. All have the same interface, so callers only see "a book"."""

from __future__ import annotations

from pathlib import Path

from .docx_reader import DocxBook, check_docx_file
from .epub_reader import EpubBook, open_epub
from .generated_book import GeneratedBook
from .markdown_reader import MarkdownBook
from .mobi_reader import MobiBook
from .text_reader import TextBook, check_text_file

_READERS = {
    ".epub": open_epub,
    ".mobi": MobiBook,
    ".txt": TextBook,
    ".md": MarkdownBook,
    ".markdown": MarkdownBook,
    ".docx": DocxBook,
}
EBOOK_SUFFIXES = frozenset(_READERS)


def is_ebook(path: str | Path) -> bool:
    return Path(path).suffix.lower() in EBOOK_SUFFIXES


# What `open_book` gives: three classes with one interface.
AnyBook = EpubBook | MobiBook | GeneratedBook


def open_book(path: str | Path) -> AnyBook:
    """Opens the book at ``path`` by its suffix. Raises ``ValueError``
    (``EpubError``/``MobiError``/``BookFileError``) if it isn't readable."""
    return _READERS.get(Path(path).suffix.lower(), open_epub)(path)


def check_file(path: str | Path) -> None:
    """A quick check of an uploaded text, Markdown or Word file, which have
    no magic bytes of their own: raises ``ValueError`` with a message for the
    user if it can't be one."""
    suffix = Path(path).suffix.lower()
    if suffix in (".txt", ".md", ".markdown"):
        check_text_file(path)
    elif suffix == ".docx":
        check_docx_file(path)
