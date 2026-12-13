"""Audio retention (docs/audio-retention-plan.md): "last used" tracking, the
hourly cleanup of unused chunk audio, on-demand audio deletion and the
`GET /api/storage/audio` listing.

Safety rules, in order of importance:

- `keep_synthesized_audio` (global switch) wins over everything: the
  cleanup does nothing when it is on.
- The cleanup only considers documents with a NON-NULL `audio_last_used_at`
  older than `audio_retention_days`. A doc with audio on disk but a NULL
  timestamp is first backfilled to "now" (`backfill_last_used`, run at
  startup), so nothing can be deleted on the first run after an upgrade.
- A downloaded book (`audio_mode = 'full'`, ADR 0033: queued for full
  synthesis, and still 'full' after it finished) never expires: it is
  excluded in SQL and reported with `expires_at: null`. Only the user
  removing the download (`DELETE /api/docs/{id}/audio`) deletes its audio.
- A playing doc, a doc in the generation queue, or a doc with a running
  export is never touched by the cleanup.
- Export files are never touched here (see the delivery rule in
  `routers/exports.py`).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiosqlite
from fastapi import FastAPI

from app.config import get_docs_dir
from app.services import audio_store, chunk_store
from app.services.events import GLOBAL_TOPIC

_log = logging.getLogger(__name__)

# At most one `audio_last_used_at` write per doc per this many seconds.
BUMP_INTERVAL_S = 60.0
CLEANUP_INTERVAL_S = 3600
CLEANUP_STARTUP_DELAY_S = 60

_last_bump: dict[str, float] = {}


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def reset_throttle() -> None:
    _last_bump.clear()


async def touch(db: aiosqlite.Connection, doc_id: str) -> bool:
    """Marks `doc_id`'s audio as used now, at most once per `BUMP_INTERVAL_S`.
    Returns whether a write happened. Never raises (best-effort)."""
    mono = time.monotonic()
    last = _last_bump.get(doc_id)
    if last is not None and mono - last < BUMP_INTERVAL_S:
        return False
    _last_bump[doc_id] = mono
    try:
        await db.execute(
            "UPDATE documents SET audio_last_used_at = ? WHERE id = ?", (_now().isoformat(), doc_id)
        )
        await db.commit()
    except Exception:  # noqa: BLE001
        _log.debug("audio_last_used_at bump failed for %s", doc_id, exc_info=True)
        return False
    return True


def _has_audio_files(audio_dir: Path) -> bool:
    for _root, _dirs, files in os.walk(audio_dir):
        if files:
            return True
    return False


async def backfill_last_used(db: aiosqlite.Connection) -> int:
    """Docs that have audio on disk but no `audio_last_used_at` get "now"."""
    cur = await db.execute("SELECT id FROM documents WHERE audio_last_used_at IS NULL")
    ids = [r["id"] for r in await cur.fetchall()]
    if not ids:
        return 0
    docs_dir = get_docs_dir()
    with_audio = await asyncio.to_thread(
        lambda: [i for i in ids if _has_audio_files(docs_dir / i / "audio")]
    )
    now = _now().isoformat()
    for doc_id in with_audio:
        await db.execute(
            "UPDATE documents SET audio_last_used_at = ? WHERE id = ? AND audio_last_used_at IS NULL",
            (now, doc_id),
        )
    await db.commit()
    return len(with_audio)


async def get_retention_settings(db: aiosqlite.Connection) -> tuple[bool, int]:
    cur = await db.execute("SELECT keep_synthesized_audio, audio_retention_days FROM settings WHERE id = 1")
    row = await cur.fetchone()
    if row is None:
        return False, 7
    return bool(row["keep_synthesized_audio"]), int(row["audio_retention_days"])


async def _busy_reason(
    app: FastAPI, doc_id: str, *, allow_playing: bool = False, allow_queued: bool = False
) -> str | None:
    """Why `doc_id`'s audio must not be deleted right now, or None.
    `allow_queued` is for the user explicitly removing a download (the
    caller dequeues first); the automatic paths never pass it."""
    scheduler = app.state.scheduler
    if not allow_playing and scheduler.is_playing(doc_id):
        return "playing"
    db = app.state.db
    cur = await db.execute(
        "SELECT background_synthesis, queue_position FROM documents WHERE id = ?", (doc_id,)
    )
    row = await cur.fetchone()
    if not allow_queued and row is not None and (row["background_synthesis"] or row["queue_position"] is not None):
        return "queued"
    cur = await db.execute(
        "SELECT 1 FROM jobs WHERE doc_id = ? AND kind = 'export' AND status IN ('pending','running') LIMIT 1",
        (doc_id,),
    )
    if await cur.fetchone() is not None:
        return "exporting"
    return None


async def remove_download(app: FastAPI, doc_id: str) -> None:
    """User-initiated removal of a download: dequeues the doc if queued and
    drops its audio mode 'full' -> 'save' (so the scheduler doesn't just
    re-synthesize it), and publishes the new queue state. Callers do the
    playing/exporting checks first."""
    from app.services import generation

    await generation.dequeue(app, doc_id)
    app.state.scheduler.retarget(doc_id)
    await generation.refresh_and_publish(app)


async def delete_doc_audio(app: FastAPI, doc_id: str) -> None:
    """Removes the doc's whole chunk-audio tree and `chunk_audio` rows and
    resets the scheduler's derived state. Callers do the safety checks."""
    audio_dir = get_docs_dir() / doc_id / "audio"
    await asyncio.to_thread(audio_store.remove_tree, audio_dir, True)
    _forget_dirs(audio_dir)
    db = app.state.db
    await db.execute("DELETE FROM chunk_audio WHERE doc_id = ?", (doc_id,))
    await db.execute("UPDATE documents SET prepared_at = NULL WHERE id = ?", (doc_id,))
    await db.commit()
    app.state.scheduler.invalidate_doc(doc_id)
    with audio_store._SIDECAR_FIELD_LOCK:
        audio_store._SIDECAR_FIELD_CACHE.clear()


def _other_voice_dirs(audio_dir: Path, engine_id: str, voice_id: str) -> list[tuple[str, str]]:
    """`(engine, voice)` dirs under `audio_dir` other than the given one."""
    out: list[tuple[str, str]] = []
    try:
        engines = [e for e in os.scandir(audio_dir) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return out
    for eng in engines:
        try:
            voices = [v.name for v in os.scandir(eng.path) if v.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        out.extend((eng.name, v) for v in voices if (eng.name, v) != (engine_id, voice_id))
    return out


def _remove_voice_dirs(audio_dir: Path, pairs: list[tuple[str, str]]) -> None:
    for eng, voice in pairs:
        audio_store.remove_tree(audio_dir / eng / voice, True)
        _forget_dirs(audio_dir / eng / voice)
        try:
            (audio_dir / eng).rmdir()  # only succeeds once the engine dir is empty
        except OSError:
            pass


async def prune_other_voices(app: FastAPI, doc_id: str) -> list[tuple[str, str]]:
    """A downloaded book (`audio_mode = 'full'`) keeps audio in one voice
    only: its current one. Deletes every other `(engine, voice)` it has
    audio for (all speeds), e.g. the old voice once a re-download in a new
    voice has finished. Left alone while an export runs (it may be reading
    the old voice); the hourly pass retries. Returns what was deleted.
    Never raises."""
    db = app.state.db
    try:
        cur = await db.execute(
            "SELECT engine_id, voice_id, audio_mode FROM documents WHERE id = ?", (doc_id,)
        )
        row = await cur.fetchone()
        if row is None or row["audio_mode"] != "full" or not row["engine_id"] or not row["voice_id"]:
            return []
        if await _busy_reason(app, doc_id, allow_playing=True, allow_queued=True) is not None:
            return []
        engine_id, voice_id = row["engine_id"], row["voice_id"]
        audio_dir = get_docs_dir() / doc_id / "audio"
        pairs = await asyncio.to_thread(_other_voice_dirs, audio_dir, engine_id, voice_id)
        await db.execute(
            "DELETE FROM chunk_audio WHERE doc_id = ? AND NOT (engine_id = ? AND voice_id = ?)",
            (doc_id, engine_id, voice_id),
        )
        await db.commit()
        if not pairs:
            return []
        await asyncio.to_thread(_remove_voice_dirs, audio_dir, pairs)
        with audio_store._SIDECAR_FIELD_LOCK:
            audio_store._SIDECAR_FIELD_CACHE.clear()
        _log.info("removed %d other voice(s) of downloaded book %r", len(pairs), doc_id)
        await notify_storage_changed(app, "voice-replaced", doc_id)
        return pairs
    except Exception:  # noqa: BLE001
        _log.warning("pruning other voices of %r failed", doc_id, exc_info=True)
        return []


async def prune_finished_downloads(app: FastAPI) -> int:
    """Hourly: `prune_other_voices` for every downloaded book whose current
    voice is complete (left the queue with `prepared_at` set). Catches a
    prune skipped for a running export, and books whose voice was changed
    before re-downloading existed. Returns how many books lost a voice."""
    cur = await app.state.db.execute(
        "SELECT id FROM documents WHERE audio_mode = 'full' AND queue_position IS NULL "
        "AND prepared_at IS NOT NULL AND deleted_at IS NULL"
    )
    n = 0
    for row in await cur.fetchall():
        if await prune_other_voices(app, row["id"]):
            n += 1
    return n


async def purge_stream_docs(app: FastAPI, *, except_doc_id: str | None = None) -> list[str]:
    """Per-book 'stream' audio mode (ADR 0033): deletes the synthesized
    audio (every engine/voice/speed) of each 'stream' document that is not
    playing, not `except_doc_id`, and not mid-export. Called when another
    book becomes the playing one, at startup and from the hourly cleanup.
    Never raises."""
    deleted: list[str] = []
    db = app.state.db
    try:
        cur = await db.execute(
            "SELECT id FROM documents WHERE audio_mode = 'stream' AND deleted_at IS NULL"
        )
        ids = [r["id"] for r in await cur.fetchall()]
    except Exception:  # noqa: BLE001
        _log.warning("stream purge: listing failed", exc_info=True)
        return deleted
    for doc_id in ids:
        if doc_id == except_doc_id:
            continue
        try:
            if await _busy_reason(app, doc_id) is not None:
                continue
            if not await asyncio.to_thread(_has_audio_files, get_docs_dir() / doc_id / "audio"):
                continue
            await delete_doc_audio(app, doc_id)
            await db.execute("UPDATE documents SET audio_last_used_at = NULL WHERE id = ?", (doc_id,))
            await db.commit()
            _last_bump.pop(doc_id, None)
            deleted.append(doc_id)
        except Exception:  # noqa: BLE001
            _log.warning("stream purge failed for %r", doc_id, exc_info=True)
    if deleted:
        await notify_storage_changed(app, "stream-purge")
    return deleted


_purge_tasks: set[asyncio.Task] = set()


def schedule_stream_purge(app: FastAPI, except_doc_id: str | None = None) -> None:
    """Fire-and-forget `purge_stream_docs` (needs a running loop)."""
    try:
        task = asyncio.get_running_loop().create_task(purge_stream_docs(app, except_doc_id=except_doc_id))
    except RuntimeError:
        return
    _purge_tasks.add(task)
    task.add_done_callback(_purge_tasks.discard)


async def notify_storage_changed(app: FastAPI, reason: str, doc_id: str | None = None) -> None:
    data: dict[str, Any] = {"reason": reason}
    if doc_id:
        data["doc_id"] = doc_id
    await app.state.bus.publish(GLOBAL_TOPIC, "storage.changed", data)


@dataclass
class CleanupResult:
    deleted: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: int = 0


async def cleanup_expired(app: FastAPI) -> CleanupResult:
    """One pass of the hourly cleanup (see module docstring)."""
    result = CleanupResult()
    db = app.state.db
    keep, days = await get_retention_settings(db)
    if keep:
        return result
    cutoff = (_now() - datetime.timedelta(days=days)).isoformat()
    cur = await db.execute(
        "SELECT id FROM documents WHERE audio_last_used_at IS NOT NULL AND audio_last_used_at < ? "
        "AND audio_mode != 'full'",
        (cutoff,),
    )
    for row in await cur.fetchall():
        doc_id = row["id"]
        try:
            if await _busy_reason(app, doc_id) is not None:
                result.skipped.append(doc_id)
                continue
            if not await asyncio.to_thread(_has_audio_files, get_docs_dir() / doc_id / "audio"):
                # Nothing on disk: just stop re-considering it every hour.
                await db.execute("UPDATE documents SET audio_last_used_at = NULL WHERE id = ?", (doc_id,))
                await db.execute("DELETE FROM chunk_audio WHERE doc_id = ?", (doc_id,))
                await db.commit()
                continue
            await delete_doc_audio(app, doc_id)
            await db.execute("UPDATE documents SET audio_last_used_at = NULL WHERE id = ?", (doc_id,))
            await db.commit()
            _last_bump.pop(doc_id, None)
            result.deleted.append(doc_id)
        except Exception:
            _log.warning("audio cleanup failed for %r", doc_id, exc_info=True)
            result.errors += 1
    if result.deleted:
        await notify_storage_changed(app, "cleanup")
    return result


async def cleanup_loop(app: FastAPI) -> None:
    """Started from the lifespan: first pass ~1 min after startup, then
    hourly. Failures are logged, never raised."""
    await asyncio.sleep(CLEANUP_STARTUP_DELAY_S)
    while True:
        try:
            await purge_stream_docs(app)
            await prune_finished_downloads(app)
            result = await cleanup_expired(app)
            if result.deleted or result.errors:
                _log.info(
                    "audio cleanup: deleted=%d skipped=%d errors=%d",
                    len(result.deleted), len(result.skipped), result.errors,
                )
        except Exception:
            _log.warning("audio cleanup failed", exc_info=True)
        await asyncio.sleep(CLEANUP_INTERVAL_S)


# -- storage listing ---------------------------------------------------------


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


# Per directory: `path -> (mtime_ns, bytes of its own files, its subdirs,
# .opus files)`. Audio files are only ever written to a tmp name and renamed
# into place (`audio_store`), and a rename, create or unlink changes the
# directory's mtime, so an unchanged mtime means unchanged sizes: a library
# of ~500k chunk files is then one `stat` per directory, not per file.
_DIR_CACHE: dict[str, tuple[int, int, tuple[str, ...], int]] = {}
_DIR_CACHE_LOCK = threading.Lock()


def _dir_entry(path: str) -> tuple[int, tuple[str, ...], int] | None:
    """`(bytes of its own files, subdirs, .opus count)` for one directory,
    from the cache when its mtime is unchanged. None when unreadable."""
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        with _DIR_CACHE_LOCK:
            _DIR_CACHE.pop(path, None)
        return None
    with _DIR_CACHE_LOCK:
        hit = _DIR_CACHE.get(path)
    if hit is not None and hit[0] == mtime:
        return hit[1], hit[2], hit[3]
    total, opus = 0, 0
    subdirs: list[str] = []
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        subdirs.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        total += e.stat(follow_symlinks=False).st_size
                        if e.name.endswith(".opus"):
                            opus += 1
                except OSError:
                    continue
    except OSError:
        return None
    with _DIR_CACHE_LOCK:
        _DIR_CACHE[path] = (mtime, total, tuple(subdirs), opus)
    return total, tuple(subdirs), opus


def _forget_dirs(root: Path) -> None:
    """Drops `_DIR_CACHE` entries at or under `root` (a deleted tree)."""
    prefix = str(root)
    with _DIR_CACHE_LOCK:
        for k in [k for k in _DIR_CACHE if k == prefix or k.startswith(prefix + os.sep)]:
            del _DIR_CACHE[k]


def _walk_size(path: Path) -> int:
    total = 0
    stack = [str(path)]
    while stack:
        entry = _dir_entry(stack.pop())
        if entry is None:
            continue
        total += entry[0]
        stack.extend(entry[1])
    return total


def _scan_audio_dir(audio_dir: Path) -> dict[tuple[str, str], dict[str, int]]:
    """`(engine_id, voice_id) -> {bytes, chunks_ready}` for one doc. A chunk
    counts as ready when its `.opus` exists in the base-speed dir."""
    out: dict[tuple[str, str], dict[str, int]] = {}
    base_key = audio_store.speed_key(audio_store.BASE_SPEED)
    try:
        engines = [e for e in os.scandir(audio_dir) if e.is_dir()]
    except OSError:
        return out
    for eng in engines:
        try:
            voices = [v for v in os.scandir(eng.path) if v.is_dir()]
        except OSError:
            continue
        for voice in voices:
            entry = {"bytes": _walk_size(Path(voice.path)), "chunks_ready": 0}
            base = _dir_entry(str(Path(voice.path) / base_key))
            if base is not None:
                entry["chunks_ready"] = base[2]
            out[(eng.name, voice.name)] = entry
    return out


async def storage_audio(app: FastAPI) -> dict[str, Any]:
    db = app.state.db
    keep, days = await get_retention_settings(db)
    cur = await db.execute(
        "SELECT id, title, audio_last_used_at, audio_mode FROM documents WHERE deleted_at IS NULL"
    )
    docs = await cur.fetchall()
    cur = await db.execute(
        "SELECT id, doc_id, result_path, params_json FROM jobs WHERE kind = 'export' "
        "AND status = 'done' AND result_path IS NOT NULL"
    )
    exports_by_doc: dict[str, list[Any]] = {}
    for r in await cur.fetchall():
        exports_by_doc.setdefault(r["doc_id"], []).append(r)

    docs_dir = get_docs_dir()
    # One thread hop for every doc's scan (cheap once `_DIR_CACHE` is warm).
    scans = await asyncio.to_thread(
        lambda: {d["id"]: _scan_audio_dir(docs_dir / d["id"] / "audio") for d in docs}
    )
    items: list[dict[str, Any]] = []
    for d in docs:
        doc_id = d["id"]
        scan = scans[doc_id]
        exps: list[dict[str, Any]] = []
        for j in exports_by_doc.get(doc_id, []):
            path = Path(j["result_path"])

            def _sz(p: Path = path) -> int:
                return _file_size(p) + _file_size(p.with_name(p.name + ".timeline.json")) if p.exists() else 0

            size = await asyncio.to_thread(_sz)
            if size:
                try:
                    fmt = json.loads(j["params_json"] or "{}").get("format")
                except (TypeError, ValueError):
                    fmt = None
                exps.append({"job_id": j["id"], "format": fmt or path.suffix.lstrip("."), "bytes": size})
        audio_bytes = sum(v["bytes"] for v in scan.values())
        exports_bytes = sum(e["bytes"] for e in exps)
        if audio_bytes + exports_bytes == 0:
            continue
        chunks_total = 0
        if scan:
            try:
                chunks_total = await asyncio.to_thread(chunk_store.chunk_count_sync, doc_id)
            except Exception:  # noqa: BLE001 - listing must not fail on a bad doc
                chunks_total = 0
        last_used = d["audio_last_used_at"]
        downloaded = d["audio_mode"] == "full"
        expires_at = None
        if last_used and not keep and not downloaded:
            try:
                expires_at = (
                    datetime.datetime.fromisoformat(last_used) + datetime.timedelta(days=days)
                ).isoformat()
            except ValueError:
                expires_at = None
        items.append(
            {
                "doc_id": doc_id,
                "title": d["title"],
                "total_bytes": audio_bytes + exports_bytes,
                "audio_bytes": audio_bytes,
                "exports_bytes": exports_bytes,
                "last_used_at": last_used,
                "expires_at": expires_at,
                "downloaded": downloaded,
                "voices": [
                    {
                        "engine_id": eng,
                        "voice_id": voice,
                        "chunks_ready": v["chunks_ready"],
                        "chunks_total": chunks_total,
                        "bytes": v["bytes"],
                    }
                    for (eng, voice), v in sorted(scan.items())
                ],
                "exports": exps,
            }
        )
    items.sort(key=lambda i: i["total_bytes"], reverse=True)
    return {
        "total_bytes": sum(i["total_bytes"] for i in items),
        "keep_synthesized_audio": keep,
        "audio_retention_days": days,
        "docs": items,
    }
