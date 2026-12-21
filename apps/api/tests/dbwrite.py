"""Database writes for test setup. `Database.execute` only reads."""

from __future__ import annotations

from typing import Any

from app.db import Database, Rows


async def write(db: Database, sql: str, params: Any = ()) -> Rows:
    async with db.transaction() as tx:
        return await tx.execute(sql, params)


async def write_script(db: Database, sql: str) -> None:
    await db._writer.executescript(sql)
