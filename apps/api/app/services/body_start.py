"""Per-document "where does the book really start" (textpipe.body_start),
stored in `documents.body_start_*` and surfaced as `Document.start_*` when
the global `settings.start_at_body` is on.

`body_start_version` NULL = not computed; a value below `BODY_START_VERSION`
= computed by an older detector. Bump the constant to force a recompute of
every book at the next startup (see `backfill`, run as a background task from
the lifespan). A computed "nothing to skip" is stored as version set with
NULL chapter/sentence ids.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any


from app.db import Database
from app.services import book_checks, shutdown
from app.services.events import GLOBAL_TOPIC

BODY_START_VERSION = 3

_log = logging.getLogger(__name__)


@dataclass
class StoredBodyStart:
    chapter_id: str | None
    sentence_id: str | None
    reason: str | None


def compute_sync(doc_dir: Path) -> StoredBodyStart:
    """Blocking: runs the detector on `doc_dir/text.json` (+ the source file
    for EPUB landmarks). Raises on unreadable input; `(None, None, None)` =
    nothing to skip."""
    from textpipe.body_start import find_body_start
    from textpipe.types import DocumentText

    from app.services.source_files import source_path

    text = DocumentText.model_validate(json.loads((doc_dir / "text.json").read_text(encoding="utf-8")))
    try:
        src: Path | None = source_path(doc_dir)
    except FileNotFoundError:
        src = None
    return resolve(text, find_body_start(text, src))


def resolve(text: Any, found: Any) -> StoredBodyStart:
    """textpipe's `BodyStart` (or None) as stored; `text` is the
    `DocumentText` that holds its block and sentences."""
    if found is None:
        return StoredBodyStart(None, None, None)
    sentence_id = found.sentence_id
    if sentence_id is None:
        # First sentence of a later block in the chapter, if any.
        by_id = {b.id: b for b in text.blocks}
        chapter = next((c for c in text.chapters if c.id == found.chapter_id), None)
        if chapter is not None and found.block_id in chapter.block_ids:
            for bid in chapter.block_ids[chapter.block_ids.index(found.block_id) :]:
                block = by_id.get(bid)
                if block is not None and block.sentences:
                    sentence_id = block.sentences[0].id
                    break
    return StoredBodyStart(found.chapter_id, sentence_id, found.reason)


async def compute(doc_dir: Path, *, in_worker: bool = False) -> StoredBodyStart:
    """Off the event loop; `in_worker`: in a worker process, for many books at
    once while the app is in use (`book_checks`). Errors are logged and mean "computed, none",
    except `book_checks.NoAnswer`, which is raised."""
    try:
        if in_worker:
            return await book_checks.run(compute_sync, doc_dir)
        return await asyncio.to_thread(compute_sync, doc_dir)
    except book_checks.NoAnswer:
        raise
    except Exception:
        _log.warning("body start detection failed for %s", doc_dir, exc_info=True)
        return StoredBodyStart(None, None, None)


async def store(db: Database, doc_id: str, result: StoredBodyStart) -> None:
    async with db.transaction() as tx:
        await tx.execute(
            "UPDATE documents SET body_start_chapter_id = ?, body_start_sentence_id = ?, "
            "body_start_reason = ?, body_start_version = ? WHERE id = ?",
            (result.chapter_id, result.sentence_id, result.reason, BODY_START_VERSION, doc_id),
        )


@book_checks.with_worker
async def backfill(db: Database, docs_dir: Path) -> int:
    """Computes the body start for every ready document whose version is
    NULL/older, one at a time. Returns the number processed."""
    cur = await db.execute(
        "SELECT id FROM documents WHERE status = 'ready' "
        "AND (body_start_version IS NULL OR body_start_version < ?)",
        (BODY_START_VERSION,),
    )
    ids = [r["id"] for r in await cur.fetchall()]
    done = 0
    for doc_id in ids:
        doc_dir = docs_dir / doc_id
        if not (doc_dir / "text.json").exists():
            continue
        try:
            result = await compute(doc_dir, in_worker=True)
        except book_checks.NoAnswer:
            if shutdown.is_shutting_down():
                break  # its worker was stopped along with us
            _log.warning("the worker looking for the start of document %s is gone; the next start tries again", doc_id)
            continue
        if shutdown.is_shutting_down():
            break  # "none" may only mean that we are being closed
        await store(db, doc_id, result)
        done += 1
        await asyncio.sleep(0)
    return done


async def run_backfill(app) -> None:
    """Lifespan background task: never raises."""
    from app.config import get_docs_dir

    try:
        n = await backfill(app.state.db, get_docs_dir())
        if n:
            _log.info("body start backfill: %d document(s)", n)
            await app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "body_start"})
    except asyncio.CancelledError:
        raise
    except Exception:
        _log.warning("body start backfill failed", exc_info=True)
