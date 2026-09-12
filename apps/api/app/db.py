"""SQLite access: connection lifecycle + `PRAGMA user_version` migrations.

One `aiosqlite` connection is opened at app startup (lifespan) and shared
across requests — SQLite serializes writes internally, and `PRAGMA
journal_mode=WAL` lets reads proceed concurrently with a writer. No ORM:
`schema.sql` is hand-written and versioned via `PRAGMA user_version`, per
the plan's Stack section.
"""

from __future__ import annotations

from pathlib import Path

import aiosqlite

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# Bump this and add a migration branch in `_migrate` when schema.sql changes
# in a way existing databases need to catch up on. Right now there's a
# single version — schema.sql is applied in full for a fresh DB.
SCHEMA_VERSION = 1


async def open_db(db_path: Path) -> aiosqlite.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(db_path)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA foreign_keys=ON")
    await _migrate(conn)
    return conn


async def _migrate(conn: aiosqlite.Connection) -> None:
    cur = await conn.execute("PRAGMA user_version")
    row = await cur.fetchone()
    version = row[0] if row else 0

    if version < 1:
        await conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        await conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        await conn.commit()

    # Future migrations: `if version < 2: ... ALTER TABLE ...`
