"""Reads books in again that were read in while the sentence model was still
being downloaded (`later_packages`, ADR 58). Until then they have sentences
from simple rules: good enough to read, but the voice needs the real ones, and
the rules know only English abbreviations.

One book at a time, and not one that is open or was just read (its page would be
replaced under their eyes) or exporting. A book can be opened all the while, and
keeps the text it has when this fails. The saved place, bookmarks and audio move along as
with every re-extraction (`extraction.py`)."""

from __future__ import annotations

import asyncio
import datetime
import logging

from fastapi import FastAPI

from app.config import get_docs_dir
from app.services import audio_locations, doc_language, later_packages
from app.services.documents import AlreadyExtracting, start_reextract
from app.services.extraction import QUICK_SENTENCES
from app.services.source_files import source_path

_log = logging.getLogger(__name__)

IN_USE = datetime.timedelta(minutes=5)
POLL_S = 2.0
IN_USE_POLL_S = 30.0


def _in_use(last_active_at: str | None) -> bool:
    if not last_active_at:
        return False
    try:
        then = datetime.datetime.fromisoformat(last_active_at)
    except ValueError:
        return False
    if then.tzinfo is None:
        then = then.replace(tzinfo=datetime.timezone.utc)
    return datetime.datetime.now(datetime.timezone.utc) - then < IN_USE


def _open(app: FastAPI, doc_id: str) -> bool:
    """In the window, also when it waits for the voice or nobody turns a page:
    then no place is saved. The reader listens to the book's own events."""
    return app.state.bus.has_subscribers(f"doc:{doc_id}") or app.state.scheduler.is_playing(doc_id)


def _marked() -> list[str]:
    return [p.parent.name for p in get_docs_dir().glob(f"*/{QUICK_SENTENCES}")]


async def run(app: FastAPI) -> None:
    """From when everything is there until no such book is left. Each gets one
    try per start."""
    await later_packages.wait()
    tried: set[str] = set()
    unfitted = False
    while True:
        rows = await app.state.db.execute_fetchall(
            "SELECT id, title, status, last_active_at FROM documents WHERE deleted_at IS NULL"
        )
        marked = set(await asyncio.to_thread(_marked)) - tried
        # Being read in, some of them by a process from before.
        busy = [r for r in rows if r["status"] in ("uploaded", "extracting")]
        left = [r for r in rows if r["id"] in marked and r["status"] not in ("uploaded", "extracting")]
        if unfitted and not busy:
            # The voice said which languages it speaks meanwhile, and only
            # books that were ready got one of them.
            unfitted = False
            await doc_language.run_fit_voices(app)
        if not left and not busy:
            return
        # An export reads the text while it is made.
        jobs = await app.state.db.execute_fetchall(
            "SELECT doc_id FROM jobs WHERE kind != 'extract' AND status IN ('pending', 'running')"
        )
        exporting = {j["doc_id"] for j in jobs}
        todo = [
            r for r in left
            if r["id"] not in exporting and not _open(app, r["id"]) and not _in_use(r["last_active_at"])
            and not audio_locations.away(r["id"])
        ]
        if todo and not busy:
            row = todo[0]
            tried.add(row["id"])
            try:
                await start_reextract(app, row["id"], source_path(get_docs_dir() / row["id"]), row["title"], quietly=True)
                unfitted = True
            except (AlreadyExtracting, FileNotFoundError):
                pass
            except Exception:
                _log.warning("couldn't read document %s in again", row["id"], exc_info=True)
        await asyncio.sleep(POLL_S if busy or todo else IN_USE_POLL_S)
