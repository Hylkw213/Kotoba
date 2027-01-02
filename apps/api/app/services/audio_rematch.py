"""Puts a finished extraction's `text.json`/`chunks.json` in place and moves
the book's cached audio along with its text.

Audio files are named after the chunk id, and chunk ids are positional
(`chunk-00012`): one paragraph more near the start renames every chunk after
it. `audio_store.status()` deletes a pair whose `text_hash` isn't its
chunk's, so without this nearly all of a book's audio was lost to such a
re-extraction (#98).

`install` does both steps under `audio_store.AUDIO_DELETE_LOCK`, which every
deletion of a stale pair also takes (and then looks again, see
`audio_store._remove_stale_pair`): no status check can delete audio between
the new chunk list and the renames.

Moves can chain or swap (12 -> 13 -> 14), so every moving pair first goes to
a staging folder inside its audio folder, under its new name, and from there
into place. An interrupted run leaves pairs in that folder; the document is
still `extracting` then, so the next start extracts it again and they are
picked up as sources like any other pair.

`sync_rows` brings the `chunk_audio` rows in step afterwards.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import shutil
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


from app.db import Transaction
from app.services import audio_locations, audio_store, chunk_store, mixed_voices

_log = logging.getLogger(__name__)

NEW_SUFFIX = ".tmp"  # what the extraction worker appends to both file names
EARLY_SUFFIX = ".early"  # ... and to the first chapters of a book (early_text.py)
_STAGING_PREFIX = ".moving-"

_Sig = tuple[int, int, int]


@dataclass
class _Pair:
    """One chunk's `.opus` + `.json` as found on disk."""

    folder: Path  # the audio folder, or a staging folder an interrupted run left in it
    chunk_id: str
    sig: _Sig  # of the sidecar
    text_hash: Any
    duration_s: Any
    timing_source: Any
    degraded: bool
    made_by: tuple[Any, Any] = (None, None)  # engine, voice


@dataclass
class _Plan:
    """What to do in one `<engine>/<voice>/<speed>` folder."""

    folder: Path
    kept: dict[str, _Pair] = field(default_factory=dict)
    moves: list[tuple[_Pair, str]] = field(default_factory=list)  # (pair, new chunk id)
    staging: Path | None = None


@dataclass
class Installed:
    """`install`'s result, for `sync_rows`."""

    old_hashes: dict[str, Any]
    new_hashes: dict[str, Any]
    # (engine, voice, speed folder) -> chunk id -> the pair it has now
    audio: dict[tuple[str, str, str], dict[str, _Pair]]


def _sig(st: os.stat_result) -> _Sig:
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _read(path: Path) -> tuple[_Sig, Any]:
    """The file's signature and its JSON, both of the same file: the part can
    get other audio in between, and the old one back (a hard link, so the
    very same file: `mixed_voices`)."""
    with path.open(encoding="utf-8") as f:
        return _sig(os.fstat(f.fileno())), json.loads(f.read())


def _hashes(path: Path) -> dict[str, Any]:
    """`chunk id -> text_hash` in reading order; empty when unreadable."""
    try:
        return {c["id"]: c.get("text_hash") for c in json.loads(path.read_text(encoding="utf-8"))}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _pairs_in(folder: Path) -> list[_Pair]:
    try:
        names = {e.name for e in os.scandir(folder)}
    except OSError:
        return []
    out = []
    for name in sorted(names):
        stem = name[: -len(".json")]
        if not name.endswith(".json") or f"{stem}.opus" not in names:
            continue
        try:
            sig, data = _read(folder / name)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("text_hash"):
            continue
        meta = data.get("meta")
        out.append(_Pair(
            folder, stem, sig, data["text_hash"], data.get("duration_s"), data.get("timing_source"),
            bool(data.get("degraded") or (isinstance(meta, dict) and meta.get("degraded"))),
            (data.get("engine_id"), data.get("voice_id")),
        ))
    return out


def _plan(folder: Path, new_hashes: dict[str, Any]) -> _Plan:
    """Decides who goes where and writes the moved sidecars (they name their
    chunk) to a staging folder. Changes nothing that is in use, so it runs
    without the lock."""
    plan = _Plan(folder)
    movable: list[_Pair] = []
    for pair in _pairs_in(folder):
        if new_hashes.get(pair.chunk_id) == pair.text_hash:
            plan.kept[pair.chunk_id] = pair
        else:
            movable.append(pair)
    for left in sorted(folder.glob(f"{_STAGING_PREFIX}*")):
        movable += _pairs_in(left)
    # Chunks still without audio, per text, in reading order: passages with
    # the same text each take a pair of their own.
    wanting: dict[Any, deque[str]] = {}
    for chunk_id, text_hash in new_hashes.items():
        if chunk_id not in plan.kept:
            wanting.setdefault(text_hash, deque()).append(chunk_id)
    moves = [(p, q.popleft()) for p in movable if (q := wanting.get(p.text_hash))]
    if not moves:
        return plan
    staging = folder / f"{_STAGING_PREFIX}{uuid.uuid4().hex}"
    try:
        staging.mkdir()
        for pair, new_id in moves:
            try:
                sig, data = _read(pair.folder / f"{pair.chunk_id}.json")
            except FileNotFoundError:
                sig, data = None, {}  # the same file can be back by the time of `_apply`
            if sig != pair.sig:
                pair.sig = (0, 0, 0)  # gone or replaced meanwhile: `_apply` leaves it
                continue
            data["chunk_id"] = new_id
            (staging / f"{new_id}.json").write_text(
                json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
            )
    except (OSError, ValueError):  # e.g. the disk is full
        _log.warning("can't move the cached audio in %s to its new parts", folder, exc_info=True)
        shutil.rmtree(staging, ignore_errors=True)
        return plan
    plan.moves, plan.staging = moves, staging
    return plan


def _apply(plan: _Plan) -> dict[str, _Pair]:
    """Carries out `plan` (lock held). Returns every chunk's current pair.

    A pair that can't be moved is left out and made again; the others go on.
    On Windows that happens to a file somebody is playing: it can't be
    renamed or deleted while it is open."""
    folder, staging = plan.folder, plan.staging
    out = dict(plan.kept)
    if staging is not None:
        derived = audio_store._index_derived(e.name for e in os.scandir(folder))

        def drop_derived(chunk_id: str) -> None:
            for name in derived.get(chunk_id, ()):
                (folder / name).unlink(missing_ok=True)

        # All out of the way first, so no move lands on a pair still to go.
        staged: list[tuple[_Pair, str]] = []
        for pair, new_id in plan.moves:
            old_json = pair.folder / f"{pair.chunk_id}.json"
            try:
                if _sig(old_json.stat()) != pair.sig:
                    raise FileNotFoundError(old_json)  # re-made or deleted since the plan
                (pair.folder / f"{pair.chunk_id}.opus").rename(staging / f"{new_id}.opus")
            except OSError:
                (staging / f"{new_id}.json").unlink(missing_ok=True)
                continue
            staged.append((pair, new_id))
            try:
                old_json.unlink(missing_ok=True)
                if pair.folder == folder:
                    drop_derived(pair.chunk_id)
            except OSError:
                pass  # no audio without its `.opus`; whatever comes here next clears it
        for pair, new_id in staged:
            # What is still here under this name is audio of text that is gone.
            try:
                (folder / f"{new_id}.json").unlink(missing_ok=True)
                drop_derived(new_id)
                (staging / f"{new_id}.opus").replace(folder / f"{new_id}.opus")
                (staging / f"{new_id}.json").replace(folder / f"{new_id}.json")
            except OSError:
                _log.warning("can't move cached audio to %s in %s", new_id, folder, exc_info=True)
                continue
            out[new_id] = pair
    for left in folder.glob(f"{_STAGING_PREFIX}*"):
        shutil.rmtree(left, ignore_errors=True)
    return out


def _plays(doc_dir: Path, hashes: dict[str, Any]) -> dict[str, Any]:
    """Part -> the kept voice it has now. Read again with the lock held: a
    part can have changed voice since the plans were made."""
    if not (doc_dir / "audio" / "mix.json").exists():
        return {}
    return {
        pair.chunk_id: list(pair.made_by)
        for folder in (doc_dir / "audio").glob(f"*/*/{audio_store.speed_key(audio_store.BASE_SPEED)}")
        for pair in _pairs_in(folder)
        if all(pair.made_by) and pair.made_by != (folder.parent.parent.name, folder.parent.name)
        and hashes.get(pair.chunk_id) == pair.text_hash
    }


def install(doc_dir: Path, suffix: str = NEW_SUFFIX) -> Installed:
    """Renames the worker's `text.json.tmp`/`chunks.json.tmp` (and a PDF's
    `positions.json.tmp`, which only a complete text has) into place
    (atomically, so a reader sees the old or the new file, never half of
    one) and gives every chunk whose text already had audio that audio, for
    every engine, voice and speed. Blocking: call off the event loop.

    Raises only when the new files can't be put in place; audio that can't
    be moved is logged and left to be made again."""
    new_chunks = doc_dir / f"chunks.json{suffix}"
    done = Installed(_hashes(doc_dir / "chunks.json"), _hashes(new_chunks), {})
    plans: list[_Plan] = []
    # An extraction that found no text (reported as failed) moves nothing.
    if done.new_hashes:
        for folder in sorted((doc_dir / "audio").glob("*/*/*")):
            if folder.is_dir():
                plans.append(_plan(folder, done.new_hashes))
    with audio_store.AUDIO_DELETE_LOCK:
        try:
            # Its audio couldn't get the new names, and would be thrown away later.
            if audio_locations.is_away(doc_dir):
                raise audio_locations.AudioAway(audio_locations.describe_away(doc_dir))
            for name in ("text.json", "chunks.json"):
                new = doc_dir / f"{name}{suffix}"
                if new.exists():
                    new.replace(doc_dir / name)
            if suffix == NEW_SUFFIX:
                # Sentence ids in here are the new text's: never keep the old.
                new = doc_dir / f"positions.json{suffix}"
                if new.exists():
                    new.replace(doc_dir / "positions.json")
                else:
                    (doc_dir / "positions.json").unlink(missing_ok=True)
        except OSError:
            for plan in plans:
                if plan.staging is not None:
                    shutil.rmtree(plan.staging, ignore_errors=True)
            raise
        chunk_store.invalidate_dir(doc_dir)
        for plan in plans:
            speed, voice, engine = plan.folder.name, plan.folder.parent.name, plan.folder.parent.parent.name
            try:
                done.audio[(engine, voice, speed)] = _apply(plan)
            except OSError:
                _log.warning("moving the cached audio in %s failed", plan.folder, exc_info=True)
        if done.new_hashes:
            try:
                mixed_voices.remap(
                    doc_dir, done.old_hashes, done.new_hashes, _plays(doc_dir, done.new_hashes),
                    complete=suffix == NEW_SUFFIX,
                )
            except OSError:
                _log.warning("the voices of %s's parts got lost", doc_dir, exc_info=True)
    return done


async def sync_rows(tx: Transaction, doc_id: str, done: Installed) -> None:
    """Brings the book's `chunk_audio` rows in step with `done`: a row whose
    chunk id now names other text goes (a `failed` one too, its error was
    about the old text), and every chunk with audio has a `ready`/`degraded`
    one."""
    rows = await tx.execute_fetchall(
        "SELECT chunk_id, engine_id, voice_id, speed, status FROM chunk_audio WHERE doc_id = ?", (doc_id,)
    )
    status: dict[tuple[str, str, str, str], str] = {}
    current: set[tuple[str, str, str, str]] = set()  # rows that stay and say there is audio
    gone = []
    for r in rows:
        chunk_id = r["chunk_id"]
        key = (r["engine_id"], r["voice_id"], audio_store.speed_key(r["speed"]), chunk_id)
        landed = r["status"] in ("ready", "degraded")
        if landed:
            status[key] = r["status"]
        if chunk_id in done.new_hashes and done.old_hashes.get(chunk_id) == done.new_hashes[chunk_id]:
            if landed:
                current.add(key)
        else:
            gone.append((doc_id, chunk_id, r["engine_id"], r["voice_id"], r["speed"]))
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    landed_rows = []
    for (engine, voice, speed), pairs in done.audio.items():
        for chunk_id, pair in pairs.items():
            if (engine, voice, speed, chunk_id) in current:
                continue
            # The old row knows best: `degraded` can be corrected there only.
            was = status.get((engine, voice, speed, pair.chunk_id)) or ("degraded" if pair.degraded else "ready")
            path = audio_store.chunk_audio_dir(doc_id, engine, voice, float(speed)) / f"{chunk_id}.opus"
            landed_rows.append((
                doc_id, chunk_id, engine, voice, float(speed), was, pair.duration_s, pair.timing_source, str(path), now,
            ))
    if gone:
        await tx.executemany(
            "DELETE FROM chunk_audio WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? AND speed=?", gone
        )
    if landed_rows:
        await tx.executemany(
            "INSERT OR REPLACE INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, "
            "duration_s, timing_source, path, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            landed_rows,
        )
