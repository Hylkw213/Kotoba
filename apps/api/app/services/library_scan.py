"""Library-folder import: scans a plain folder on the host filesystem for
PDF/EPUB files so they can be imported straight into this app without
re-uploading by hand -- no external catalog (no Calibre `metadata.db`, no
database of any kind), just a recursive directory walk.

Path model: `docker-compose.yml` bind-mounts the host's entire `$HOME`
read-only into the `api` container at the identical path (`${HOME}:
${HOME}:ro`) and passes the host's `$HOME` value through as `HOST_HOME`
(`config.get_host_home_dir`) -- zero user configuration, works the moment
someone types a path into Settings. `settings.library_folder_path` (a
live, user-editable Settings field) must resolve to somewhere under
`HOST_HOME`. Because the bind mount is 1:1 (host path == container path,
no prefix remapping), once `resolve_library_path` has validated a path it
can be used directly with the filesystem -- no translation needed.

Cover thumbnails are rendered on demand (`GET /api/library/books/{id}/
cover`, via `routers/library.py`) straight from the resolved file using
`textpipe.covers` -- the same machinery `app/services/extraction.py` uses
at extraction time -- rather than during `scan_library`, which only lists
files (see `scan_library`'s docstring for why).
"""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath

from pydantic import BaseModel

_log = logging.getLogger(__name__)

# Only files with one of these extensions are importable -- this app can't
# ingest anything else (see app/routers/documents.py). Matched case-
# insensitively against a file's suffix.
_IMPORTABLE_EXTENSIONS = {".pdf": "PDF", ".epub": "EPUB"}


class LibraryScanError(Exception):
    """Raised with a user-facing `.detail` message for every way library
    resolution/scanning can fail -- callers (app/routers/library.py) turn
    this straight into a 400 HTTPException."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class LibraryBook(BaseModel):
    id: str  # the file's path relative to the library folder root, e.g. "Asimov/Foundation/Foundation.epub"
    title: str
    format: str  # "PDF" or "EPUB", uppercase -- matches this app's own wire convention.
    has_cover: bool
    already_imported: bool


class LibraryBooksResponse(BaseModel):
    books: list[LibraryBook]
    total: int  # Full match count before limit/offset.


def resolve_library_path(configured_path: str, host_home: str | None) -> Path:
    """Validates `configured_path` (the Settings value) is usable and
    returns it, ready to use directly against the filesystem (the mount is
    1:1, no remapping). Raises `LibraryScanError` for every way this can
    fail -- see the module docstring for the path model.

    Unlike the earlier Calibre-catalog design this replaces, there is no
    "contains metadata.db" check -- any real directory qualifies as a
    library folder now."""
    not_mounted_msg = (
        "Library folder path must be inside your home directory (it's mounted "
        "automatically, read-only) -- paths outside $HOME aren't reachable "
        "from inside the container"
    )
    if not host_home:
        # `HOST_HOME` is always set when running via `docker compose up`
        # (docker-compose.yml passes it through) -- this only happens
        # running the api directly on the host (`uv run`), where there's
        # no container boundary to begin with, so nothing SHOULD be
        # unreachable; still, without it there's nothing to validate
        # against, so fail closed rather than silently allow anything.
        raise LibraryScanError(
            "Library folder path can't be validated -- HOST_HOME is not set "
            "(this normally only happens outside `docker compose up`)"
        )

    # `.resolve()` normalizes trailing slashes and follows symlinks on both
    # sides, so `is_relative_to` (a pure path-segment comparison, no
    # filesystem access) compares like with like. It also covers
    # `configured == home` (a path is always relative to itself).
    home = Path(host_home).resolve()
    configured = Path(configured_path).resolve()
    if not configured.is_relative_to(home):
        raise LibraryScanError(not_mounted_msg)

    if not configured.is_dir():
        raise LibraryScanError(f"{configured} is not a folder (or doesn't exist)")

    return configured


def scan_library(library_path: Path, *, q: str | None, imported_ids: set[str]) -> list[LibraryBook]:
    """Recursively walks `library_path` for `*.pdf`/`*.epub` files (case-
    insensitive extension match), returning one `LibraryBook` per file,
    sorted by title. `id` is the file's path relative to `library_path`,
    as a forward-slash string (`PurePosixPath` via `.as_posix()` -- this
    only ever runs on Linux in Docker, but explicit is safer than relying
    on `Path.__str__`'s platform-dependent separator).

    `q`, if given, case-insensitively substring-matches the title.
    `already_imported` is `id in imported_ids`.

    A broken symlink, a permission error, or any other per-entry failure
    is logged and skipped rather than failing the whole scan -- one bad
    entry in a folder with thousands of files shouldn't make the library
    unbrowsable.

    `has_cover` is always reported `True` (optimistic) rather than
    actually rendering a thumbnail for every file during a list scan --
    that would mean opening/parsing every single PDF/EPUB just to answer
    one boolean, which is far too expensive for a folder with thousands of
    files (this function is meant to be a fast rglob + stat, not a batch
    extraction run). The cover endpoint (`GET /api/library/books/{id}/
    cover`, see routers/library.py) renders on demand and 404s gracefully
    if a given file turns out to have no findable cover; the frontend
    already has a graceful `onError` fallback to a placeholder for exactly
    this case (the same shape `Document.has_cover` already uses for
    imported docs), so an occasional false-positive `has_cover` here costs
    nothing worse than one wasted request per grid tile that lacks a real
    cover.
    """
    books: list[LibraryBook] = []
    ql = q.strip().lower() if q else None

    for path in library_path.rglob("*"):
        try:
            if not path.is_file():
                continue
            ext = path.suffix.lower()
            fmt = _IMPORTABLE_EXTENSIONS.get(ext)
            if fmt is None:
                continue
            title = path.stem or "Untitled"
            if ql is not None and ql not in title.lower():
                continue
            rel_id = path.relative_to(library_path).as_posix()
        except OSError:
            # Broken symlink, permission error, or the entry vanished
            # mid-scan -- skip it, don't fail the whole library listing.
            _log.warning("skipping unreadable library entry under %s", library_path, exc_info=True)
            continue

        books.append(
            LibraryBook(
                id=rel_id,
                title=title,
                format=fmt,
                has_cover=True,
                already_imported=rel_id in imported_ids,
            )
        )

    books.sort(key=lambda b: b.title.lower())
    return books


def resolve_book_path(library_path: Path, book_id: str) -> Path:
    """Turns a `LibraryBook.id` (a relative path string, exactly as
    `scan_library` produced it) back into an absolute `Path` under
    `library_path`, validated to still be a real file actually inside
    `library_path`. Defense in depth against a crafted id containing `..`
    segments or an absolute-looking string, even though in practice ids
    only ever come from this module's own `scan_library` output. Raises
    `LibraryScanError` if the id is unsafe or doesn't resolve to a real
    file -- `routers/library.py` turns that into a 404/400."""
    if not book_id or PurePosixPath(book_id).is_absolute():
        raise LibraryScanError(f"invalid library book id {book_id!r}")

    candidate = (library_path / book_id).resolve()
    if not candidate.is_relative_to(library_path.resolve()):
        raise LibraryScanError(f"invalid library book id {book_id!r}")
    if not candidate.is_file():
        raise LibraryScanError(f"library book {book_id!r} not found")

    return candidate
