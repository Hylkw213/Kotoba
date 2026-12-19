"""Base for the readers of formats that aren't a container of HTML files:
plain text, Markdown and Word. Each turns its file into the few kinds of
HTML that ``epub.py`` understands and presents that as a book, with the
interface of ``EpubBook``; so chapters, footnotes, tables, italics and the
skip switches work as they do for an EPUB.

There is no table of contents: every ``<h1>``-``<h3>`` becomes a chapter
(``structure.from_heading_boxes``). A new content document starts at each
``<h1>``/``<h2>``, which is what the reader counts as a section.
"""

from __future__ import annotations

from pathlib import Path

from .epub_reader import MAX_ENTRY_BYTES, ManifestItem, TocEntry

_XHTML = "application/xhtml+xml"

# On a <pre>: a code listing, shown but never read aloud. The <pre> of a real
# EPUB doesn't have it, and is read (it is often verse or a letter).
CODE_CLASS = "kotoba-code"

# Not allowed in HTML/XML, and never meant to be read.
_REMOVED = dict.fromkeys(
    [*(c for c in range(0x20) if chr(c) not in "\t\n\f\r"), 0x7F, 0xFEFF, 0xFFFE, 0xFFFF]
)


class BookFileError(ValueError):
    """The file can't be read; the message is meant for the user."""


def remove_control_chars(text: str) -> str:
    return text.translate(_REMOVED)


def read_limited(path: str | Path) -> bytes:
    with open(path, "rb") as f:
        data = f.read(MAX_ENTRY_BYTES + 1)
    if len(data) > MAX_ENTRY_BYTES:
        raise BookFileError(f"This file is too large (over {MAX_ENTRY_BYTES // (1024 * 1024)} MB of text)")
    return data


class GeneratedBook:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.items: list[ManifestItem] = []
        self.spine: list[tuple[ManifestItem, bool]] = []
        self.toc: list[TocEntry] = []
        self.guide: dict[str, str] = {}
        self.opf_path = "book.opf"
        self.meta_elements: list[tuple[dict[str, str], str]] = []
        self.cover_meta_ids: list[str] = []
        self.dc: dict[str, list[str]] = {}
        # Without a title of its own, the book is named after its file, not
        # after its first heading ("CHAPTER I").
        self.title_from_headings = False
        self._parts: list[list[str]] = [[]]
        self._data: dict[str, bytes] = {}

    # -- for the readers -----------------------------------------------------

    def add(self, html: str) -> None:
        self._parts[-1].append(html)

    def add_heading(self, level: int, html: str) -> None:
        if level <= 2 and self._parts[-1]:
            self._parts.append([])
        level = min(level, 6)
        self.add(f"<h{level}>{html}</h{level}>")

    def finish(self) -> None:
        for i, part in enumerate(self._parts):
            path = f"part{i}.xhtml"
            item = ManifestItem(f"part{i}", path, _XHTML, frozenset())
            body = "\n".join(part)
            self._data[path] = f"<html><head></head><body>{body}</body></html>".encode()
            self.items.append(item)
            self.spine.append((item, True))
        self._parts = [[]]

    # -- EpubBook's interface ------------------------------------------------

    def close(self) -> None:
        pass

    def __enter__(self) -> "GeneratedBook":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def has_member(self, name: str) -> bool:
        return name in self._data

    def read_member(self, name: str, *, limit: int | None = None, strict: bool = False) -> bytes | None:
        return self._data.get(name)

    def read(self, item: ManifestItem) -> bytes:
        return self._data.get(item.path, b"")

    def get_item_with_id(self, item_id: str) -> ManifestItem | None:
        return next((i for i in self.items if i.id == item_id), None)

    def get_item_with_path(self, path: str) -> ManifestItem | None:
        return next((i for i in self.items if i.path == path), None)

    def metadata_values(self, name: str) -> list[str]:
        return self.dc.get(name, [])
