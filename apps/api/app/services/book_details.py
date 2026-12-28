"""Author / series metadata ("Group by author / series", listening plan #8).

Detected values (`documents.author/series/series_index`) come from the
source file via `textpipe.metadata.read_metadata` -- on every new
extraction, and for books extracted earlier through the one-off
`backfill`, which re-reads only the metadata from the stored source file.
The user's manual fixes live in the `*_override` columns, so a re-extract
(which rewrites only the detected ones) never loses them.

Override conventions (see schema.sql): NULL = use the detected value;
'' (text) / -1 (series_index_override) = cleared on purpose.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any


from app.db import Database
from app.services.source_files import source_path

_log = logging.getLogger(__name__)

METADATA_VERSION = 1
CLEARED_INDEX = -1.0


def _text(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def effective(row) -> dict[str, Any]:
    """The values to show/sort by: override when set, else detected."""
    keys = row.keys()

    def pick(name: str) -> str | None:
        override = row[f"{name}_override"] if f"{name}_override" in keys else None
        return _text(override) if override is not None else _text(row[name] if name in keys else None)

    series = pick("series")
    idx = None
    if series is not None:
        override = row["series_index_override"] if "series_index_override" in keys else None
        if override is not None:
            idx = None if override < 0 else override
        else:
            idx = row["series_index"] if "series_index" in keys else None
    return {"author": pick("author"), "series": series, "series_index": idx}


def _read(path: str) -> dict:
    from textpipe.metadata import read_metadata

    return read_metadata(path)


async def store_detected(db: Database, doc_id: str, source: Path) -> None:
    """Read `source`'s metadata and write the detected columns (overrides
    untouched). Best-effort: never raises."""
    try:
        meta = await asyncio.to_thread(_read, str(source))
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE documents SET author = ?, series = ?, series_index = ?, metadata_version = ? WHERE id = ?",
                (meta["author"], meta["series"], meta["series_index"], METADATA_VERSION, doc_id),
            )
    except Exception:
        _log.warning("metadata read failed for document %s", doc_id, exc_info=True)


async def _drop_account_names(db: Database) -> None:
    from textpipe.pdf_info import pdf_author

    cur = await db.execute("SELECT id, author FROM documents WHERE author IS NOT NULL AND filename LIKE '%.pdf'")
    ids = [(row["id"],) for row in await cur.fetchall() if not pdf_author(row["author"])]
    if ids:
        async with db.transaction() as tx:
            await tx.executemany("UPDATE documents SET author = NULL WHERE id = ?", ids)


async def backfill(db: Database, docs_dir: Path) -> int:
    """One-off, idempotent: documents whose `metadata_version` is NULL get
    their detected metadata from the stored source file (no extraction).
    Returns how many were processed. Also drops account names
    ("Administrator") stored as a PDF's author before `textpipe.pdf_info`."""
    await _drop_account_names(db)
    cur = await db.execute(
        "SELECT id FROM documents WHERE metadata_version IS NULL "
        "AND status NOT IN ('uploaded', 'extracting')"  # those read it while importing
    )
    rows = await cur.fetchall()
    done = 0
    for row in rows:
        try:
            src = source_path(docs_dir / row["id"])
        except FileNotFoundError:
            # Nothing to read; mark it so we don't retry on every startup.
            async with db.transaction() as tx:
                await tx.execute(
                    "UPDATE documents SET metadata_version = ? WHERE id = ?", (METADATA_VERSION, row["id"])
                )
            continue
        await store_detected(db, row["id"], src)
        done += 1
    return done


async def apply_details(
    db: Database, doc_id: str, fields: dict[str, Any]
) -> None:
    """Apply an "Edit details" save. `fields` holds only the keys the user
    sent (title/author/series/series_index); a value equal to the detected
    one drops the override, a blank one stores the "cleared" marker."""
    async with db.transaction() as tx:
        cur = await tx.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
        row = await cur.fetchone()
        if row is None:  # deleted meanwhile
            return
        sets: dict[str, Any] = {}
        if "title" in fields:
            title = _text(fields["title"])
            if title is not None:
                sets["title"] = title
                sets["title_override"] = title
        for name in ("author", "series"):
            if name in fields:
                value = _text(fields[name])
                detected = _text(row[name])
                sets[f"{name}_override"] = None if value == detected else (value or "")
        if "series_index" in fields:
            value = fields["series_index"]
            detected = row["series_index"]
            if value is None:
                sets["series_index_override"] = CLEARED_INDEX if detected is not None else None
            else:
                sets["series_index_override"] = None if detected is not None and value == detected else float(value)
        if sets:
            clause = ", ".join(f"{k} = ?" for k in sets)
            await tx.execute(f"UPDATE documents SET {clause} WHERE id = ?", (*sets.values(), doc_id))
