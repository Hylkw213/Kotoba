"""When a book changes voice (#161, ADR 46), the parts already heard keep the
voice they were made in; everything from the listener's position on uses the
new one.

A part that keeps an older voice is *hard-linked* into the folder of the
book's current voice (`audio/<engine>/<voice>/1.0/`), with a `chunk_audio`
row to match. Everything that looks up audio by the book's one voice
(playback, part lengths, word timings, the queue, exports, the phone) then
finds the kept part without knowing about it, and no database change is
needed. A part's sidecar names the voice that really made it (`engine_id`,
`voice_id`): that is how a kept part is told from the folder's own.

Only the CURRENT voice's folder ever holds kept parts. Audio it already had
of its own for such a part waits in the `0.0` speed folder beside it
(`OWN_SPEED`; a normal speed folder, so a re-extraction renames what is in
it along with the rest) and is put back when the part stops being kept.

Only within one engine: a mix of two would keep swapping models. A book that
goes to another engine is read again in its one new voice. The setting
`keep_earlier_voices` (off: a new voice is for the whole book) counts when
the voice changes; it never changes a book by itself.

`audio/mix.json` remembers which part keeps which voice and what is still to
be made. It goes with the audio, and every change to it is made under
`audio_store.AUDIO_DELETE_LOCK`, together with the files.

A stretch of the book can also be given a voice by hand (`set_range`). Its
parts are made one by one in the background, in that voice's own folder, and
linked in as they land: until then the old audio plays."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import os
import shutil
import uuid
from collections import Counter, deque
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from app.config import get_docs_dir
from app.services import audio_store, chunk_store
from app.services.engines import EngineUnreachableError

_log = logging.getLogger(__name__)

OWN_SPEED = audio_store.OWN_SPEED
TRY_AGAIN_AFTER_S = (2.0, 10.0)  # a part is tried once more than this has entries
GIVE_UP_AFTER = 3
Voice = tuple[str, str]  # (engine id, voice id)
# chunk id -> its new sidecar (None = no audio left under this voice)
Changes = dict[str, dict[str, Any] | None]


def lock(app: FastAPI) -> asyncio.Lock:
    """Held around a voice change and around deleting unused voices, so
    several quick ones happen one after the other."""
    loop = asyncio.get_running_loop()
    held = getattr(app.state, "mixed_voices_lock", None)
    if held is None or held[0] is not loop:
        held = app.state.mixed_voices_lock = (loop, asyncio.Lock())
    return held[1]


async def _to_the_end(func: Callable[..., Any], *args: Any) -> Any:
    """`func` in a thread, also waited for when cancelled: a thread goes on,
    and with `lock` let go it would move files for a voice the book has left."""
    work = asyncio.ensure_future(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        while not work.done():
            try:
                await asyncio.wait([work])
            except asyncio.CancelledError:
                pass
        raise


def _state_path(doc_id: str) -> Path:
    return get_docs_dir() / doc_id / "audio" / "mix.json"


def load_state(doc_id: str) -> dict[str, Any]:
    """`parts` and `pending` (still to be made): `{chunk id:
    [engine, voice]}`. `loose`: `[text hash, engine, voice]` of kept parts
    that a half-read book doesn't have yet (`remap`)."""
    return _load(_state_path(doc_id))


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "parts": dict(data["parts"]),
            "pending": dict(data.get("pending") or {}), "loose": list(data.get("loose") or []),
        }
    except (OSError, ValueError, KeyError, TypeError):
        return {"parts": {}, "pending": {}, "loose": []}


def _save_state(doc_id: str, state: dict[str, Any]) -> None:
    if (get_docs_dir() / doc_id).is_dir():  # never brings a deleted book's folder back
        _save(_state_path(doc_id), state)


def _save(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"mix.json.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def remap(
    doc_dir: Path, old: dict[str, Any], new: dict[str, Any], plays: dict[str, Any], *, complete: bool
) -> None:
    """The book was read again: its parts have other ids. `old`/`new`: chunk
    id -> text hash, in reading order. Every part whose text is still there
    keeps its voice. `plays`: the parts whose audio, moved along already, is
    in a kept voice; that decides which of two parts with the same text is
    the one with that voice. `complete=False` for a book of which only the first
    chapters are in yet. Call with `AUDIO_DELETE_LOCK` held."""
    path = doc_dir / "audio" / "mix.json"
    if not path.exists():
        return
    state = _load(path)

    def moved(voices: dict[str, Any], loose: list[Any], sure: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
        out = dict(sure)
        # As many entries as `sure` covers are spent on it.
        spent = Counter((new.get(c), *v) for c, v in sure.items())
        rest = []
        for h, voice, c in [(old.get(c), v, c) for c, v in voices.items()] + [(x[0], x[1:], None) for x in loose]:
            if spent[(h, *voice)] > 0:
                spent[(h, *voice)] -= 1
            elif c is not None and c not in out and h is not None and new.get(c) == h:
                out[c] = voice
            else:
                rest.append((h, voice))
        free: dict[Any, deque[str]] = {}
        for c, h in new.items():
            if c not in out:
                free.setdefault(h, deque()).append(c)
        left = []
        for h, voice in rest:
            if h is not None and free.get(h):
                out[free[h].popleft()] = voice
            elif h is not None and not complete:
                left.append([h, *voice])
        return out, left

    parts, loose = moved(state["parts"], state["loose"], plays)
    pending, _ = moved(state["pending"], [], {})
    _save(path, {**state, "parts": parts, "loose": loose, "pending": pending})


def _folder(doc_id: str, voice: Voice, speed: float = audio_store.BASE_SPEED) -> Path:
    return audio_store.chunk_audio_dir(doc_id, *voice, speed)


def _sidecar(folder: Path, chunk_id: str) -> dict[str, Any] | None:
    """The part's sidecar, if it has both of its files."""
    if not (folder / f"{chunk_id}.opus").exists():
        return None
    try:
        return json.loads((folder / f"{chunk_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _made_by(sidecar: dict[str, Any], folder_voice: Voice) -> Voice:
    return (sidecar.get("engine_id") or folder_voice[0], sidecar.get("voice_id") or folder_voice[1])


def _derived(folder: Path) -> dict[str, list[str]]:
    """The padded files in `folder`, per part. Listed once for a whole change
    (nothing adds to them while `AUDIO_DELETE_LOCK` is held): once per part
    took seconds for a long book."""
    try:
        return audio_store._index_derived(e.name for e in os.scandir(folder))
    except OSError:
        return {}


def _put_pair(src: Path, dst: Path, chunk_id: str, derived: dict[str, list[str]]) -> None:
    """`derived`: those of `dst`."""
    dst.mkdir(parents=True, exist_ok=True)
    audio_store._unlink_derived(dst / f"{chunk_id}.opus", derived.get(chunk_id, ()))
    for ext in ("opus", "json"):
        audio_store.link_or_copy(src / f"{chunk_id}.{ext}", dst / f"{chunk_id}.{ext}")


def _keep(doc_id: str, current: Voice, hashes: dict[str, Any], parts: dict[str, Any], source: Voice | None) -> Changes:
    """Links every part of `parts` into `current`'s folder. `source`: the
    voice whose folder has them all now; None = each in its own voice's.
    A part whose text changed since, or whose audio is gone, is left out."""
    folder, own = _folder(doc_id, current), _folder(doc_id, current, OWN_SPEED)
    derived, derived_own = _derived(folder), _derived(own)
    out: Changes = {}
    for chunk_id, made_by in parts.items():
        voice: Voice = (made_by[0], made_by[1])
        here = _sidecar(folder, chunk_id)
        if here is not None and here.get("text_hash") != hashes.get(chunk_id):
            here = None
        if here is not None and _made_by(here, current) == voice:
            continue
        src = _folder(doc_id, source or voice)
        sidecar = _sidecar(src, chunk_id) if src != folder else None
        if sidecar is None or sidecar.get("text_hash") != hashes.get(chunk_id):
            continue
        if here is not None and _made_by(here, current) == current:
            _put_pair(folder, own, chunk_id, derived_own)
        _put_pair(src, folder, chunk_id, derived)
        out[chunk_id] = sidecar
    return out


def _release(doc_id: str, voice: Voice, only: set[str] | None = None) -> Changes:
    """Takes the kept parts (of `only`) out of `voice`'s folder and puts back
    its own."""
    folder, own = _folder(doc_id, voice), _folder(doc_id, voice, OWN_SPEED)
    derived = _derived(folder)
    out: Changes = {}
    for jpath in list(folder.glob("*.json")):
        chunk_id = jpath.name[: -len(".json")]
        if only is not None and chunk_id not in only:
            continue
        sidecar = _sidecar(folder, chunk_id)
        if sidecar is None or _made_by(sidecar, voice) == voice:
            continue
        mine = _sidecar(own, chunk_id)
        if mine is not None:
            _put_pair(own, folder, chunk_id, derived)
        else:
            audio_store._remove_pair_locked(folder / f"{chunk_id}.opus", jpath, derived.get(chunk_id, ()))
        out[chunk_id] = mine
    if only is None:
        shutil.rmtree(own, ignore_errors=True)
    return out


def _chunks_now(doc_id: str) -> list[dict[str, Any]]:
    """The parts, with `AUDIO_DELETE_LOCK` held: a book being read again gets
    its new ones under that lock too."""
    try:
        return chunk_store.load_chunks_sync(doc_id)
    except (OSError, ValueError):
        return []


def _change_voice_sync(
    doc_id: str, old: Voice, new: Voice, chunk_id: str | None, sentence_id: str | None, keep: bool = True
) -> list[tuple[Voice, Changes]]:
    with audio_store.AUDIO_DELETE_LOCK:
        chunks = _chunks_now(doc_id)
        from_index = _index_of(chunks, chunk_id, sentence_id)
        hashes = {c["id"]: c.get("text_hash") for c in chunks}
        before = {c["id"] for c in chunks if c["index"] < from_index}
        state = load_state(doc_id)
        parts: dict[str, Any] = {}
        keep = keep and old[0] == new[0]
        if keep:
            folder = _folder(doc_id, old)
            for part in (c["id"] for c in chunks if c["id"] in before):
                sidecar = _sidecar(folder, part)
                if sidecar is not None and sidecar.get("text_hash") == hashes[part]:
                    parts[part] = list(_made_by(sidecar, old))
        # Nothing should be kept in the new folder yet; the app can have been
        # killed in the middle of an earlier change to it.
        # The old one can hold some that `state` doesn't list: of chapters a
        # half-read book doesn't have yet (`loose`).
        mixed = has_mix(doc_id)
        if not parts and not mixed:
            return []
        left = _release(doc_id, new) if mixed else {}
        pending = {c: v for c, v in state["pending"].items() if keep and c in before}
        _save_state(doc_id, {**state, "parts": parts, "pending": pending})
        # Linked into the new folder before the old one lets go of them.
        return [(new, left), (new, _keep(doc_id, new, hashes, parts, old)), (old, _release(doc_id, old))]


async def _sync(app: FastAPI, doc_id: str, results: list[tuple[Voice, Changes]]) -> None:
    """Brings the `chunk_audio` rows and the scheduler in step."""
    for voice, changes in results:
        await settle_rows(app.state.db, doc_id, changes, voice)
        for chunk_id in changes:
            app.state.scheduler.forget_chunk(doc_id, chunk_id)


_row_locks: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


async def settle_row(db: Any, doc_id: str, chunk_id: str, voice: Voice, *, unmark: bool = False) -> bool:
    """`settle_rows` for one part. Returns whether there is audio."""
    return chunk_id in await settle_rows(db, doc_id, [chunk_id], voice, unmark=unmark)


async def settle_rows(
    db: Any, doc_id: str, chunk_ids: Collection[str], voice: Voice, *, unmark: bool = False
) -> set[str]:
    """Makes the parts' rows say what is on disk, whatever raced: call it
    after changing the files, or the rows. The disk is read and the rows
    written under one lock, so the last of two callers sees everything. One
    commit for all: a book with hundreds of short stretches changes as many
    parts at once. `unmark`: nobody is making them any more, so without audio
    a part marked `synthesizing` is waiting again. Returns those with audio."""
    if not chunk_ids:
        return set()
    loop = asyncio.get_running_loop()
    held = _row_locks.get(doc_id)
    if held is None or held[0] is not loop:
        held = _row_locks[doc_id] = (loop, asyncio.Lock())

    def on_disk() -> dict[str, dict[str, Any]]:
        try:  # looked up now: the book can have been read again since the caller did
            hashes = {c["id"]: c.get("text_hash") for c in chunk_store.load_chunks_sync(doc_id)}
        except (OSError, ValueError):
            return {}
        folder, out = _folder(doc_id, voice), {}
        for chunk_id in chunk_ids:
            sidecar = _sidecar(folder, chunk_id) if chunk_id in hashes else None
            if sidecar is not None and sidecar.get("text_hash") == hashes[chunk_id]:  # not of older text
                out[chunk_id] = sidecar
        return out

    async with held[1]:
        found = await asyncio.to_thread(on_disk)
        gone = [(doc_id, c, *voice, audio_store.BASE_SPEED) for c in chunk_ids if c not in found]
        where = "WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? AND speed=? "
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        async with db.transaction() as tx:
            if gone:
                await tx.executemany(f"DELETE FROM chunk_audio {where} AND status IN ('ready','degraded')", gone)
                if unmark:
                    await tx.executemany(f"UPDATE chunk_audio SET status='pending' {where} AND status='synthesizing'", gone)
            if found:
                await tx.executemany(
                    "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, duration_s, "
                    "timing_source, attempts, error, path, updated_at) VALUES (?,?,?,?,?,?,?,?,0,NULL,?,?) "
                    "ON CONFLICT(doc_id, chunk_id, engine_id, voice_id, speed) DO UPDATE SET status = excluded.status, "
                    "error = NULL, updated_at = excluded.updated_at, path = excluded.path, "
                    "duration_s = COALESCE(excluded.duration_s, duration_s), "
                    "timing_source = COALESCE(excluded.timing_source, timing_source)",
                    [
                        (
                            doc_id, c, *voice, audio_store.BASE_SPEED, "degraded" if x.get("degraded") else "ready",
                            x.get("duration_s"), x.get("timing_source"),
                            str(audio_store.opus_path(doc_id, *voice, audio_store.BASE_SPEED, c)), now,
                        )
                        for c, x in found.items()
                    ],
                )
        return set(found)


async def settle_doc(db: Any, doc_id: str) -> None:
    """`settle_row` for every part whose row and files differ: call it after
    many rows were changed at once from what was on disk a moment before (the
    book was read again, or gets another language). Audio that landed in
    between has lost its row by then."""
    if not has_mix(doc_id):
        return

    def on_disk() -> set[tuple[str, str, str]]:
        hashes = {c["id"]: c.get("text_hash") for c in _chunks_now(doc_id)}
        out = set()
        audio = get_docs_dir() / doc_id / "audio"
        for folder in audio.glob(f"*/*/{audio_store.speed_key(audio_store.BASE_SPEED)}"):
            for path in folder.glob("*.json"):
                chunk_id = path.name[: -len(".json")]
                sidecar = _sidecar(folder, chunk_id)
                if sidecar is not None and chunk_id in hashes and sidecar.get("text_hash") == hashes[chunk_id]:
                    out.add((chunk_id, folder.parent.parent.name, folder.parent.name))
        return out

    files = await asyncio.to_thread(on_disk)
    rows = await db.execute_fetchall(
        "SELECT chunk_id, engine_id, voice_id FROM chunk_audio WHERE doc_id=? AND speed=? "
        "AND status IN ('ready','degraded')",
        (doc_id, audio_store.BASE_SPEED),
    )
    differ: dict[Voice, list[str]] = {}
    for chunk_id, engine_id, voice_id in files ^ {(r["chunk_id"], r["engine_id"], r["voice_id"]) for r in rows}:
        differ.setdefault((engine_id, voice_id), []).append(chunk_id)
    for voice, chunk_ids in differ.items():
        await settle_rows(db, doc_id, chunk_ids, voice)


async def settle_voices(db: Any, doc_id: str, voices: Collection[Voice]) -> None:
    """`settle_rows` for all parts these voices have a row for: call it after
    deleting their audio."""
    for voice in voices:
        rows = await db.execute_fetchall(
            "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
            "AND status IN ('ready','degraded')",
            (doc_id, *voice, audio_store.BASE_SPEED),
        )
        await settle_rows(db, doc_id, [r["chunk_id"] for r in rows], voice)


def has_mix(doc_id: str) -> bool:
    return _state_path(doc_id).exists()


def books_using(voice: Voice) -> set[str]:
    """The books whose `mix.json` names `voice`: for kept parts, parts still
    to be made, or kept parts the book doesn't have yet. Deleting that voice
    would leave them with parts nothing can make again (#216)."""
    wanted = list(voice)
    found = set()
    for path in get_docs_dir().glob("*/audio/mix.json"):
        state = _load(path)
        if (
            wanted in state["parts"].values()
            or wanted in state["pending"].values()
            or any(list(entry[1:3]) == wanted for entry in state["loose"])
        ):
            found.add(path.parent.parent.name)
    return found


async def _chunks(doc_id: str) -> list[dict[str, Any]]:
    try:
        return await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        return []


def _index_of(chunks: list[dict[str, Any]], chunk_id: str | None, sentence_id: str | None) -> int:
    """The part being listened to; 0 (nothing heard yet) when not known."""
    for c in chunks:
        if c["id"] == chunk_id if chunk_id else sentence_id in c.get("sentence_ids", ()):
            return c["index"]
    return 0


async def change_voice(
    app: FastAPI, doc_id: str, old: Voice, new: Voice, *, chunk_id: str | None, sentence_id: str | None
) -> None:
    """The book goes from `old` to `new` at `chunk_id` (or, when the client
    didn't say, at the saved position). Call with `lock` held. Never raises:
    without it the book just has the one voice."""
    try:
        row = await (await app.state.db.execute("SELECT keep_earlier_voices FROM settings WHERE id = 1")).fetchone()
        keep = row is None or bool(row["keep_earlier_voices"])
        results = await _to_the_end(_change_voice_sync, doc_id, old, new, chunk_id, sentence_id, keep)
        await _sync(app, doc_id, results)
    except Exception:  # noqa: BLE001
        _log.warning("keeping earlier parts of %r in their voice failed", doc_id, exc_info=True)


def _errors(app: FastAPI) -> dict[str, str]:
    held = getattr(app.state, "mixed_voices_errors", None)
    if held is None:
        held = app.state.mixed_voices_errors = {}
    return held


def _set_range_sync(
    doc_id: str, current: Voice, wanted: dict[str, Any], voice: Voice | None
) -> list[tuple[Voice, Changes]]:
    """`wanted`: part -> text hash; a part that has other text by now is left."""
    with audio_store.AUDIO_DELETE_LOCK:
        hashes = {c["id"]: c.get("text_hash") for c in _chunks_now(doc_id)}
        ids = [c for c, h in wanted.items() if hashes.get(c) == h]
        state = load_state(doc_id)
        chosen = set(ids)
        pending = {c: v for c, v in state["pending"].items() if c not in chosen}
        if voice is not None and voice != current:
            _save_state(doc_id, {**state, "pending": {**pending, **{c: list(voice) for c in ids}}})
            return []
        parts = {c: v for c, v in state["parts"].items() if c not in chosen}
        if not parts and not pending:  # one voice, so also in chapters still being read in
            state["loose"] = []
        _save_state(doc_id, {**state, "pending": pending, "parts": parts})
        return [(current, _release(doc_id, current, chosen))]


def _land_sync(
    doc_id: str, current: Voice, chunk_id: str, text_hash: Any, voice: Voice
) -> tuple[bool, list[tuple[Voice, Changes]]]:
    """`voice` has audio of the part now: the book plays it from here on.
    False when that isn't wanted any more, or the audio is of other text."""
    with audio_store.AUDIO_DELETE_LOCK:
        state = load_state(doc_id)
        if state["pending"].get(chunk_id) != list(voice):
            return False, []
        if next((c.get("text_hash") for c in _chunks_now(doc_id) if c["id"] == chunk_id), None) != text_hash:
            return False, []
        parts = {c: v for c, v in state["parts"].items() if c != chunk_id}
        if voice == current:
            changes = _release(doc_id, current, {chunk_id})
        else:
            changes = _keep(doc_id, current, {chunk_id: text_hash}, {chunk_id: voice}, None)
            parts[chunk_id] = list(voice)
        now = _sidecar(_folder(doc_id, current), chunk_id)
        if now is None or _made_by(now, current) != voice or now.get("text_hash") != text_hash:
            return False, [(current, changes)]
        pending = {c: v for c, v in state["pending"].items() if c != chunk_id}
        _save_state(doc_id, {**state, "parts": parts, "pending": pending})
        return True, [(current, changes)]


def _give_up_sync(doc_id: str, voice: Voice, chunk_id: str | None) -> None:
    """Leaves the part (None: all of them) still to be made in `voice` as it is."""
    with audio_store.AUDIO_DELETE_LOCK:
        state = load_state(doc_id)
        pending = {
            c: v for c, v in state["pending"].items() if v != list(voice) or (chunk_id is not None and c != chunk_id)
        }
        _save_state(doc_id, {**state, "pending": pending})


async def set_range(
    app: FastAPI, doc_id: str, current: Voice, chunks: list[dict[str, Any]], voice: Voice | None
) -> None:
    """`chunks` are to play in `voice`; None = in the book's own voice, made
    when the listener gets there. Call with `lock` held, then `start_making`."""
    _errors(app).pop(doc_id, None)
    results = await _to_the_end(_set_range_sync, doc_id, current, {c["id"]: c.get("text_hash") for c in chunks}, voice)
    await _sync(app, doc_id, results)
    if results:
        app.state.scheduler.retarget(doc_id)


async def _book_voice(app: FastAPI, doc_id: str) -> Voice | None:
    row = await (await app.state.db.execute("SELECT engine_id, voice_id FROM documents WHERE id=? AND deleted_at IS NULL", (doc_id,))).fetchone()
    return (row["engine_id"], row["voice_id"]) if row and row["engine_id"] and row["voice_id"] else None


async def _next_to_make(app: FastAPI, doc_id: str, pending: dict[str, Any]) -> str:
    """The first waiting part from where the listener is (the saved position),
    then those before it: a whole book can be waiting."""
    row = await (await app.state.db.execute("SELECT position_sentence_id FROM documents WHERE id=?", (doc_id,))).fetchone()
    chunks = await _chunks(doc_id)
    at = _index_of(chunks, None, row["position_sentence_id"]) if row and row["position_sentence_id"] else 0
    waiting = [c for c in chunks if c["id"] in pending]
    if not waiting:
        return next(iter(pending))  # parts the book doesn't have any more
    return next((c for c in waiting if c["index"] >= at), waiting[0])["id"]


async def _make(app: FastAPI, doc_id: str, chunk: dict[str, Any], voice: Voice) -> None:
    from app.services.export import _synthesize_at_native_speed

    key = (doc_id, chunk["id"], *voice, audio_store.BASE_SPEED)
    try:
        await app.state.engines.acquire(voice[0])
        await _synthesize_at_native_speed(
            db=app.state.db, engines=app.state.engines, doc_id=doc_id, chunk=chunk,
            engine_id=voice[0], voice_id=voice[1],
        )
    finally:
        # The queue may have been making the same part, or the book gone to
        # this voice or away from it: the row says what is there now.
        await settle_row(
            app.state.db, doc_id, chunk["id"], voice,
            unmark=key not in app.state.scheduler._job_tasks
        )


async def _why(app: FastAPI, exc: Exception, voice: Voice) -> str:
    """Why parts couldn't be made, as a sentence a listener can act on: the
    exception's own text is an httpx or engine message (#216). The log has
    the exception."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
        return "The voice for these parts was deleted."
    try:
        known = {v.get("id") for v in await app.state.engines.voices(voice[0])}
    except Exception:  # noqa: BLE001 -- an engine that is down says nothing here
        known = set()
    if known and voice[1] not in known:
        return "The voice for these parts was deleted."
    if isinstance(exc, (EngineUnreachableError, httpx.TransportError)):
        return "The speech engine isn't running."
    return "The speech engine couldn't make them."


async def make_pending(app: FastAPI, doc_id: str) -> None:
    """Makes the parts waiting for a voice, from the listener's position on,
    one at a time so that the part being listened to never waits long. A part
    that can't be made keeps the voice it had; after `GIVE_UP_AFTER` in a row the rest of that voice is
    left too. Stops for a book in the trash (`start_making` goes on when it
    is back)."""
    tries: dict[tuple[str, Voice], int] = {}
    failed_in_a_row = 0
    while True:
        pending = (await asyncio.to_thread(load_state, doc_id))["pending"]
        if not pending or await _book_voice(app, doc_id) is None:
            return
        while app.state.engines.vram_pressure:
            await asyncio.sleep(5)
        chunk_id = await _next_to_make(app, doc_id, pending)
        voice: Voice = (pending[chunk_id][0], pending[chunk_id][1])
        try:
            chunk = next((c for c in await _chunks(doc_id) if c["id"] == chunk_id), None)
            if chunk is None:
                await asyncio.to_thread(_give_up_sync, doc_id, voice, chunk_id)
                continue
            await _make(app, doc_id, chunk, voice)
            async with lock(app):
                current = await _book_voice(app, doc_id)
                if current is None:
                    return
                landed, results = await _to_the_end(
                    _land_sync, doc_id, current, chunk_id, chunk.get("text_hash"), voice
                )
                await _sync(app, doc_id, results)
                if landed:
                    failed_in_a_row = 0
                    continue
            wanted = (await asyncio.to_thread(load_state, doc_id))["pending"].get(chunk_id)
            if wanted != list(voice):
                continue  # chosen differently meanwhile
            raise RuntimeError("the audio didn't match the part")
        except Exception as exc:  # noqa: BLE001
            n = tries.get((chunk_id, voice), 0)
            tries[chunk_id, voice] = n + 1
            _log.warning("making %s of %r in %r failed (%d)", chunk_id, doc_id, voice, n + 1, exc_info=n == 0)
            if not (get_docs_dir() / doc_id).is_dir():
                return
            if n < len(TRY_AGAIN_AFTER_S) and failed_in_a_row == 0:
                await asyncio.sleep(TRY_AGAIN_AFTER_S[n])
                continue
            failed_in_a_row += 1
            _errors(app)[doc_id] = await _why(app, exc, voice)
            everything = failed_in_a_row >= GIVE_UP_AFTER
            await asyncio.to_thread(_give_up_sync, doc_id, voice, None if everything else chunk_id)
            if everything:
                failed_in_a_row = 0


def start_making(app: FastAPI, doc_id: str, *, check: bool = False) -> None:
    """Has `make_pending` run, once more if it is already busy with this
    book: it may just have found nothing left to do. `check`: `settle_doc`
    first."""
    tasks = getattr(app.state, "mixed_voices_tasks", None)
    if tasks is None:
        tasks = app.state.mixed_voices_tasks = {}
    if doc_id in tasks:
        tasks[doc_id][1] = True
        tasks[doc_id][2] |= check
        return

    async def run() -> None:
        try:
            while tasks[doc_id][1]:
                tasks[doc_id][1] = False
                if tasks[doc_id][2]:
                    tasks[doc_id][2] = False
                    await settle_doc(app.state.db, doc_id)
                await make_pending(app, doc_id)
        except Exception:  # noqa: BLE001
            _log.warning("making parts of %r in another voice stopped", doc_id, exc_info=True)
        finally:
            del tasks[doc_id]

    def ended(_task: Any) -> None:
        if tasks.get(doc_id) is entry:  # cancelled before `run` began: no `finally`
            del tasks[doc_id]

    entry: list[Any] = [None, True, check]
    tasks[doc_id] = entry
    entry[0] = asyncio.create_task(run())
    app.state.background_tasks.add(entry[0])
    entry[0].add_done_callback(app.state.background_tasks.discard)
    entry[0].add_done_callback(ended)


async def resume(app: FastAPI) -> int:
    """At startup: goes on with the books that had parts to make. All books
    with a mix are checked: the app can have been stopped between moving a
    part's audio and writing its row."""
    def waiting() -> list[str]:
        return [p.parent.parent.name for p in get_docs_dir().glob("*/audio/mix.json")]

    docs = await asyncio.to_thread(waiting)
    for doc_id in docs:
        start_making(app, doc_id, check=True)
    return len(docs)


def _plays_sync(
    doc_id: str, current: Voice, chunks: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], set[str]]:
    """The state; the sidecars of the parts that really play in another voice
    than `current` now; and which of those `current` has audio of its own
    for. Read from the files: kept audio can be gone or out of date (the text
    is read in another language now, say), and the part is then made in the
    book's own voice like any other."""
    state = load_state(doc_id)
    folder, own = _folder(doc_id, current), _folder(doc_id, current, OWN_SPEED)
    hashes = {c["id"]: c.get("text_hash") for c in chunks}
    kept: dict[str, dict[str, Any]] = {}
    has_own = set()
    for chunk_id in state["parts"]:
        sidecar = _sidecar(folder, chunk_id) if chunk_id in hashes else None
        if sidecar is None or sidecar.get("text_hash") != hashes[chunk_id] or _made_by(sidecar, current) == current:
            continue
        kept[chunk_id] = sidecar
        mine = _sidecar(own, chunk_id)
        if mine is not None and mine.get("text_hash") == hashes[chunk_id]:
            has_own.add(chunk_id)
    return state, kept, has_own


def mix_id(kept: dict[str, dict[str, Any]], current: Voice) -> str | None:
    """Changes with which part plays in which voice; None = one voice."""
    if not kept:
        return None
    parts = sorted((c, *_made_by(s, current)) for c, s in kept.items())
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def current_mix(doc_id: str, voice: Voice, chunks: list[dict[str, Any]]) -> tuple[str | None, set[str]]:
    """`mix_id`, and the kept parts `voice` has no audio of its own for: what
    has to be made to have the whole book in that one voice. Blocking."""
    if not has_mix(doc_id):
        return None, set()
    _state, kept, has_own = _plays_sync(doc_id, voice, chunks)
    return mix_id(kept, voice), set(kept) - has_own


async def describe(
    app: FastAPI, doc_id: str, current: Voice | None, chunks: list[dict[str, Any]]
) -> dict[str, Any]:
    """What the voice panel shows: how many parts keep which voice, what one
    voice for the whole book would take, and the book as stretches of one
    voice (`chunks` have `skipped`: a skipped part belongs to the stretch it
    is in)."""
    if current is None:
        return {
            "kept": [], "total_parts": len(chunks), "segments": [], "waiting": [], "mix_id": None,
            "remake_parts": 0, "remake_seconds": 0.0, "error": None,
        }
    state, kept, has_own = await asyncio.to_thread(_plays_sync, doc_id, current, chunks)
    pending = state["pending"]
    plays = {c: _made_by(s, current) for c, s in kept.items()}
    counts = Counter(plays.values())
    segments: list[dict[str, Any]] = []
    for i, c in enumerate(chunks):
        if c.get("skipped"):
            continue
        voice = tuple(pending.get(c["id"]) or plays.get(c["id"]) or current)
        last = segments[-1] if segments else None
        if last is None or (last["engine_id"], last["voice_id"]) != voice:
            last = {
                "engine_id": voice[0], "voice_id": voice[1], "first_chunk_id": c["id"], "first_index": i,
                "parts": 0, "to_make": 0,
            }
            segments.append(last)
        last.update(last_chunk_id=c["id"], end_index=i + 1)
        last["parts"] += 1
        last["to_make"] += c["id"] in pending
    remake = [s for c, s in kept.items() if c not in has_own]
    return {
        "kept": [{"engine_id": e, "voice_id": v, "parts": n} for (e, v), n in counts.items()],
        "total_parts": len(chunks), "segments": segments,
        "waiting": [i for i, c in enumerate(chunks) if c["id"] in pending],
        "mix_id": mix_id(kept, current),
        "remake_parts": len(remake), "remake_seconds": round(sum(float(s.get("duration_s") or 0) for s in remake), 1),
        "error": _errors(app).get(doc_id),
    }
