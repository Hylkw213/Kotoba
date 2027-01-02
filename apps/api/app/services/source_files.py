"""A book's source file: which format it is, what it is called, and where the
stored copy (`data/docs/<id>/source.<ext>`) is."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath

SOURCE_EXTENSIONS = ("pdf", "epub", "mobi", "docx", "md", "txt")


def source_extension(filename: str) -> str:
    """The format a file's name claims, as its `source.<ext>` is called."""
    ext = filename_name(filename).suffix.lower().lstrip(".")
    return "md" if ext == "markdown" else ext


# Enough of a file's start to tell the formats with magic bytes apart: a PDF
# starts with "%PDF", a zip (EPUB, Word) with "PK", and a MOBI is a Palm
# database whose type and creator follow a 60-byte header.
SNIFF_BYTES = 68


def sniff_head(head: bytes) -> str | None:
    """What a file's first `SNIFF_BYTES` say it is: "pdf", "mobi", "zip"
    (an EPUB or a Word document: `sniff_zip` tells which) or `None` (text,
    or something not supported)."""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head[60:68] == b"BOOKMOBI":
        return "mobi"
    return None


def sniff_zip(path: Path) -> str | None:
    """"epub" or "docx" for a zip, by what it holds; `None` for any other
    zip, or one that can't be read."""
    import zipfile

    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
    except (OSError, zipfile.BadZipFile):
        return None
    if "mimetype" in names or "META-INF/container.xml" in names:
        return "epub"
    if "word/document.xml" in names:
        return "docx"
    return None


def sniff_format(path: Path) -> str | None:
    """A file's format by its content rather than its name (#204): an EPUB
    called `.pdf` is an EPUB. `None` when the content doesn't say (text and
    Markdown have no magic bytes) or the file can't be read."""
    try:
        with path.open("rb") as f:
            head = f.read(SNIFF_BYTES)
    except OSError:
        return None
    kind = sniff_head(head)
    return sniff_zip(path) if kind == "zip" else kind


def source_path(doc_dir: Path) -> Path:
    """Returns the doc's stored source file -- `source.<ext>`,
    whichever of `SOURCE_EXTENSIONS` exists on disk -- so every call site that used
    to hardcode `source.pdf` (upload, reextract, backfill, export) can
    support every input format without duplicating this lookup. Raises
    `FileNotFoundError` if none exists (a doc dir that was never fully
    written, or was deleted out from under a concurrent request)."""
    for ext in SOURCE_EXTENSIONS:
        candidate = doc_dir / f"source.{ext}"
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"no source file in {doc_dir}")


def filename_name(filename: str) -> PurePosixPath:
    """An uploaded file's name as a path with no directory or drive: the
    part after the last `/` or `\\`, read the same way on every OS. A
    `Path(filename)` on Windows would read `a:b.pdf` as drive `a:` plus
    `b.pdf` (titling the book "b")."""
    return PurePosixPath(filename.replace("\\", "/").rsplit("/", 1)[-1])


def title_from_filename(filename: str) -> str:
    """What to call a book until (or unless) its file says. Names with a
    ` -- ` separated catalogue entry ("Title_ Subtitle -- Author -- 2017 --
    Publisher -- ...") keep the title only, and an underscore that stands for
    a character file names can't have is put back: "Rome_ Climate" is "Rome:
    Climate". A name without spaces is left alone. A line break or tab in the
    name is a space."""
    stem = re.sub(r"\s*[\n\r\t\v\f]\s*", " ", filename_name(filename).stem)
    title = stem
    if " " in title:
        parts = re.split(r"\s+--\s+", title)
        if len(parts) >= 3:
            title = parts[0]
        title = re.sub(r"(?<=\w)_(?= )", ":", title)
        title = re.sub(r"(?<=\w)_s\b", "'s", title)
        title = title.strip(" _")
    return title or stem or "Untitled"


def file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def same_content(path: Path, other: Path | tuple[int, str]) -> bool:
    """Whether `path` holds exactly the bytes of `other`: a document's stored
    copy of the book, or the `(size, SHA-256)` of one (`stored_identity`).
    Sizes first, so a different file is mostly told apart without reading it.
    Raises `OSError` when either file can't be read."""
    size = path.stat().st_size
    if isinstance(other, Path):
        return other.stat().st_size == size and file_sha256(path) == file_sha256(other)
    return other[0] == size and file_sha256(path) == other[1]


def stored_identity(stored: Path) -> tuple[int, str]:
    """`(size, SHA-256)` of a document's stored copy, for `library_ignored`."""
    return stored.stat().st_size, file_sha256(stored)
