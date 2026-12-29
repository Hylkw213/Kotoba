"""The "Read next" list: which books to read next, in the user's own order.

A book that gets finished drops out by itself. Its row stays, so marking it
unfinished puts it back in its place. A book that was already finished when it
was added is one to read again (`again`): that one drops out once its end is
reached after it was added. Trashed books are left out the same way.
"""

from __future__ import annotations

from app.db import Reads, Transaction
from app.services.own_order import reordered
from app.services.documents import now_iso

# "Finished" as the library's shelf means it (`isFinished` in the web app).
_DONE = "(d.finished = 1 OR COALESCE(d.reading_progress, 0) >= 0.99)"
_ENDED_SINCE = (
    "(COALESCE(julianday(d.finished_at) > julianday(r.added_at), 0) OR "
    "(COALESCE(d.reading_progress, 0) >= 0.99 AND COALESCE(julianday(d.last_active_at) > julianday(r.added_at), 0)))"
)
_LISTED = f"d.deleted_at IS NULL AND NOT {_ENDED_SINCE} AND (r.again = 1 OR NOT {_DONE})"


async def listed(db: Reads) -> list[str]:
    cur = await db.execute(
        "SELECT r.document_id FROM read_next r JOIN documents d ON d.id = r.document_id "
        f"WHERE {_LISTED} ORDER BY r.sort_order, r.added_at, r.document_id"
    )
    return [r["document_id"] for r in await cur.fetchall()]


async def _all(tx: Transaction) -> list[str]:
    cur = await tx.execute("SELECT document_id FROM read_next ORDER BY sort_order, added_at, document_id")
    return [r["document_id"] for r in await cur.fetchall()]


async def _write(tx: Transaction, ids: list[str]) -> None:
    for n, doc_id in enumerate(ids):
        await tx.execute("UPDATE read_next SET sort_order = ? WHERE document_id = ?", (n, doc_id))


async def put_tx(tx: Transaction, doc_id: str, position: int | None) -> None:
    """Adds the book, or moves it, to `position` in the list as it shows; at
    the end without one."""
    was_listed = doc_id in await listed(tx)
    if not was_listed:
        await tx.execute(
            "INSERT INTO read_next (document_id, added_at, again) "
            f"SELECT d.id, ?, {_DONE} FROM documents d WHERE d.id = ? "
            "ON CONFLICT(document_id) DO UPDATE SET added_at = excluded.added_at, again = excluded.again",
            (now_iso(), doc_id),
        )
    shown = [i for i in await listed(tx) if i != doc_id]
    ids = [i for i in await _all(tx) if i != doc_id]
    at = len(ids) if position is None or position >= len(shown) else ids.index(shown[position])
    await _write(tx, [*ids[:at], doc_id, *ids[at:]])


async def reorder_tx(tx: Transaction, wanted: list[str]) -> None:
    await _write(tx, reordered(await _all(tx), wanted))


async def remove_tx(tx: Transaction, doc_id: str) -> None:
    await tx.execute("DELETE FROM read_next WHERE document_id = ?", (doc_id,))


async def finished_tx(tx: Transaction, doc_id: str) -> None:
    """The user marked it as finished: also a book that was to be read again
    is done now."""
    await tx.execute("UPDATE read_next SET again = 0 WHERE document_id = ?", (doc_id,))
