"""Where the books' audio and exports are kept (ADR 64): Kotoba's own folder,
or a folder on another drive the user added ("storage locations", as in Steam).

A book on another drive has links in its own folder, so everything else goes
on using `docs/<id>/audio` and `docs/<id>/exports` as ever:

    docs/<id>/audio   -> <location>/<id>-<random>/audio
    docs/<id>/exports -> <location>/<id>-<random>/exports

(On Windows they are junctions, which need no admin rights.) The links are the
truth about where a book is. Which locations there are, which is the default,
and what is still to be moved or deleted is in `storage.json` in the data
folder: about this computer, so not in the database, which a backup takes to
another one.

A new book's audio goes to the default location (`ensure`). Moving a book that
has audio is `services/audio_moves.py`.

**A drive that isn't connected.** Every location has a marker file, so an empty
mount point isn't taken for the drive. A book whose link leads to a missing
drive is `away`: its audio is neither made again nor forgotten, and nothing is
written to where the drive would be.

Deleting goes through `trash`: a folder on a drive that isn't there, or with a
file that is open, is deleted later (`sweep`). What a book links to is never
deleted from there, so an entry left by a crash does no harm.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.atomic_write import write_atomic
from app.config import get_data_dir, get_docs_dir

_log = logging.getLogger(__name__)

INTERNAL = "internal"  # the id of Kotoba's own folder
KINDS = ("audio", "exports")
MARKER = ".kotoba-audio"
# In the docs folder: what is being swapped in or out of a book's folder.
MOVING = ".moving"
_FOLDER_NAMES = ("Kotoba", "Kotoba audio")


class LocationError(Exception):
    """Something the user can fix; the message is for them."""


class AudioAway(OSError):
    """The drive with this book's audio isn't connected."""


@dataclass(frozen=True)
class Location:
    id: str
    path: str
    name: str


@dataclass
class State:
    locations: list[Location] = field(default_factory=list)
    default: str = INTERNAL
    moves: list[dict[str, Any]] = field(default_factory=list)  # {id, doc_id, to, error}
    trash: list[str] = field(default_factory=list)  # `<location>/<id>-<random>` or `docs/.moving/<random>`
    # The swap going on: what was in the book's folder (the kinds `had`) goes to
    # `old`, what comes instead is in `ready`.
    swap: dict[str, Any] | None = None


_lock = threading.RLock()
_cached: tuple[Path, State] | None = None
# Folders in the trash that are being filled right now (`sweep`).
busy: set[str] = set()
# Locations whose drive wasn't there when last looked at (`look`).
_down: set[str] = set()
# Books whose audio rows were written, or whose export ended, while their
# drive wasn't there.
unsure: set[str] = set()
# Locations where audio couldn't be saved (full), by id: until when
# (`time.monotonic`) nothing more is made for them.
_held: dict[str, float] = {}


def _file() -> Path:
    return get_data_dir() / "storage.json"


def state() -> State:
    """Read it only, or change it with `changing`."""
    global _cached
    path = _file()
    with _lock:
        if _cached is None or _cached[0] != path:
            _cached = (path, _read(path))
        return _cached[1]


def _read(path: Path) -> State:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return State(
            [Location(x["id"], x["path"], x["name"]) for x in data["locations"]],
            data["default"], list(data["moves"]), list(data["trash"]), data.get("swap"),
        )
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError):
        # The links still say where every book is (`adopt`).
        _log.exception("couldn't read %s; starting without it", path)
    return State()


def new_move(doc_id: str, to: str) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex, "doc_id": doc_id, "to": to, "error": None}


class changing:
    """`with changing() as s:` change `s`; it is saved at the end."""

    def __enter__(self) -> State:
        _lock.acquire()
        return state()

    def __exit__(self, exc_type: object, *_: object) -> None:
        global _cached
        try:
            if exc_type is not None:
                _cached = None  # what was changed before it failed is dropped
                return
            s = state()
            data = {
                "locations": [vars(x) for x in s.locations], "default": s.default,
                "moves": s.moves, "trash": s.trash, "swap": s.swap,
            }
            try:
                write_atomic(_file(), json.dumps(data, indent=1), fsync=True)
            except OSError:
                _cached = None
                raise
        finally:
            _lock.release()


# -- links -----------------------------------------------------------------


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def target(link: Path) -> Path:
    raw = os.readlink(link)
    return Path(raw.removeprefix("\\\\?\\"))


def make_link(link: Path, to: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(to), str(link))
    else:
        link.symlink_to(to, target_is_directory=True)


def links_in(path: Path) -> list[Path]:
    """`path` itself, or the audio and exports of the book folder `path`, as
    far as they are links."""
    if is_link(path):
        return [path]
    return [p for k in KINDS if is_link(p := path / k)]


def available(folder: str | Path) -> bool:
    try:
        return (Path(folder) / MARKER).is_file()
    except OSError:
        return False


def folder_of(link: Path) -> Path:
    """The location a book's link leads to: `<location>/<id>-<random>/audio`."""
    return target(link).parent.parent


def is_away(doc_dir: Path) -> bool:
    return any(not os.path.isdir(link) and not available(folder_of(link)) for link in links_in(doc_dir))


def look() -> dict[str, bool]:
    """Which locations are there now. Blocking: a drive can take its time."""
    global _down
    there = {x.id: available(x.path) for x in state().locations}
    _down = {os.path.normcase(x.path) for x in state().locations if not there.get(x.id, True)}
    return there


def away(doc_id: str) -> bool:
    """`is_away` as of the last `look`, without touching the drive: for the
    event loop."""
    if not _down:
        return False
    return any(os.path.normcase(str(folder_of(link))) in _down for link in links_in(get_docs_dir() / doc_id))


def _same(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def find(location_id: str) -> Location | None:
    return next((x for x in state().locations if x.id == location_id), None)


def location_of(doc_dir: Path) -> str:
    """The id of the location the book is at; its audio decides."""
    for link in links_in(doc_dir):
        at = folder_of(link)
        return next((x.id for x in state().locations if _same(x.path, at)), INTERNAL)
    return INTERNAL


def next_location(doc_dir: Path) -> str:
    """Where audio made now would go (`ensure`)."""
    s = state()
    if s.default == INTERNAL or links_in(doc_dir) or any(_has_files(doc_dir / k) for k in KINDS):
        return location_of(doc_dir)
    default = find(s.default)
    return INTERNAL if default is None or os.path.normcase(default.path) in _down else default.id


def saves_to(doc_dir: Path) -> Path:
    """The folder a failed save was for, on its own drive. Also when the book
    didn't get its place there, because of that same failure."""
    location = None if links_in(doc_dir) else find(next_location(doc_dir))
    return Path(os.path.realpath(location.path if location else doc_dir / "audio"))


def hold(doc_id: str, seconds: float) -> bool:
    """Audio of this book couldn't be saved: its location gets no more for a
    while. Returns whether others can go on, on another location."""
    if not state().locations:
        return False
    _held[next_location(get_docs_dir() / doc_id)] = time.monotonic() + seconds
    return True


def held(doc_id: str) -> bool:
    now = time.monotonic()
    for at in [at for at, until in _held.items() if until <= now]:
        del _held[at]
    return bool(_held) and next_location(get_docs_dir() / doc_id) in _held


def location_at(path: Path) -> Location | None:
    """The location `path` (resolved) is in; None also for Kotoba's own folder."""
    return next((x for x in state().locations if path.is_relative_to(os.path.realpath(x.path))), None)


def check_not_away(doc_id: str) -> None:
    """Raises `AudioAway`. For what can only be done with the audio there."""
    if away(doc_id):
        raise AudioAway(describe_away(get_docs_dir() / doc_id))


def describe_away(doc_dir: Path) -> str:
    for link in links_in(doc_dir):
        at = folder_of(link)
        name = next((x.name for x in state().locations if _same(x.path, at)), None)
        # The name first: the player has little room.
        if name:
            return f"{name} isn't connected, and this book's audio is on it ({at})."
        return f"The drive with this book's audio isn't connected: {at}."
    return "The drive with this book's audio isn't connected."


# -- a book's folders ------------------------------------------------------


def _has_files(top: Path) -> bool:
    """Also when it can't be read (a failing drive): what seems empty is deleted."""
    unread: list[OSError] = []

    def failed(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError):
            unread.append(exc)

    return any(files or unread for _root, _dirs, files in os.walk(top, onerror=failed)) or bool(unread)


def new_folder(location: Location, doc_id: str) -> Path:
    return Path(location.path) / f"{doc_id}-{uuid.uuid4().hex[:8]}"


def ensure(doc_dir: Path) -> None:
    """Call before writing a book's audio or exports: a book that has neither
    yet gets its place in the default location. Raises `AudioAway`. Call with
    `AUDIO_DELETE_LOCK` held."""
    links = links_in(doc_dir)
    if links:
        for link in links:
            if not os.path.isdir(link):
                if not available(folder_of(link)):
                    raise AudioAway(describe_away(doc_dir))
                target(link).mkdir(parents=True, exist_ok=True)  # deleted by hand
        for kind in KINDS:
            # Its audio was deleted, its exports weren't, or the other way round.
            if not os.path.lexists(doc_dir / kind):
                to = target(links[0]).parent / kind
                to.mkdir(parents=True, exist_ok=True)
                make_link(doc_dir / kind, to)
        return
    s = state()
    if s.default == INTERNAL or not doc_dir.is_dir():
        return
    location = find(s.default)
    # A missing default drive doesn't stop a new book: it stays here, and can
    # be moved. The Storage page says so.
    if location is None or not available(location.path):
        return
    folders = [doc_dir / k for k in KINDS]
    if any(_has_files(p) for p in folders):
        return  # it has its place: Kotoba's own folder
    for p in folders:
        if p.exists():
            shutil.rmtree(p)
    to = new_folder(location, doc_dir.name)
    for p in folders:
        (to / p.name).mkdir(parents=True)
        make_link(p, to / p.name)


def remove_link(link: Path) -> None:
    """Deletes a book's audio (or exports) on another drive, now or when that
    is possible, and the link. Call with `AUDIO_DELETE_LOCK` held."""
    to = target(link)
    unlink(link)
    shutil.rmtree(to, ignore_errors=True)
    if os.path.isdir(to) or not available(to.parent.parent):
        with changing() as s:
            if str(to.parent) not in s.trash:
                s.trash.append(str(to.parent))
        return
    _rmdir(to.parent)


def unlink(link: Path) -> None:
    if link.is_junction():
        os.rmdir(link)
    else:
        link.unlink()


def _rmdir(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass  # the other kind is still there


def leave_if_empty(doc_dir: Path) -> bool:
    """After a book's audio was deleted: with no exports either it has no place
    any more, and what is made next goes to the default location. Returns
    whether it left one. Call with `AUDIO_DELETE_LOCK` held."""
    links = links_in(doc_dir)
    # Away after looking: the drive can go meanwhile.
    if links and not any(_has_files(doc_dir / k) for k in KINDS) and not is_away(doc_dir):
        for link in links:
            remove_link(link)
        return True
    return False


# -- deleting what is left behind ------------------------------------------


def _in_use(folder: Path, kind: str) -> bool:
    link = get_docs_dir() / folder.name.rpartition("-")[0] / kind
    return is_link(link) and _same(target(link), folder / kind)


def sweep() -> None:
    """Deletes what is in the trash, as far as its drive is there. Blocking.
    Not during a swap: what a book has is in the trash then."""
    if state().swap is not None:
        return
    for entry in list(state().trash):
        if entry in busy:
            continue
        folder = Path(entry)
        inside = folder.parent.name == MOVING
        if not inside and not available(folder.parent):
            continue
        if inside:
            shutil.rmtree(folder, ignore_errors=True)
        else:
            for kind in KINDS:
                if not _in_use(folder, kind):
                    shutil.rmtree(folder / kind, ignore_errors=True)
            _rmdir(folder)
        left = folder.exists() if inside else any(os.path.lexists(folder / k) and not _in_use(folder, k) for k in KINDS)
        if not left and (inside or not folder.exists() or any(_in_use(folder, k) for k in KINDS)):
            with changing() as s:
                s.trash = [t for t in s.trash if t != entry]


def undo_swap() -> None:
    """A swap that failed or was cut off halfway: the book gets back all it
    had, so that its audio and exports stay together. Raises when that can't be
    done yet (a file is open, on Windows); nothing is deleted until it is."""
    swap = state().swap
    if swap is None:
        return
    doc_dir, old, ready = get_docs_dir() / swap["doc_id"], Path(swap["old"]), Path(swap["ready"])
    if doc_dir.is_dir():
        for kind in KINDS:
            put_back = os.path.lexists(old / kind)
            if os.path.lexists(doc_dir / kind) and (put_back or kind not in swap["had"]):
                # A part was made since, when this failed before: it is made again.
                taken = os.path.lexists(ready / kind)
                os.rename(doc_dir / kind, ready / (f"{kind}-{uuid.uuid4().hex}" if taken else kind))
            if put_back:
                os.rename(old / kind, doc_dir / kind)
    with changing() as s:
        s.swap = None


def clean_up() -> None:
    """At start, before anything uses the books: what a run that was cut off
    left halfway. Blocking."""
    unsure.clear()
    _held.clear()
    try:
        undo_swap()
        shutil.rmtree(get_docs_dir() / MOVING, ignore_errors=True)
    except OSError:
        _log.exception("couldn't undo a move that was cut off; trying again later")
    adopt()
    look()
    # It can have been closed before the drive was back.
    unsure.update(d for x in state().locations for d in books_at(x.id))


def adopt() -> None:
    """At start: locations the links lead to but the list doesn't have (it was
    lost, or the library was copied here)."""
    docs = get_docs_dir()
    if not docs.is_dir():
        return
    known = {os.path.normcase(x.path) for x in state().locations}
    found: dict[str, Path] = {}
    for doc in docs.iterdir():
        for link in links_in(doc):
            at = folder_of(link)
            if os.path.normcase(str(at)) not in known:
                found[os.path.normcase(str(at))] = at
    if found:
        with changing() as s:
            s.locations += [Location(uuid.uuid4().hex[:8], str(p), name_for(p)) for p in found.values()]


def library_was_restored(previous: Path) -> None:
    """A backup was put back. It brought its audio to Kotoba's own folder; the
    books go back to the drive they were on, and the audio the old library had
    there goes. `previous`: the old library's docs."""
    if not previous.is_dir():
        return
    for doc in list(previous.iterdir()):
        links = links_in(doc)
        if not links:
            continue
        at = folder_of(links[0])
        location = next((x for x in state().locations if _same(x.path, at)), None)
        now = get_docs_dir() / doc.name
        with changing() as s:
            s.trash += [t for link in links if (t := str(target(link).parent)) not in s.trash]
            if location and not links_in(now) and any(_has_files(now / k) for k in KINDS):
                s.moves = [m for m in s.moves if m["doc_id"] != doc.name]
                s.moves.append(new_move(doc.name, location.id))
        for link in links:
            unlink(link)


# -- the locations ---------------------------------------------------------


def mount_of(path: Path) -> Path:
    p = Path(os.path.abspath(path))
    while not os.path.ismount(p) and p.parent != p:
        p = p.parent
    return p


def name_for(path: Path) -> str:
    """The drive's name, else the folder's."""
    if path.drive:
        return path.drive
    mount = mount_of(path)
    if mount.name and mount != Path.home() and mount.parent != Path("/"):
        return mount.name
    return path.parent.name if path.name in _FOLDER_NAMES and path.parent.name else path.name or str(path)


def add(chosen: str, outside: list[Path]) -> Location:
    """Adds the folder, or a "Kotoba" folder in it when it holds other things
    (a whole drive). `outside`: folders it can't be in. Blocking."""
    if chosen[:2].replace("/", "\\") == "\\\\" or "\0" in chosen or not os.path.isabs(chosen):
        raise LocationError("Choose a folder on a drive of this computer.")
    folder = Path(os.path.abspath(chosen))
    if not folder.is_dir():
        raise LocationError(f"{folder} is not a folder, or it doesn't exist.")
    try:
        folder = _own_folder(folder)
        real = folder.resolve()
        for other in [get_data_dir(), *outside, *(Path(x.path) for x in state().locations)]:
            if _same(real, other.resolve()):
                raise LocationError(f"{folder} is in use by Kotoba already.")
            if real.is_relative_to(other.resolve()):
                raise LocationError(f"Choose a folder outside {other}: Kotoba uses that for something else.")
        folder.mkdir(exist_ok=True)
        write_atomic(folder / MARKER, "Kotoba keeps the audio of your books here. Manage it in Kotoba, under Storage.\n")
        _check_link(folder)
    except OSError as exc:
        raise LocationError(
            f"Kotoba can't write to {folder} ({exc.strerror or exc}). Choose a folder on it that is yours."
        ) from exc
    location = Location(uuid.uuid4().hex[:8], str(folder), name_for(folder))
    with changing() as s:
        s.locations.append(location)
    return location


def _check_link(folder: Path) -> None:
    """A junction can't lead to a network drive, for one."""
    trial = get_docs_dir() / MOVING / uuid.uuid4().hex
    trial.parent.mkdir(parents=True, exist_ok=True)
    try:
        make_link(trial, folder)
        works = (trial / MARKER).is_file()
    except OSError:
        works = False
    finally:
        if is_link(trial):
            unlink(trial)
    if not works:
        _leave(folder)
        raise LocationError(f"Kotoba can't keep audio on {folder}. Choose a drive in or connected to this computer.")


def _leave(folder: Path) -> None:
    """Takes the marker away, unless another Kotoba library uses it too."""
    try:
        if [p.name for p in folder.iterdir()] == [MARKER]:
            (folder / MARKER).unlink()
            folder.rmdir()
    except OSError:
        pass


def _own_folder(chosen: Path) -> Path:
    if available(chosen) or not any(chosen.iterdir()):
        return chosen
    for name in _FOLDER_NAMES:
        folder = chosen / name
        if not folder.exists() or available(folder) or (folder.is_dir() and not any(folder.iterdir())):
            return folder
    raise LocationError(f"{chosen} isn't empty. Choose an empty folder.")


def books_at(location_id: str) -> Iterator[str]:
    docs = get_docs_dir()
    if docs.is_dir():
        for doc in docs.iterdir():
            if links_in(doc) and location_of(doc) == location_id:
                yield doc.name


def stop_using(location_id: str, *, forget: bool) -> list[str]:
    """Before `drop`: no new book gets its place there from now on. Returns the
    books on it, which must be none unless they are given up. Call with
    `AUDIO_DELETE_LOCK` held, or a book could get its place just before."""
    books = list(books_at(location_id))
    if books and not forget:
        raise LocationError("There are books on it. Move them to another drive first.")
    if state().default == location_id:
        with changing() as s:
            s.default = INTERNAL
    return books


def drop(location_id: str) -> None:
    """Takes it off the list. Its books must be gone from it (`stop_using`)."""
    location = find(location_id)
    if location is None:
        return
    sweep()
    with changing() as s:
        s.locations = [x for x in s.locations if x.id != location_id]
        s.moves = [m for m in s.moves if m["to"] != location_id]
        # What couldn't be deleted yet goes when the drive is there again.
        s.trash = [
            t for t in s.trash
            if not _same(Path(t).parent, location.path) or t in busy or os.path.lexists(t) or not available(location.path)
        ]
    if available(location.path):
        _leave(Path(location.path))


def space(path: str | Path) -> tuple[int | None, int | None]:
    """Free and total bytes of its disk."""
    try:
        usage = shutil.disk_usage(path)
        return usage.free, usage.total
    except OSError:
        return None, None
