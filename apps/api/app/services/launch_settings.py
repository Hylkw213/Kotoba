"""Settings the desktop app needs BEFORE the api is running.

`settings.parallel_prepare` decides how many engine processes the desktop
launcher (apps/desktop/src) starts, but the launcher runs ahead of the api
and has no SQLite client. So the api mirrors the value to
`<DATA_DIR>/launch.json` (`{"parallel_prepare": N}`) at startup and on every
change; the launcher reads that file on its next start. Best effort: a
write failure is logged, never raised.
"""

from __future__ import annotations

import json
import logging

import aiosqlite

from app.config import get_data_dir

_log = logging.getLogger(__name__)
FILE_NAME = "launch.json"


def write(parallel_prepare: int) -> None:
    try:
        path = get_data_dir() / FILE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"parallel_prepare": int(parallel_prepare)}))
        tmp.replace(path)
    except OSError:
        _log.warning("could not write %s", FILE_NAME, exc_info=True)


async def mirror_from_db(db: aiosqlite.Connection) -> None:
    cur = await db.execute("SELECT parallel_prepare FROM settings WHERE id = 1")
    row = await cur.fetchone()
    if row is not None:
        write(row["parallel_prepare"])
