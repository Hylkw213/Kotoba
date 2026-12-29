"""`documents.text_damaged`: the book's text is a bad scan (textpipe.damage),
so the reader can say that it isn't Kotoba that reads it wrong. Set by every
extraction; `run_backfill` does the books from before the column."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from app.db import Database
from app.services import extraction_pool
from app.services.events import GLOBAL_TOPIC

_log = logging.getLogger(__name__)


def _check_sync(doc_dir: Path) -> bool:
    from textpipe.damage import is_damaged

    text = json.loads((doc_dir / "text.json").read_text(encoding="utf-8"))
    return is_damaged(b.get("text") or "" for b in text["blocks"])


async def backfill(db: Database, docs_dir: Path) -> int:
    """Checks every ready book not checked yet. Returns how many are damaged.
    In a worker process: in a thread it would share Python's lock with every
    database query, which then takes seconds (each row waits for it)."""
    rows = await db.execute_fetchall("SELECT id FROM documents WHERE status = 'ready' AND text_damaged IS NULL")
    found = 0
    for doc_id in [r["id"] for r in rows]:
        if not (docs_dir / doc_id / "text.json").exists():
            continue
        try:
            damaged = await extraction_pool.run_in_pool(_check_sync, docs_dir / doc_id)
        except Exception:
            _log.warning("checking the text of document %s failed", doc_id, exc_info=True)
            damaged = False
        async with db.transaction() as tx:
            # Not over what an extraction found meanwhile.
            await tx.execute(
                "UPDATE documents SET text_damaged = ? WHERE id = ? AND text_damaged IS NULL", (int(damaged), doc_id)
            )
        found += damaged
    return found


async def run_backfill(app) -> None:
    """Lifespan background task: never raises."""
    from app.config import get_docs_dir

    try:
        if await backfill(app.state.db, get_docs_dir()):
            await app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "text_damage"})
    except Exception:
        _log.warning("text damage backfill failed", exc_info=True)
