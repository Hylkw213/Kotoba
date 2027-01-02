"""Moving books' audio and exports from one storage location to another
(`services/audio_locations.py`), one book at a time, while the app is in use.

Most is copied while the book can be played and made. Then, with the locks of
everything that changes audio held, only what changed meanwhile is copied and
the book's folder is swapped over (`_switch`). The old files go after that. An
export reads and writes its files without those locks, so a book being exported
waits; one that starts during the swap waits for it (`settled`).

What is to be moved is in `storage.json`, so it goes on after a restart. A copy
that was cut off is in the trash from the start, and is made again."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import threading
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from app.config import get_docs_dir
from app.services import audio_locations as places
from app.services import audio_retention, audio_store, documents, export, generation, mixed_voices, unsettled, voice_making

_log = logging.getLogger(__name__)

# Left free on the disk moved to, so the rest of the system keeps working.
HEADROOM_BYTES = 200_000_000  # also in StorageLocations.tsx
# How often drives are looked at, and a book that is exported.
WATCH_S = 5.0
_PROGRESS_S = 1.0
# An export can be hundreds of MB: how often progress and Cancel are looked at
# within a file, and how much may wait in memory for a slow drive (the progress
# would show what was read, not what was written).
_BLOCK_BYTES = 4 * 1024 * 1024
_FLUSH_BYTES = 64 * 1024 * 1024

_Sig = tuple[int, int, int]


class _Cancelled(Exception):
    pass


class _InUse(Exception):
    pass


def _check_there(location: places.Location | None) -> None:
    if location and not places.available(location.path):
        raise places.AudioAway(f"{location.name} ({location.path}) isn't connected.")


class _Copy:
    """A tree copied in passes: each one brings the copy up to date."""

    def __init__(
        self, source: Path, dest: Path, cancel: threading.Event, location: places.Location | None = None
    ) -> None:
        self.source, self.dest, self._cancel, self._location = source, dest, cancel, location
        self._done: dict[str, _Sig] = {}
        # Parts that keep a voice are one file in two folders (`mixed_voices`).
        self._linked: dict[tuple[int, int], str] = {}
        self.bytes = 0

    def _files(self) -> dict[str, os.stat_result]:
        """Raises when a folder can't be read: what isn't copied is lost."""
        def failed(exc: OSError) -> None:
            if not isinstance(exc, FileNotFoundError):
                raise exc

        out = {}
        for root, _dirs, names in os.walk(self.source, onerror=failed):
            for name in names:
                path = os.path.join(root, name)
                try:
                    out[os.path.relpath(path, self.source)] = os.stat(path)
                except FileNotFoundError:
                    continue
        return out

    def size(self) -> int:
        return sum({(s.st_dev, s.st_ino): s.st_size for s in self._files().values()}.values())

    def run(self, *, last: bool = False) -> None:
        self._make_dir(self.dest)
        files = self._files()
        for rel in [r for r in self._done if r not in files]:
            (self.dest / rel).unlink(missing_ok=True)
            del self._done[rel]
        self._linked = {i: r for i, r in self._linked.items() if r in self._done and self._done[r][2] == i[1]}
        for rel, st in files.items():
            sig = (st.st_mtime_ns, st.st_size, st.st_ino)
            if self._done.get(rel) == sig:
                continue
            if self._cancel.is_set():
                raise _Cancelled
            if not last and rel.endswith(".tmp"):
                continue
            to = self.dest / rel
            inode = (st.st_dev, st.st_ino)
            self._make_dir(to.parent)
            to.unlink(missing_ok=True)
            twin = self._linked.get(inode) if st.st_nlink > 1 else None
            if not (twin and self._done.get(twin) == sig and self._link(self.dest / twin, to)):
                try:
                    st = self._copy_file(self.source / rel, to, flush=last)
                except FileNotFoundError:
                    if (self.source / rel).exists():
                        raise
                    continue  # deleted meanwhile
                try:
                    os.utime(to, ns=(st.st_atime_ns, st.st_mtime_ns))
                except OSError:
                    pass  # not every file system can
                # It can be another file than the one listed.
                sig, inode = (st.st_mtime_ns, st.st_size, st.st_ino), (st.st_dev, st.st_ino)
            self._done[rel] = sig
            self._linked[inode] = rel

    def _make_dir(self, path: Path) -> None:
        """Not where the drive would be, once it was taken out."""
        if not path.is_dir():
            _check_there(self._location)
            path.mkdir(parents=True, exist_ok=True)

    def _copy_file(self, source: Path, to: Path, *, flush: bool) -> os.stat_result:
        with open(source, "rb") as src, open(to, "wb") as dst:
            st = os.fstat(src.fileno())
            waiting = 0
            while block := src.read(_BLOCK_BYTES):
                if self._cancel.is_set():
                    raise _Cancelled
                dst.write(block)
                self.bytes += len(block)
                waiting += len(block)
                if waiting >= _FLUSH_BYTES:
                    os.fsync(dst.fileno())
                    waiting = 0
            if flush and waiting:
                dst.flush()
                os.fsync(dst.fileno())
        return st

    @staticmethod
    def _link(there: Path, to: Path) -> bool:
        try:
            os.link(there, to)
            return True
        except OSError:
            return False


def _to_disk() -> None:
    """Before the originals go."""
    if hasattr(os, "sync"):
        os.sync()


class AudioMoves:
    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self._wake = asyncio.Event()
        self._begun = asyncio.Event()
        self._cancel: dict[str, threading.Event] = {}
        self._switching: set[str] = set()
        self._settled = asyncio.Condition()
        self.there: dict[str, bool] = {}  # as of the last time it looked
        # Of the one being moved.
        self.active: dict[str, Any] | None = None
        self.waiting = False
        self.done_bytes = 0
        self.total_bytes = 0

    # -- what the page asks for ---------------------------------------------

    async def start(self, doc_ids: list[str], to: str) -> None:
        with places.changing() as s:
            for doc_id in doc_ids:
                if any(m["doc_id"] == doc_id and m["to"] == to and not m["error"] for m in s.moves):
                    continue
                if doc_id in self._cancel:
                    self._cancel[doc_id].set()  # it was going somewhere else
                s.moves = [m for m in s.moves if m["doc_id"] != doc_id]
                if places.location_of(get_docs_dir() / doc_id) != to:
                    s.moves.append(places.new_move(doc_id, to))
        self._wake.set()
        await self._tell()

    async def cancel(self, doc_id: str) -> None:
        """Also puts away the message of one that failed."""
        if doc_id in self._cancel:
            self._cancel[doc_id].set()
        with places.changing() as s:
            s.moves = [m for m in s.moves if m["doc_id"] != doc_id]
        await self._tell()

    def moving_to(self, location_id: str) -> bool:
        """Also while one that was cancelled is still stopping."""
        return self.active is not None and self.active["to"] == location_id

    async def settled(self, doc_id: str) -> None:
        """For an export, once its job is there."""
        async with self._settled:
            await self._settled.wait_for(lambda: doc_id not in self._switching)

    async def _tell(self) -> None:
        await audio_retention.notify_storage_changed(self._app, "locations")

    # -- the work -------------------------------------------------------------

    def begin(self) -> None:
        self._begun.set()

    async def run(self) -> None:
        await self._begun.wait()
        while True:
            self._wake.clear()
            try:
                await self._watch()
                if (move := await self._next()) is not None:
                    await self._move(move)
                    if not self.waiting:
                        continue
            except Exception:
                _log.warning("moving audio failed", exc_info=True)
            try:
                await asyncio.wait_for(self._wake.wait(), WATCH_S)
            except TimeoutError:
                pass

    async def _next(self) -> dict[str, Any] | None:
        """Drives that aren't there are waited for, and who uses the files."""
        for move in list(places.state().moves):
            if move["error"] or places.away(move["doc_id"]) or not self.there.get(move["to"], True):
                continue
            if not await self._in_use(move["doc_id"]):
                return move
        return None

    async def _watch(self) -> None:
        """Drives that came or went, and what can be deleted now."""
        await self._go_on()
        s = places.state()
        if not s.locations and not s.trash:
            return

        def look() -> dict[str, bool]:
            with audio_store.AUDIO_DELETE_LOCK:
                places.undo_swap()
            places.sweep()
            return places.look()

        there = await asyncio.to_thread(look)
        if there != self.there:
            back = [at for at, now in there.items() if now and not self.there.get(at, True)]
            self.there = there
            if back:
                await self._settle({d for at in back for d in await asyncio.to_thread(lambda at=at: list(places.books_at(at)))})
                # Parts to be made in another voice: without its drive a book has none.
                await voice_making.resume(self._app)
            await self._tell()
            self._app.state.scheduler.wake_all_engines()
            await generation.refresh_and_publish(self._app)

    async def _go_on(self) -> None:
        """With what waited for a drive that is back, or given up."""
        async def here(doc_ids: Iterable[str]) -> set[str]:
            asked = set(doc_ids)
            return asked and await asyncio.to_thread(
                lambda: {d for d in asked if not places.is_away(get_docs_dir() / d)}
            )

        app = self._app
        if waiting := await here(documents.waiting_for_drive):
            documents.waiting_for_drive.difference_update(waiting)
            await documents.requeue_interrupted_extractions(app, waiting)
        back = await here(export.waiting_for_drive.values())
        if waiting := {job for job, doc_id in export.waiting_for_drive.items() if doc_id in back}:
            await export.resume_interrupted_exports(
                db=app.state.db, bus=app.state.bus, engines=app.state.engines,
                background_tasks=app.state.background_tasks,
                on_part_made=app.state.scheduler.complete_if_finished, only=waiting,
            )
        if waiting := await here(app.state.recordings.without_drive):
            app.state.recordings.drive_is_back(waiting)
        if unsure := await here(places.unsure):
            places.unsure.difference_update(unsure)
            await self._settle(unsure)

    async def _settle(self, doc_ids: set[str]) -> None:
        """The books' audio rows, as far as they were written (or couldn't be)
        without the drive, and what an export left there."""
        db = self._app.state.db
        rows = await db.execute_fetchall(
            "SELECT doc_id, chunk_id, engine_id, voice_id, speed FROM chunk_audio "
            "WHERE status IN ('pending','synthesizing') AND speed = ?",
            (audio_store.BASE_SPEED,),
        )
        making = self._app.state.scheduler._job_tasks
        pending: dict[str, dict[tuple[str, str], list[str]]] = {}
        for r in rows:
            if tuple(r) in making:
                continue
            pending.setdefault(r["doc_id"], {}).setdefault((r["engine_id"], r["voice_id"]), []).append(r["chunk_id"])
        for doc_id in doc_ids:
            doc_dir = get_docs_dir() / doc_id
            if unsettled.marker(doc_dir).exists():
                await unsettled.settle(db, doc_id, doc_dir)
            parts = pending.get(doc_id, {})
            for voice, chunk_ids in parts.items():
                # Also a part marked as being made that nobody is making any more.
                await mixed_voices.settle_rows(
                    db, doc_id, chunk_ids, voice, unmark=not await export.is_running(db, doc_id)
                )
            self._app.state.scheduler.forget_audio(doc_id)
            await export.tidy_book(db, doc_id)
            if parts:
                await self._app.state.scheduler.complete_if_finished(doc_id)

    async def _in_use(self, doc_id: str) -> bool:
        """An export reads and writes without the locks, and a book that is
        read in again gives its parts other names (`audio_rematch`)."""
        cur = await self._app.state.db.execute(
            "SELECT 1 FROM jobs WHERE doc_id = ? AND kind = 'export' AND status IN ('pending','running') "
            "UNION ALL SELECT 1 FROM documents WHERE id = ? AND status IN ('uploaded','extracting') LIMIT 1",
            (doc_id, doc_id),
        )
        return await cur.fetchone() is not None

    async def _move(self, move: dict[str, Any]) -> None:
        doc_id, to = move["doc_id"], move["to"]
        self._cancel[doc_id] = cancel = threading.Event()
        self.active, self.waiting = move, False
        self.done_bytes = self.total_bytes = 0
        error = None
        try:
            await self._move_book(doc_id, to, cancel)
        except _Cancelled:
            pass
        except _InUse:
            self.waiting = True
        except places.LocationError as exc:
            error = str(exc)
        except OSError as exc:
            _log.warning("couldn't move the audio of %s", doc_id, exc_info=True)
            gone = isinstance(exc, places.AudioAway) or await asyncio.to_thread(self._gone, doc_id, to)
            if gone:
                error = None
                self.waiting = True  # a drive was taken out: again when it is back
            elif exc.errno in (errno.ENOSPC, errno.EDQUOT):
                error = "The drive is full."
            else:
                error = exc.strerror or str(exc)
        finally:
            self.active = None
            self._cancel.pop(doc_id, None)
        if not self.waiting:
            with places.changing() as s:
                if error:
                    for m in s.moves:
                        if m.get("id") == move.get("id"):
                            m["error"] = error
                else:  # not one that was asked for after this one was cancelled
                    s.moves = [m for m in s.moves if m.get("id") != move.get("id")]
        await asyncio.to_thread(places.sweep)
        await self._tell()

    @staticmethod
    def _gone(doc_id: str, to: str) -> bool:
        location = places.find(to)
        return places.is_away(get_docs_dir() / doc_id) or (location is not None and not places.available(location.path))

    async def _move_book(self, doc_id: str, to: str, cancel: threading.Event) -> None:
        doc_dir = get_docs_dir() / doc_id
        location = places.find(to)
        if location is None and to != places.INTERNAL:
            raise places.LocationError("That drive isn't in the list any more.")
        if places.location_of(doc_dir) == to or not doc_dir.is_dir():
            return
        if await self._in_use(doc_id):
            raise _InUse
        dest = (
            places.new_folder(location, doc_id) if location
            else get_docs_dir() / places.MOVING / uuid.uuid4().hex
        )
        places.busy.add(str(dest))
        try:
            with places.changing() as s:
                s.trash.append(str(dest))
            await self._copy_and_switch(doc_dir, dest, location, cancel)
        finally:
            places.busy.discard(str(dest))

    async def _copy_and_switch(
        self, doc_dir: Path, dest: Path, location: places.Location | None, cancel: threading.Event
    ) -> None:
        doc_id = doc_dir.name
        copies = [_Copy(doc_dir / k, dest / k, cancel, location) for k in places.KINDS]

        def first_passes() -> None:
            self.total_bytes = sum(c.size() for c in copies)
            free, _total = places.space(location.path if location else get_docs_dir())
            if free is not None and self.total_bytes + HEADROOM_BYTES > free:
                raise places.LocationError(
                    f"Not enough free space: this book needs {_size(self.total_bytes)}, {_size(free)} is free "
                    f"and {_size(HEADROOM_BYTES)} of that is kept free."
                )
            for c in copies:
                c.run()
            for c in copies:  # the first can take minutes, in which more was made
                c.run()
            _to_disk()

        working = asyncio.ensure_future(mixed_voices.to_the_end(first_passes))
        try:
            while not (await asyncio.wait([working], timeout=_PROGRESS_S))[0]:
                self.done_bytes = sum(c.bytes for c in copies)
                await self._tell()
            await working
        except asyncio.CancelledError:  # the app stops
            cancel.set()
            await asyncio.gather(working, return_exceptions=True)
            raise
        self._switching.add(doc_id)
        try:
            async with mixed_voices.lock(self._app):
                if await self._in_use(doc_id):
                    raise _InUse
                await mixed_voices.to_the_end(_switch, doc_dir, dest, copies, location, cancel)
        finally:
            async with self._settled:
                self._switching.discard(doc_id)
                self._settled.notify_all()
        audio_retention._forget_dirs(doc_dir / "audio")
        await asyncio.to_thread(_to_disk)  # the new links too, before the originals go


def _switch(
    doc_dir: Path, dest: Path, copies: list[_Copy], location: places.Location | None, cancel: threading.Event
) -> None:
    """Brings the copy up to date and puts it (or links to it) in the book's
    folder, in place of what is there."""
    with audio_store.AUDIO_DELETE_LOCK:
        if not doc_dir.is_dir():
            raise _Cancelled
        # Only what was copied now is flushed, not all the computer has waiting:
        # playing a book needs this lock.
        for c in copies:
            c.run(last=True)
        # After it: without its drive a book looks empty, and the copy would be too.
        if places.is_away(doc_dir):
            raise places.AudioAway(places.describe_away(doc_dir))
        _check_there(location)
        if cancel.is_set() or (location and places.find(location.id) is None):
            raise _Cancelled
        old = get_docs_dir() / places.MOVING / uuid.uuid4().hex
        places.busy.add(str(old))
        new = old / "new"
        new.mkdir(parents=True)
        if location:
            for kind in places.KINDS:
                places.make_link(new / kind, dest / kind)
        ready = new if location else dest
        was = [str(places.target(link).parent) for link in places.links_in(doc_dir)]
        with places.changing() as s:
            s.swap = {
                "doc_id": doc_dir.name, "old": str(old), "ready": str(ready),
                "had": [k for k in places.KINDS if os.path.lexists(doc_dir / k)],
            }
            s.trash += [t for t in dict.fromkeys([*was, str(old)]) if t not in s.trash]
        try:
            for kind in places.KINDS:
                if os.path.lexists(doc_dir / kind):
                    os.rename(doc_dir / kind, old / kind)
                os.rename(ready / kind, doc_dir / kind)
            with places.changing() as s:
                s.swap = None
        except OSError:
            places.undo_swap()
            raise
        finally:
            places.busy.discard(str(old))
        places.leave_if_empty(doc_dir)  # its audio was deleted meanwhile


def _size(n: int) -> str:
    """As the web app writes it."""
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(round(n / 1e6), 1)} MB"
