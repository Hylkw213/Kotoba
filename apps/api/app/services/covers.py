"""A book's cover thumbnail, `data/docs/<id>/cover.<ext>`: made from its source
file by `textpipe.covers`. A nice-to-have: a book without one is fine."""

from __future__ import annotations

from pathlib import Path

from app.services.recording_parts import COVER
from app.services.source_files import SOURCE_EXTENSIONS


def generate_cover(source_file_path: Path, doc_dir: Path) -> str | None:
    """Dispatches on `source_file_path`'s suffix to `textpipe.covers`
    (same pdf-vs-epub dispatch the pipeline makes), writes
    `doc_dir/cover.<ext>` if a cover was found, and returns the extension
    written (or `None` if no cover could be generated). Any stale
    `cover.*` is removed first -- extension or cover-presence can change
    between (re-)extractions of the same doc, and a leftover file from a
    previous run must not linger next to (or instead of) a fresh one.

    Shared by `generate_cover_in_worker` (used from the extraction process
    pool, by `run_extraction`), `import_preview` and
    `startup_repairs.backfill_covers` (in the worker of the one-time
    checks). `textpipe.covers`' two functions are
    already fully defensive (broad try/except, log+return `None` on any
    failure) -- nothing here needs its own try/except beyond that.
    """
    from textpipe import covers as _covers

    for stale in doc_dir.glob("cover.*"):
        try:
            stale.unlink()
        except OSError:
            pass

    suffix = source_file_path.suffix.lower()
    if suffix == ".pdf":
        result = _covers.extract_pdf_cover(source_file_path)
    elif suffix.lstrip(".") in SOURCE_EXTENSIONS:
        result = _covers.extract_epub_cover(source_file_path)
    else:
        result = None
    if result is None and (own := doc_dir / COVER).exists():
        result = own.read_bytes(), "jpg"  # the audiobook's picture
    if result is None:
        return None

    data, ext = result
    # Never (re)create the folder: the document is `ready` before its cover
    # is made, so it can be deleted in between (a "listen only" book is
    # removed for good at once), and a mkdir here left an orphan
    # `docs/<id>/` holding only the cover.
    if not doc_dir.is_dir():
        return None
    try:
        (doc_dir / f"cover.{ext}").write_bytes(data)
    except FileNotFoundError:  # deleted between the check and the write
        return None
    return ext


def generate_cover_in_worker(source_file_path: str, doc_dir: str) -> str | None:
    """Picklable wrapper around `generate_cover` for the extraction
    process pool -- cover rendering is CPU-bound like the rest of
    extraction (PDF page render / EPUB zip read + image decode), so it
    runs in a worker process rather than blocking the event loop, exactly
    like `extraction._run_pipeline_in_worker`."""
    return generate_cover(Path(source_file_path), Path(doc_dir))
