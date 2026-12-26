"""Library-folder auto-import ("sync"): scans a plain folder on the host
filesystem for PDF/EPUB/MOBI files so they can be pulled straight into this
app's document library with no manual per-book step -- no external
catalog (no Calibre `metadata.db`, no database of any kind), just a
recursive directory walk. See `app/services/library_sync.py` for what
actually turns a scanned file into a `documents` row.

Path model: `docker-compose.yml` bind-mounts the host's entire `$HOME`
read-write into the `api` container at the identical path (`${HOME}:
${HOME}:rw` -- read-write since `app/services/trash.py`'s recycle-bin
purge needs to actually delete a library book's source file) and passes
the host's `$HOME` value through as `HOST_HOME` (`config.get_host_home_dir`)
-- zero user configuration, works the moment someone types a path into
Settings. `settings.library_folder_path` (a live, user-editable Settings
field) must resolve to somewhere under `HOST_HOME`. Because the bind
mount is 1:1 (host path == container path, no prefix remapping), once
`resolve_library_path`/`resolve_book_path` have validated a path it can
be used directly with the filesystem -- no translation needed. The mount
being whole-`$HOME`-wide doesn't mean the app writes anywhere in it: every
write/delete goes through `resolve_book_path`, which only ever returns a
path already validated to sit under the *configured* library folder.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath

_log = logging.getLogger(__name__)

# Only files with one of these extensions are importable -- this app can't
# ingest anything else (see app/routers/documents.py). Matched case-
# insensitively against a file's suffix.
_IMPORTABLE_EXTENSIONS = {".pdf", ".epub", ".mobi", ".docx", ".md", ".markdown", ".txt"}
# Best first: what is imported of a book that is there in several formats.
# Not .pdf: next to an EPUB it has always been imported as well.
_FORMAT_ORDER = (".epub", ".mobi", ".docx", ".md", ".markdown", ".txt")
# Formats that are also used for all kinds of files that aren't books.
_DOCUMENT_EXTENSIONS = {".docx", ".md", ".markdown", ".txt"}


class LibraryScanError(Exception):
    """Raised with a user-facing `.detail` message for every way library
    resolution/scanning can fail -- callers (app/services/library_sync.py,
    app/routers/library.py, app/routers/settings.py) turn this straight
    into a 400 HTTPException."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class LibraryUnreachable(LibraryScanError):
    """The library folder doesn't answer: a network share that hangs
    (Wi-Fi gone, NAS asleep) or has dropped (ENOTCONN, EIO). Raised by
    `services/library_io.py`, which runs every call on the folder; the
    router turns it into a 503 instead of a 400 (#251)."""

    def __init__(self, folder: Path | str) -> None:
        super().__init__(f"The library folder {folder} isn't answering (network share?)")
        self.folder = str(folder)


def resolve_library_path(configured_path: str, host_home: str | None, *, windows: bool = sys.platform == "win32") -> Path:
    """Validates `configured_path` (the Settings value) is usable and
    returns it, ready to use directly against the filesystem (the mount is
    1:1, no remapping). Raises `LibraryScanError` for every way this can
    fail -- see the module docstring for the path model.

    Unlike the earlier Calibre-catalog design this replaces, there is no
    "contains metadata.db" check -- any real directory qualifies as a
    library folder now."""
    not_mounted_msg = (
        "Library folder path must be inside your home directory -- Kotoba "
        "only reads books from under $HOME"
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
    # Windows: refuse UNC (`\\server\share`, `//server/share`) and device
    # (`\\.\...`, `\\?\...`) paths before anything touches the filesystem.
    # `.resolve()` below opens the path, and for a UNC path that's an SMB
    # connection to the named host -- which then tries NTLM, i.e. hands the
    # user's password hash to whatever server the path names. None of these
    # can be under home anyway.
    if windows and _is_unc_or_device(configured_path):
        raise LibraryScanError(not_mounted_msg)
    # No file system takes a NUL in a path; `.resolve()` would raise a
    # ValueError for it, a 500 instead of a message (#203).
    if "\0" in configured_path:
        raise LibraryScanError("Library folder path can't contain a NUL character")
    home = Path(host_home).resolve()
    # A leading `~` means the *host's* home (the one that's mounted), not
    # the container's -- so expand it against HOST_HOME by hand rather
    # than via `Path.expanduser()`, which would read the container's $HOME.
    # On Windows `~\Books` is the natural spelling too.
    if configured_path == "~" or configured_path.startswith("~/") or (windows and configured_path.startswith("~\\")):
        configured_path = str(Path(host_home) / configured_path[2:])
    configured = Path(configured_path).resolve()
    if not configured.is_relative_to(home):
        raise LibraryScanError(not_mounted_msg)

    if not configured.is_dir():
        raise LibraryScanError(f"{configured} is not a folder (or doesn't exist)")

    return configured


def _is_unc_or_device(configured_path: str) -> bool:
    """True for a Windows path naming a network share or a device namespace:
    anything starting with two slashes or backslashes (`\\\\server\\share`,
    `//server/share`, `\\\\?\\...`, `\\\\.\\...`). Pure string check, no I/O."""
    return configured_path[:2].replace("/", "\\") == "\\\\"


def _long_path(p: Path) -> Path:
    """On Windows, `p` as an extended-length path (`\\\\?\\C:\\...`,
    `\\\\?\\UNC\\server\\...`), which Windows' file APIs accept past 260
    characters even with `LongPathsEnabled` off, its default -- without it
    a book in a deep folder is silently invisible. Elsewhere `p` as is."""
    if sys.platform != "win32":
        return p
    s = os.path.abspath(str(p))
    if s.startswith("\\\\?\\"):
        return Path(s)
    if s.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + s[2:])
    return Path("\\\\?\\" + s)


def _is_clutter(book_id: str) -> bool:
    path = PurePosixPath(book_id)
    return path.suffix.lower() in _DOCUMENT_EXTENSIONS and (
        path.name.startswith(("~$", ".")) or any(part.startswith(".") for part in path.parts[:-1])
    )


def _without_duplicates(ids: list[str]) -> list[str]:
    formats: dict[str, set[str]] = {}
    for i in ids:
        path = PurePosixPath(i)
        formats.setdefault(str(path.with_suffix("")), set()).add(path.suffix.lower())

    def is_best(book_id: str) -> bool:
        path = PurePosixPath(book_id)
        suffix = path.suffix.lower()
        others = formats[str(path.with_suffix(""))]
        if suffix in _DOCUMENT_EXTENSIONS and ".pdf" in others:
            return False
        if suffix not in _FORMAT_ORDER:
            return True
        return not others.intersection(_FORMAT_ORDER[: _FORMAT_ORDER.index(suffix)])

    return [i for i in ids if is_best(i)]


def scan_library(library_path: Path, *, progress: Callable[[], None] | None = None) -> list[str]:
    """Recursively walks `library_path` for files with an `_IMPORTABLE_EXTENSIONS` name (case-
    insensitive extension match), returning each file's path relative to
    `library_path` as a forward-slash string (`PurePosixPath.as_posix()`
    via `.relative_to()` -- this only ever runs on Linux in Docker, but
    explicit is safer than relying on `Path.__str__`'s platform-dependent
    separator), sorted case-insensitively.

    Of files with the same name next to each other, only the best format is
    listed (`_FORMAT_ORDER`): Calibre keeps a book's formats side by side, and
    it is the same book twice. A text, Markdown or Word file next to a PDF of
    the same name is left out too, and so are those in a hidden folder
    (`.obsidian`, `.git`) and the `~$name.docx` Word keeps of an open file.

    A broken symlink, a permission error, or any other per-entry failure is
    logged and skipped rather than failing the whole scan -- one bad entry
    in a folder with thousands of files shouldn't abort a sync
    (`app/services/library_sync.py::sync_library`).

    `progress`, when given, is called for every folder: the sync runs this
    through `services/library_io.py`, which takes that as a sign of life.
    """
    ids: list[str] = []
    # Not `rglob`: it skips symlinked folders but follows NTFS junctions,
    # so on Windows a junction pointing back up the tree listed every book
    # once per level (and sync imported the duplicates). Junctions are now
    # skipped like symlinked folders; a symlink to a file still counts.
    root = _long_path(library_path)
    stack = [root]
    while stack:
        folder = stack.pop()
        if progress is not None:
            progress()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            _log.warning("skipping unreadable library folder %s", folder, exc_info=True)
            continue
        for entry in entries:
            try:
                if entry.is_junction():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                    continue
                if not entry.is_file():
                    continue
                if Path(entry.name).suffix.lower() not in _IMPORTABLE_EXTENSIONS:
                    continue
                ids.append(Path(entry.path).relative_to(root).as_posix())
            except OSError:
                # Broken symlink, permission error, or the entry vanished
                # mid-scan -- skip it, don't fail the whole scan.
                _log.warning("skipping unreadable library entry under %s", library_path, exc_info=True)
                continue

    ids = _without_duplicates([i for i in ids if not _is_clutter(i)])
    ids.sort(key=str.lower)
    return ids


def resolve_book_path(library_path: Path, book_id: str, *, windows: bool = sys.platform == "win32") -> Path:
    """Turns a relative-path id (exactly as `scan_library` produced it)
    back into an absolute `Path` under `library_path`, validated to still
    be a real file actually inside `library_path`. Defense in depth
    against a crafted id containing `..` segments or an absolute-looking
    string, even though in practice ids only ever come from this module's
    own `scan_library` output. Raises `LibraryScanError` if the id is
    unsafe or doesn't resolve to a real file."""
    # Ids are POSIX-style relative paths. On Windows also refuse anything with
    # a Windows anchor (`C:`, `\\server\share`, a leading `\`): joining one
    # replaces `library_path`, and realpath() of a UNC path is an SMB
    # connection to that host. (On Linux `C:notes.pdf` is a legal name.)
    if not book_id or PurePosixPath(book_id).is_absolute() or (windows and PureWindowsPath(book_id).anchor):
        raise LibraryScanError(f"invalid library book id {book_id!r}")

    # Extended-length on Windows (see `_long_path`), so a deep book resolves.
    candidate = Path(os.path.realpath(_long_path(library_path / book_id)))
    if not candidate.is_relative_to(Path(os.path.realpath(_long_path(library_path)))):
        raise LibraryScanError(f"invalid library book id {book_id!r}")
    if not candidate.is_file():
        raise LibraryScanError(f"library book {book_id!r} not found")

    return candidate
