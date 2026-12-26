"""The cover, title and author of a book that was just added, read before its
text is.

Reading a book's text takes from seconds to minutes and only a few books are
read at once (`extraction._slots`), so in a big import most books wait. What
the library shows of a book is in its file and quick to read, so it is read
first, in one process of its own: never behind the text workers, and without
the sentence model they each keep loaded.

Books take turns here too (`_turn`). The process gets one book at a time, so
a file that crashes it (pdfium is C++) only costs that book its preview.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any


from app.db import Database
from app.services.child_process import exit_with_parent
from app.services.events import GLOBAL_TOPIC, EventBus

_log = logging.getLogger(__name__)

_pool: ProcessPoolExecutor | None = None
_turn: asyncio.Lock | None = None


def close() -> None:
    """Ends the process. `extraction` calls this when it ends its own; the
    next import starts a new one."""
    global _pool, _turn
    pool, _pool, _turn = _pool, None, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


def _read_in_worker(source: str, doc_dir: str) -> dict[str, Any]:
    from textpipe.metadata import read_metadata

    from app.services.extraction import _generate_cover

    meta = read_metadata(source)
    _generate_cover(Path(source), Path(doc_dir))
    return meta


async def _read(source: Path, doc_dir: Path) -> dict[str, Any]:
    global _pool, _turn
    if _turn is None:
        _turn = asyncio.Lock()
    async with _turn:
        if _pool is None:
            _pool = ProcessPoolExecutor(
                max_workers=1, mp_context=multiprocessing.get_context("spawn"), initializer=exit_with_parent
            )
        pool = _pool
        try:
            return await asyncio.get_running_loop().run_in_executor(
                pool, _read_in_worker, str(source), str(doc_dir)
            )
        except BrokenProcessPool:
            if _pool is pool:
                _pool = None
            pool.shutdown(wait=False)
            raise


async def run(db: Database, bus: EventBus, doc_id: str, doc_dir: Path, source: Path) -> None:
    """Never raises: without a preview the book shows its file name until its
    text has been read."""
    from app.services.book_details import METADATA_VERSION

    try:
        meta = await _read(source, doc_dir)
        # Not once the text is done: the title found there is the better one.
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE documents SET title = CASE WHEN COALESCE(title_override, '') = '' "
                "THEN COALESCE(?, title) ELSE title END, "
                "author = ?, series = ?, series_index = ?, metadata_version = ? "
                "WHERE id = ? AND status IN ('uploaded', 'extracting')",
                (meta["title"], meta["author"], meta["series"], meta["series_index"], METADATA_VERSION, doc_id),
            )
        await bus.publish(GLOBAL_TOPIC, "doc.preview", {"doc_id": doc_id})
    except Exception:
        _log.warning("no preview for document %s", doc_id, exc_info=True)
