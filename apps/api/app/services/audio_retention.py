"""The synthesized audio on disk: deleting it, and the
`GET /api/storage/audio` listing.

Audio is kept until the user deletes it (`DELETE /api/docs/{id}/audio`).
Only two things are removed automatically, right away where possible and
otherwise by the hourly pass (`cleanup_loop`):

- the audio of 'stream' books (`audio_mode`, ADR 0033), once another book
  plays (`purge_stream_docs`);
- a downloaded book's audio in voices it no longer uses
  (`prune_other_voices`).

A recording (an audiobook read by a person, `recordings/`) isn't synthesized:
nothing here deletes its parts. They go with the recording itself.

Neither touches a doc with a running export, nor export files (see the
delivery rule in `routers/exports.py`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from app.config import get_docs_dir
from app.services import audio_locations, audio_store, chunk_store, mixed_voices
from app.services.events import GLOBAL_TOPIC
from app.services.recording_parts import ENGINE_ID as RECORDING

_log = logging.getLogger(__name__)

CLEANUP_INTERVAL_S = 3600
CLEANUP_STARTUP_DELAY_S = 60


def _has_audio_files(audio_dir: Path) -> bool:
    for root, _dirs, files in os.walk(audio_dir):
        if files and RECORDING not in Path(root).relative_to(audio_dir).parts[:1]:
            return True
    return False


async def _busy_reason(
    app: FastAPI, doc_id: str, *, allow_playing: bool = False, allow_queued: bool = False
) -> str | None:
    """Why `doc_id`'s audio must not be deleted right now, or None.
    `allow_queued` is for the user explicitly removing a download (the
    caller dequeues first)."""
    scheduler = app.state.scheduler
    if audio_locations.away(doc_id):
        return "its drive isn't connected"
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


async def delete_doc_audio(app: FastAPI, doc_id: str) -> None:
    """Removes the doc's whole chunk-audio tree and `chunk_audio` rows and
    resets the scheduler's derived state. Callers do the safety checks."""
    audio_dir = get_docs_dir() / doc_id / "audio"
    async with app.state.db.transaction() as tx:
        await tx.execute("DELETE FROM chunk_audio WHERE doc_id = ? AND engine_id != ?", (doc_id, RECORDING))
        await tx.execute("UPDATE documents SET prepared_at = NULL WHERE id = ?", (doc_id,))
    if (audio_dir / RECORDING).is_dir():
        def but_the_recording() -> None:
            for path in audio_dir.iterdir():
                if path.is_dir() and path.name != RECORDING:
                    audio_store.remove_tree(path, True)
                elif path.is_file():
                    path.unlink(missing_ok=True)

        await asyncio.to_thread(but_the_recording)
    else:
        await asyncio.to_thread(_remove_audio, audio_dir, audio_dir.parent)
    _forget_dirs(audio_dir)
    app.state.scheduler.invalidate_doc(doc_id)
    with audio_store._SIDECAR_FIELD_LOCK:
        audio_store._SIDECAR_FIELD_CACHE.clear()


async def forget_audio_and_exports(app: FastAPI, doc_id: str) -> None:
    """For a book on a drive that won't come back."""
    await delete_doc_audio(app, doc_id)
    await asyncio.to_thread(audio_store.remove_tree, get_docs_dir() / doc_id / "exports", True)
    async with app.state.db.transaction() as tx:
        await tx.execute("DELETE FROM jobs WHERE doc_id = ? AND kind = 'export' AND status = 'done'", (doc_id,))
    app.state.recordings.text_changed(doc_id)  # an audiobook's parts are cut from it again


def _remove_audio(folder: Path, doc_dir: Path) -> None:
    audio_store.remove_tree(folder, True)
    with audio_store.AUDIO_DELETE_LOCK:
        audio_locations.leave_if_empty(doc_dir)


def _other_voice_dirs(audio_dir: Path, engine_id: str, voice_id: str) -> list[tuple[str, str]]:
    """`(engine, voice)` dirs under `audio_dir` other than the given one, and
    other than a recording's."""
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
        if eng.name != RECORDING:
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
        async with mixed_voices.lock(app):  # the book's voice stays what it is meanwhile
            cur = await db.execute(
                "SELECT engine_id, voice_id, audio_mode FROM documents WHERE id = ?", (doc_id,)
            )
            row = await cur.fetchone()
            if row is None or row["audio_mode"] != "full" or not row["engine_id"] or not row["voice_id"]:
                return []
            # Not while queued either: it got yet another voice since, and the
            # one it had stays until that is made.
            if await _busy_reason(app, doc_id, allow_playing=True) is not None:
                return []
            pairs = await _delete_other_voices(app, doc_id, row["engine_id"], row["voice_id"])
        if not pairs:
            return []
        _log.info("removed %d other voice(s) of downloaded book %r", len(pairs), doc_id)
        await notify_storage_changed(app, "voice-replaced", doc_id)
        return pairs
    except Exception:  # noqa: BLE001
        _log.warning("pruning other voices of %r failed", doc_id, exc_info=True)
        return []


async def _delete_other_voices(
    app: FastAPI, doc_id: str, engine_id: str, voice_id: str
) -> list[tuple[str, str]] | None:
    """Deletes every voice folder but the book's own; returns which. Parts
    that keep an older voice don't need those: they have their own links in
    the book's folder (`mixed_voices`). None when parts are being made in
    another voice right now. Call with `mixed_voices.lock` held."""
    if (await asyncio.to_thread(mixed_voices.load_state, doc_id))["pending"]:
        return None
    audio_dir = get_docs_dir() / doc_id / "audio"
    pairs = await asyncio.to_thread(_other_voice_dirs, audio_dir, engine_id, voice_id)
    if pairs:
        await asyncio.to_thread(_remove_voice_dirs, audio_dir, pairs)
        with audio_store._SIDECAR_FIELD_LOCK:
            audio_store._SIDECAR_FIELD_CACHE.clear()
        app.state.scheduler.forget_audio(doc_id)
    # After the files, and then once more against the disk: a part that was
    # just being made can write its row in between.
    async with app.state.db.transaction() as tx:
        await tx.execute(
            "DELETE FROM chunk_audio WHERE doc_id = ? AND NOT (engine_id = ? AND voice_id = ?) AND engine_id != ?",
            (doc_id, engine_id, voice_id, RECORDING),
        )
    await mixed_voices.settle_voices(app.state.db, doc_id, pairs)
    return pairs


async def delete_unused_audio(app: FastAPI, doc_id: str) -> str | None:
    """"Delete unused" on the Storage page: all audio the book doesn't play,
    which is every other voice's, and the current voice's own version of
    parts that keep another. Returns why it can't be done now, or None."""
    async with mixed_voices.lock(app):
        cur = await app.state.db.execute("SELECT engine_id, voice_id FROM documents WHERE id = ?", (doc_id,))
        row = await cur.fetchone()
        if row is None or not row["engine_id"] or not row["voice_id"]:
            return "no voice"
        reason = await _busy_reason(app, doc_id, allow_playing=True, allow_queued=True)
        if reason is not None:
            return reason
        if await _delete_other_voices(app, doc_id, row["engine_id"], row["voice_id"]) is None:
            return "making parts in another voice"
        own = audio_store.chunk_audio_dir(doc_id, row["engine_id"], row["voice_id"], audio_store.OWN_SPEED)
        await asyncio.to_thread(_remove_audio, own, get_docs_dir() / doc_id)
        _forget_dirs(own)
    await notify_storage_changed(app, "unused", doc_id)
    return None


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


async def cleanup_loop(app: FastAPI) -> None:
    """Started from the lifespan: first pass ~1 min after startup, then
    hourly. Failures are logged, never raised."""
    await asyncio.sleep(CLEANUP_STARTUP_DELAY_S)
    while True:
        try:
            await purge_stream_docs(app)
            await prune_finished_downloads(app)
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


# `audio dir -> (what it was read at, its bytes, bytes in use, parts per voice)`
_MIX_CACHE: dict[str, tuple[Any, int, int, dict[tuple[str, str], int]]] = {}


def _usage(doc_id: str, scan: dict[tuple[str, str], dict[str, int]], current: tuple[str, str] | None) -> dict[str, Any]:
    """What a book's audio takes, how much of that it doesn't play, and how
    many of the parts it plays are in which voice."""
    total = sum(v["bytes"] for v in scan.values())
    kept = sum(v["bytes"] for voice, v in scan.items() if voice[0] == RECORDING and voice != current)
    if current is None or current not in scan:
        # Nothing in its voice yet: the other voices are all it has.
        return {"bytes": total, "unused": total - kept if current else 0, "plays": {}}
    if not mixed_voices.has_mix(doc_id):
        return {"bytes": total, "unused": total - kept - scan[current]["bytes"], "plays": {current: scan[current]["chunks_ready"]}}

    # Kept parts are links: the same file in two folders takes its space once.
    audio_dir = get_docs_dir() / doc_id / "audio"
    own_folder = audio_store.chunk_audio_dir(doc_id, *current, audio_store.OWN_SPEED)
    folders = [p for (e, v) in scan for p in (audio_dir / e / v).glob("*") if p.is_dir()]
    seen = (current, tuple(sorted((str(p), _mtime_ns(p)) for p in [audio_dir / "mix.json", *folders])))
    hit = _MIX_CACHE.get(str(audio_dir))
    if hit is None or hit[0] != seen:
        sizes: dict[tuple[int, int], int] = {}
        used: set[tuple[int, int]] = set()
        ready: set[str] = set()
        for folder in folders:
            playing = folder.parent == own_folder.parent and folder != own_folder
            for e in os.scandir(folder):
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                sizes[st.st_dev, st.st_ino] = st.st_size
                if playing:
                    used.add((st.st_dev, st.st_ino))
                    if e.name.endswith(".opus") and ".pad" not in e.name:
                        ready.add(e.name[: -len(".opus")])
        parts = mixed_voices.load_state(doc_id)["parts"]
        plays: dict[tuple[str, str], int] = {}
        for chunk_id in ready:
            voice = current
            if chunk_id in parts:  # and not made again since
                side = mixed_voices.sidecar_of(audio_store.chunk_audio_dir(doc_id, *current, audio_store.BASE_SPEED), chunk_id)
                voice = mixed_voices.made_by(side, current) if side else current
            plays[voice] = plays.get(voice, 0) + 1
        hit = _MIX_CACHE[str(audio_dir)] = (seen, sum(sizes.values()), sum(sizes[k] for k in used), plays)
    return {"bytes": hit[1], "unused": max(0, hit[1] - hit[2] - kept), "plays": hit[3]}


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


async def storage_audio(app: FastAPI) -> dict[str, Any]:
    db = app.state.db
    cur = await db.execute(
        "SELECT id, title, audio_mode, engine_id, voice_id FROM documents WHERE deleted_at IS NULL"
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
    at: dict[str, str] = {}
    # One thread hop for every doc's scan (cheap once `_DIR_CACHE` is warm).
    def read_all() -> dict[str, tuple[dict[tuple[str, str], dict[str, int]], dict[str, Any]]]:
        out = {}
        for d in docs:
            scan = _scan_audio_dir(docs_dir / d["id"] / "audio")
            current = (d["engine_id"], d["voice_id"])
            try:
                usage = _usage(d["id"], scan, current if all(current) else None)
            except OSError:  # a folder deleted while it was read
                usage = {"bytes": sum(v["bytes"] for v in scan.values()), "unused": 0, "plays": {}}
            out[d["id"]] = scan, usage
            at[d["id"]] = audio_locations.location_of(docs_dir / d["id"])
        return out

    scans = await asyncio.to_thread(read_all)
    items: list[dict[str, Any]] = []
    for d in docs:
        doc_id = d["id"]
        scan, usage = scans[doc_id]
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
        audio_bytes = usage["bytes"]
        exports_bytes = sum(e["bytes"] for e in exps)
        is_away = audio_locations.away(doc_id)
        if audio_bytes + exports_bytes == 0 and not is_away:
            continue
        chunks_total = 0
        if scan:
            try:
                chunks_total = await asyncio.to_thread(chunk_store.chunk_count_sync, doc_id)
            except Exception:  # noqa: BLE001 - listing must not fail on a bad doc
                chunks_total = 0
        items.append(
            {
                "doc_id": doc_id,
                "title": d["title"],
                "location_id": at[doc_id],
                # Its drive isn't connected: nothing is known about its files.
                "away": is_away,
                "total_bytes": audio_bytes + exports_bytes,
                "audio_bytes": audio_bytes,
                "exports_bytes": exports_bytes,
                "downloaded": d["audio_mode"] == "full",
                # Audio the book doesn't play (`delete_unused_audio`).
                "unused_bytes": usage["unused"],
                "chunks_total": chunks_total,
                # The parts it does play that have audio, per voice.
                "plays": [
                    {"engine_id": e, "voice_id": v, "parts": n}
                    for (e, v), n in sorted(usage["plays"].items(), key=lambda x: -x[1])
                    if n
                ],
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
        "docs": items,
    }
