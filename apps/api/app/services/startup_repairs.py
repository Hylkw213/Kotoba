"""What `app.startup` brings up to date in the stored books at every start: titles
and covers before the app opens, and chunks from before a change in how they are
made while it is in use. Each is idempotent. Reading every book's text at every start took seconds with a big
library, so `_Checked` keeps which files were found in order.

Title backfill: `documents.title` used to be set once, at upload, to the
filename stem, and never touched again -- see `resolve_title` for the fix
(applied going forward inside `run_extraction`). `backfill_titles`, called
once from `app.main`'s lifespan right after the DB opens, applies the same
rule retroactively to already-`ready` docs whose title still equals their
filename stem, using each doc's already-written `text.json` (no need to
re-run extraction). It's idempotent: a doc whose title has already been
updated (by this backfill or by a later `run_extraction`) no longer
matches the "title == stem" condition, so re-running it is a no-op.
It also repairs the older "title literally became the string 'source'"
bug (`textpipe.pipeline._guess_title` used to fall back to
`Path(pdf_path).stem`, and the API always ran extraction against the
stored copy `data/docs/<id>/source.pdf`) by resetting such docs' titles
to their real filename stem; also idempotent (a repaired doc's title no
longer equals "source", unless its real filename actually is
"source.pdf", in which case there's nothing to repair).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import textpipe

from app.atomic_write import temp_beside, write_atomic
from app.config import get_docs_dir
from app.db import Database
from app.services import audio_store, book_checks, chunk_store, mixed_voices, pronunciation, shutdown, text_checks
from app.services.covers import generate_cover
from app.services.extraction import resolve_title
from app.services.source_files import filename_name, source_path


_log = logging.getLogger(__name__)


def _rules() -> str | None:
    """Changes when the code that decides what a book's text should be does:
    all of it is read, so nobody has to remember a version number. None when
    there is no source to read."""
    here = Path(__file__).resolve().parent
    files = [
        *sorted(Path(textpipe.__file__).resolve().parent.glob("*.py")),
        *(here / f for f in ("startup_repairs.py", "extraction.py", "source_files.py", "pronunciation.py")),
        here.parent / "pronunciation_names.txt",
    ]
    digest = hashlib.sha256()
    try:
        for f in files:
            digest.update(f.read_bytes())
    except OSError:
        return None
    return digest.hexdigest()


class _Checked:
    """`docs/.checked-<name>.json`: the files that needed nothing, by their
    size and time. A file that is different now (read in again, restored from a
    backup, written by another version of Kotoba) is looked at again, and all of
    them are when `_rules` changes. Losing it only costs the time to look."""

    def __init__(self, docs_dir: Path, name: str) -> None:
        self._path = docs_dir / f".checked-{name}.json"
        self._rules = _rules()
        self._now: dict[str, Any] = {}
        self._before: dict[str, Any] = {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if self._rules is not None and data["rules"] == self._rules:
                self._before = dict(data["files"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    @staticmethod
    def stamp(path: Path, *also: Any) -> list[Any]:
        """Take it before reading the file. `also`: what else the answer
        depends on. Raises OSError."""
        return [*chunk_store.stamp(path), *also]

    def was_fine(self, doc_id: str, stamp: list[Any]) -> bool:
        if self._before.get(doc_id) != stamp:
            return False
        self._now[doc_id] = stamp
        return True

    def fine(self, doc_id: str, stamp: list[Any]) -> None:
        self._now[doc_id] = stamp

    def save(self, *, complete: bool = True) -> None:
        """`complete=False`: stopped halfway, so the books it didn't get to
        keep what was known about them."""
        if not complete:
            self._now = {**self._before, **self._now}
        if self._rules is None or self._now == self._before:
            return
        try:
            write_atomic(self._path, json.dumps({"rules": self._rules, "files": self._now}))
        except OSError:
            _log.warning("couldn't keep which books were checked", exc_info=True)


async def backfill_titles(db: Database, docs_dir: Path) -> int:
    """One-off, idempotent backfill for docs extracted before `resolve_title`
    started being applied in `run_extraction`: for every `ready` doc whose
    title still equals its filename stem, re-derive the title from its
    already-written `data/docs/<id>/text.json` (no re-extraction needed).
    A PDF's leftover title ("Microsoft Word - 10000.doc", from before
    `textpipe.pdf_info`) becomes the filename stem. A title the user typed stays, or comes back.
    Called once at app startup (see `app.main`'s lifespan). Returns the
    number of documents updated, purely so the caller can log it."""
    from textpipe.pdf_info import pdf_title

    cur = await db.execute("SELECT id, title, filename, title_override FROM documents WHERE status = 'ready'")
    rows = await cur.fetchall()
    new_titles: list[tuple[str, str, str]] = []  # (new, id, old)
    checked = _Checked(docs_dir, "titles")
    for row in rows:
        doc_id, title, filename = row["id"], row["title"], row["filename"]
        stem = filename_name(filename).stem or "Untitled"
        if row["title_override"]:
            # Typed by the user, so it is the title. It can equal the filename
            # too: "Keep the folder tidy" renames the file to it, and
            # this backfill once took that for a book without a real title.
            if title != row["title_override"]:
                new_titles.append((row["title_override"], doc_id, title))
            continue
        if title == "source" and stem != "source":
            # Repair the on-disk-stem bug: `_guess_title` used to fall back
            # to `Path(pdf_path).stem`, and the API always ran it on the
            # stored copy `data/docs/<id>/source.pdf` -- so any doc with no
            # metadata/heading title got the literal title "source"
            # regardless of its real filename. There's no real extracted
            # title to recover here (text.json's own "title" field carries
            # the same stale "source" value), so just use the filename stem.
            new_titles.append((stem, doc_id, title))
            continue
        is_pdf = filename_name(filename).suffix.lower() == ".pdf"
        if is_pdf and title != stem:
            cleaned = pdf_title(title) or stem
            if cleaned != title:
                new_titles.append((cleaned, doc_id, title))
                continue
        if title != stem:
            continue  # already has a real title (either updated already, or user-set)
        text_path = docs_dir / doc_id / "text.json"
        try:
            stamp = checked.stamp(text_path, title, filename)
            if checked.was_fine(doc_id, stamp):
                continue
            extracted_title = json.loads(text_path.read_text(encoding="utf-8")).get("title", "")
        except (OSError, ValueError):
            continue
        if is_pdf:
            extracted_title = pdf_title(extracted_title)
        new_title = resolve_title(title, extracted_title)
        if new_title != title:
            new_titles.append((new_title, doc_id, title))
        else:
            checked.fine(doc_id, stamp)
    checked.save()
    if new_titles:
        async with db.transaction() as tx:
            await tx.executemany("UPDATE documents SET title = ? WHERE id = ? AND title = ?", new_titles)
    return len(new_titles)


async def backfill_covers(db: Database, docs_dir: Path) -> int:
    """One-off, idempotent backfill for docs whose directory predates the
    cover-thumbnail feature: for every document row, generates
    `data/docs/<id>/cover.<ext>` from its already-stored `source.pdf`/
    `source.epub` if one doesn't already exist. Called once at app
    startup (see `app.main`'s lifespan), right after `backfill_titles` --
    deliberately BEFORE `extraction_pool.init_pool()` runs, so unlike
    `run_extraction`'s own cover generation (which always goes through the
    extraction process pool), this calls `generate_cover` directly,
    synchronously, in-process. That's fine: this is a startup-only cost,
    a doc that already has a cover skips almost for free (one `Path.glob`
    call, no textpipe import even needed), and a single page render / EPUB
    image fetch is only a few hundred ms (see `textpipe.covers`).

    Idempotent the same way `backfill_titles` is: a doc that already has a
    `cover.*` file (generated by this backfill, or by a normal
    `run_extraction`) is skipped, so re-running this is a no-op for it.
    Best-effort per doc -- a missing/unreadable source file, or a source
    with no findable cover, just skips that doc; never raises. Returns the
    number of covers actually generated, matching `backfill_titles`'s
    return-count convention."""
    # Unfinished imports get theirs from `import_preview`.
    cur = await db.execute("SELECT id FROM documents WHERE status NOT IN ('uploaded', 'extracting')")
    rows = await cur.fetchall()
    generated = 0
    for row in rows:
        doc_id = row["id"]
        doc_dir = docs_dir / doc_id
        if any(doc_dir.glob("cover.*")):
            continue
        try:
            src = source_path(doc_dir)
        except FileNotFoundError:
            continue
        if generate_cover(src, doc_dir) is not None:
            generated += 1
    return generated


def _repair_sync(path: Path, book_language: str | None, out: Path) -> list[str] | None:
    """Writes the chunks of the book at `path` as they should be to `out`.
    The ids of those with another text or hash than now; None when all is in order
    (nothing written). Up to seconds for a long book, all in a worker process:
    a thread would hold up every database query meanwhile."""
    from textpipe.normalize import (
        fix_apostrophes,
        fix_regnal_numerals,
        is_english,
        normalize,
        reads_otherwise,
    )

    fixes = (fix_apostrophes, fix_regnal_numerals)
    # Dash rewrites ("Sykes–Picot" -> "Sykes-Picot", "1914–18" -> "... to ...")
    # can't be applied to already-normalized text (the dash was long since
    # turned into ", "), so chunks whose DISPLAY text has an unspaced dash
    # between letters or digits are re-normalized from `text`. normalize() is
    # deterministic, so this is idempotent, and timings.py requires
    # normalize(text) == normalized_text anyway.
    dash_re = re.compile(
        r"(?<=[^\W_])[\u2012\u2013\u2015\u2212](?=[^\W_])|(?<=\d)-(?=\d)"
    )
    # The same goes for a number glued to the letter before it: "H2O" used to
    # become "Htwo O", which no longer shows where the number was.
    # And for the rules that came later (money, fractions, minus, "St."): `reads_otherwise`.
    glued_number_re = re.compile(r"[^\W\d_][$]?\d")
    chunks = json.loads(path.read_text(encoding="utf-8"))
    changed: list[str] = []
    tagged = False
    for c in chunks:
        nt = c.get("normalized_text")
        if not isinstance(nt, str):
            continue
        src = c.get("text")
        renormalize = False
        if "language" not in c:
            c["language"] = book_language
            renormalize = not is_english(book_language)
            tagged = True  # saved, but its audio still fits
        fixed = nt
        if is_english(c["language"]):
            for fix in fixes:
                fixed = fix(fixed)
        if isinstance(src, str) and (renormalize or dash_re.search(src) or glued_number_re.search(src) or reads_otherwise(src, c["language"])):
            fixed = normalize(src, c["language"]).text
        want = pronunciation.chunk_hash(fixed)
        if fixed != nt or c.get("text_hash") != want:
            c["normalized_text"] = fixed
            c["text_hash"] = want
            changed.append(c["id"])
    if not changed and not tagged:
        return None
    chunk_store.write_file_sync(out, chunks)
    return changed


def _unsettled(path: Path) -> Path:
    """There from before a book's text is replaced until its audio rows fit that
    text: Kotoba can be killed in between. Names the parts that changed; empty
    when an older version wrote it."""
    return path.with_name(".unsettled")


def _unsettled_parts(path: Path) -> list[str]:
    try:
        return [str(c) for c in json.loads(_unsettled(path).read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


async def _put_chunks(
    db: Database, doc_id: str, path: Path, stamp: list[Any], out: Path, *, changed: list[str]
) -> None:
    @contextmanager
    def lock() -> Iterator[None]:
        with chunk_store.unless_changed(path, stamp, audio_store.AUDIO_DELETE_LOCK):
            if changed:  # only now is it sure that the text is replaced
                # With those of a run that couldn't correct the rows.
                parts = dict.fromkeys([*_unsettled_parts(path), *changed])
                write_atomic(_unsettled(path), json.dumps(list(parts)))
            yield

    await asyncio.to_thread(chunk_store.put_file_sync, path.parent, out, lock=lock())
    if changed:
        await _settle(db, doc_id, path)


async def _settle(db: Database, doc_id: str, path: Path) -> None:
    """Never raises: `_unsettled` says whether it worked."""
    try:
        if parts := _unsettled_parts(path):
            # It was the old text that the engine refused.
            async with db.transaction() as tx:
                await tx.executemany(
                    "DELETE FROM chunk_audio WHERE doc_id = ? AND chunk_id = ? AND status = 'failed'",
                    [(doc_id, c) for c in parts],
                )
        # The parts that changed have no audio any more, in any voice. Left
        # `ready`, a queued book counted as done without them.
        rows = await db.execute_fetchall(
            "SELECT DISTINCT engine_id, voice_id FROM chunk_audio WHERE doc_id = ?", (doc_id,)
        )
        await mixed_voices.settle_voices(db, doc_id, [(r["engine_id"], r["voice_id"]) for r in rows])
        await mixed_voices.settle_doc(db, doc_id)
        _unsettled(path).unlink(missing_ok=True)
    except Exception:
        _log.warning("checking the audio rows of document %s failed", doc_id, exc_info=True)


@book_checks.with_worker
async def backfill_normalization_fixes(
    db: Database, docs_dir: Path, *, on_changed: Callable[[str], None] | None = None
) -> int:
    """Idempotent repair of stored chunks after textpipe / pronunciation
    changes. For every chunk it (1) applies each fix in `fixes` to
    `normalized_text` (apostrophe lookalikes between letters, which Kokoro's
    G2P spells out letter by letter; regnal Roman numerals, "Henry VIII" ->
    "Henry the Eighth") and (2) recomputes `text_hash` with
    `pronunciation.chunk_hash` -- sha256 of the normalized text, plus the
    pronunciation version for chunks containing a name the Kokoro names layer
    pronounces differently. Chunks whose text or hash changes lazily read as
    pending (cached audio is keyed by the sidecar's `text_hash` vs the
    chunk's current one: `audio_store.status()` / `_chunk_ready`), so exactly
    those, and only those, are re-synthesized when next requested or
    scheduled; a chunk currently being streamed keeps its open file.

    A chunk stored before chunks recorded their language gets the book's
    language; in a book that isn't English it is then re-normalized from
    `text`, which leaves numbers, years and times as written instead of
    spelled out in English (`textpipe.normalize`). The English-only fixes
    are applied to English (or unknown-language) chunks only.

    Runs while the app is in use: 80 long books take half a minute after an
    update, and nothing in the reader needs it. The books most likely to be
    opened go first, and before them those someone waits for (`text_checks`). The
    work is done in a worker process, and `on_changed(doc_id)` is called for each
    book whose spoken text changed.

    Idempotent: every fix is a pure function whose output it leaves alone,
    and the hash is a pure function of the text; a doc with nothing to change
    is skipped after one JSON read, and not read again (`_Checked`).
    `chunks.json` is rewritten atomically, and never over a change made in the
    meantime: that book is checked again. Best-effort per doc.
    Returns the number of chunks changed."""
    with text_checks.new_round() as books:  # before anything else can run
        return await _check_books(db, docs_dir, books, on_changed)


_READ_IN = "status NOT IN ('uploaded', 'extracting')"
CHECK_TRIES = 5  # for a book that something else keeps writing


async def _check_book(db: Database, doc_id: str, path: Path, checked: _Checked) -> int:
    """How many of its parts are spoken differently now. Raises when it
    couldn't be checked."""
    if _unsettled(path).exists():
        await _settle(db, doc_id, path)
    died = False
    for _ in range(CHECK_TRIES):
        stamp = checked.stamp(path)
        if checked.was_fine(doc_id, stamp):
            return 0
        # As it is now: the user can have chosen another one since the start.
        rows = list(await db.execute_fetchall(
            f"SELECT COALESCE(language_override, language) AS language FROM documents WHERE id = ? AND {_READ_IN}",
            (doc_id,),
        ))
        if not rows:
            return 0
        with temp_beside(path) as out:
            try:
                changed = await book_checks.run(_repair_sync, path, rows[0]["language"], out)
            except book_checks.NoAnswer:
                if died or shutdown.is_shutting_down():
                    raise
                died = True  # once more: the computer can have been short of memory
                continue
            if changed is None:
                checked.fine(doc_id, stamp)
                return 0
            try:
                # Also when Kotoba closes: the next start finds nothing to
                # change in this book, and leaves its rows as they are.
                await mixed_voices.finish(_put_chunks(db, doc_id, path, stamp, out, changed=changed))
            except chunk_store.ChangedMeanwhile:
                continue  # who waits for this book must not get the old text
            return len(changed)
    raise chunk_store.ChangedMeanwhile(f"written {CHECK_TRIES} times during its check")


async def _check_books(
    db: Database, docs_dir: Path, books: text_checks.Round, on_changed: Callable[[str], None] | None
) -> int:
    rows = await db.execute_fetchall(
        # One that is read in (again) now gets today's text anyway.
        f"SELECT id FROM documents WHERE {_READ_IN} "
        "ORDER BY queue_position IS NULL, last_active_at IS NULL, last_active_at DESC"
    )
    changed_total = 0
    complete = False
    checked = await asyncio.to_thread(_Checked, docs_dir, "chunks")
    try:
        for row in books.in_turn(rows):
            doc_id, path = row["id"], docs_dir / row["id"] / "chunks.json"
            try:
                changed = await _check_book(db, doc_id, path, checked)
            except FileNotFoundError:  # deleted
                continue
            except Exception:
                if shutdown.is_shutting_down():
                    return changed_total  # its worker was stopped along with us
                # Also a book that takes its worker process down. Nobody waits
                # for it any more, but it doesn't count as checked either.
                books.failed(doc_id)
                _log.warning("bringing the spoken text of document %s up to date failed", doc_id, exc_info=True)
                continue
            if _unsettled(path).exists():
                books.failed(doc_id)  # rows of the old text can still say `ready`
            if changed:
                changed_total += changed
                if on_changed is not None:
                    on_changed(doc_id)
        complete = True
    finally:
        # Also when Kotoba is closed halfway: the next start goes on from here.
        checked.save(complete=complete)
    return changed_total


async def run_normalization_fixes(app: Any) -> None:
    """Background task of the api (`app.startup`): never raises."""
    try:
        n = await backfill_normalization_fixes(
            app.state.db, get_docs_dir(), on_changed=app.state.scheduler.text_changed
        )
        if n:
            _log.info("spoken text brought up to date: %d part(s)", n)
    except Exception:
        _log.warning("bringing the books' spoken text up to date failed", exc_info=True)
    if not shutdown.is_shutting_down():
        try:
            # What was prepared already couldn't leave the queue before this.
            # Also when the check failed: nobody waits for it any more.
            await app.state.scheduler.complete_finished_queued_docs()
        except Exception:
            _log.warning("looking for prepared books in the queue failed", exc_info=True)
