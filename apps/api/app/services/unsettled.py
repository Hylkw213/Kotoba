"""`.unsettled` in a book's folder: there from before its text (chunks.json) is
replaced until its audio rows fit that text. Kotoba can be killed in between, or
the database can fail, and then rows of the old text still say `ready`. Names the
parts that changed; empty when an older version wrote it."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable
from pathlib import Path

from app.atomic_write import write_atomic
from app.db import Database
from app.services import audio_locations, audio_store, mixed_voices

_log = logging.getLogger(__name__)


def marker(doc_dir: Path) -> Path:
    return doc_dir / ".unsettled"


def parts(doc_dir: Path) -> list[str]:
    try:
        return [str(c) for c in json.loads(marker(doc_dir).read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


def mark(doc_dir: Path, changed: Iterable[str]) -> None:
    """Call it with the lock held, once it is sure that the text is replaced:
    of a book that is in order nobody would take it away. Keeps the parts that
    couldn't be settled before."""
    write_atomic(marker(doc_dir), json.dumps(list(dict.fromkeys([*parts(doc_dir), *changed]))))


def _written(doc_dir: Path) -> tuple[int, int] | None:
    """Which marker is there. Another one can name the same parts."""
    try:
        st = marker(doc_dir).stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_ino


def _remove(doc_dir: Path, settled: tuple[int, int] | None) -> None:
    """Not one that came while the older text was settled."""
    with audio_store.AUDIO_DELETE_LOCK:  # held by who replaces the text, from `mark` on
        if settled is not None and _written(doc_dir) == settled:
            marker(doc_dir).unlink(missing_ok=True)


async def settle(db: Database, doc_id: str, doc_dir: Path) -> None:
    """Never raises: `marker` says whether it worked. Not without the book's
    drive: then it is done when that is back (`audio_moves`)."""
    try:
        if await asyncio.to_thread(audio_locations.is_away, doc_dir):
            audio_locations.unsure.add(doc_id)
            return
        settled = _written(doc_dir)  # before anything is read
        if changed := parts(doc_dir):
            # It was the old text that the engine refused.
            async with db.transaction() as tx:
                await tx.executemany(
                    "DELETE FROM chunk_audio WHERE doc_id = ? AND chunk_id = ? AND status = 'failed'",
                    [(doc_id, c) for c in changed],
                )
        # The parts that changed have no audio any more, in any voice. Left
        # `ready`, a queued book counted as done without them.
        rows = await db.execute_fetchall(
            "SELECT DISTINCT engine_id, voice_id FROM chunk_audio WHERE doc_id = ?", (doc_id,)
        )
        await mixed_voices.settle_voices(db, doc_id, [(r["engine_id"], r["voice_id"]) for r in rows])
        await mixed_voices.settle_doc(db, doc_id)
        if await asyncio.to_thread(audio_locations.is_away, doc_dir):  # it went just now
            audio_locations.unsure.add(doc_id)
            return
        await asyncio.to_thread(_remove, doc_dir, settled)
    except Exception:
        _log.warning("checking the audio rows of document %s failed", doc_id, exc_info=True)
