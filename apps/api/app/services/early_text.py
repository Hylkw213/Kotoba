"""Books that can already be read and played while the rest of their text is
still being prepared (#73).

A long book's first import hands over its first chapters early (textpipe's
`EarlyText`). The document stays `extracting`, so everything that needs the
whole book (exports, downloads, library sync, the phone) keeps waiting for
`ready`; only `Document.readable` tells the reader it can open it.

In memory on purpose: after a restart the import starts over
(`requeue_interrupted_extractions`) and opens the book again.
"""

from __future__ import annotations

_open: set[str] = set()


def opened(doc_id: str) -> None:
    _open.add(doc_id)


def closed(doc_id: str) -> None:
    """The text is complete, or the import failed."""
    _open.discard(doc_id)


def is_open(doc_id: str) -> bool:
    return doc_id in _open


def shows_open(row) -> bool:
    """Whether this `documents` row may be shown as open (`Document.readable`).

    `opened` comes only after the row is updated with the first chapters'
    title and language, but a row read just before that commit can still be
    turned into a `Document` after it: then it must not say the book is open,
    or the reader gets an open book with no language (#260). That update
    writes `language_version`, which is NULL on a first import until then."""
    return is_open(row["id"]) and row["language_version"] is not None
