"""Cached-audio storage: paths, WAV -> Opus, atempo speed variants, and the
`chunk_audio` SQLite bookkeeping that backs the synthesis scheduler and the
`/audio` router.

Layout (per the plan's Storage section)::

    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.opus
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.json
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.webm  (on demand)

`speed` is the string produced by `speed_key()` (e.g. ``"1.0"``, ``"1.5"``).
The `.webm` file is a lazy `-c:a copy` remux of `.opus`, produced by
`ensure_webm()` the first time MediaSource playback (M10) requests a chunk
and cached beside it from then on -- `.opus` remains the file every engine
actually writes and what `export.py`/the desktop player read.
The sidecar JSON is the exact shape `GET .../audio/{chunk_id}.json` returns
(see the pinned M3 API contract) plus the internal `text_hash`, so a stale
cache (source re-extracted, chunk text/hash changed) can be detected without
touching the DB: `status()` checks `text_hash` against the chunk's current
hash and deletes+reports "pending" on a mismatch.

`status(chunk, ...)` is the ground truth the scheduler uses to build its
derived queue ("chunks whose status is not ready") — it only ever returns
"ready" or "pending" and is robust across restarts (it doesn't trust the
`chunk_audio` table, which can be stale after a crash mid-synthesis). The
`chunk_audio` table itself is for the richer states (`synthesizing`,
`failed`, `degraded`) the audio router and `/chunks` readiness endpoint need
to report to clients, and for the scheduler's per-chunk attempt counter.

Every engine synthesizes only at `BASE_SPEED` (1.0); every other speed is
an `ffmpeg -af atempo` derivation of that base file, written by
`derive_speed_variant` and tagged `derived_from` in its sidecar so
`status()` can tell a genuine derived variant apart from stale audio a
non-1.0 speed directory might hold from before this was the only path
(e.g. Kokoro used to synthesize speeds up to 1.5x natively).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import uuid
from pathlib import Path
from typing import Any, Literal

import aiosqlite

from app.config import get_docs_dir, get_opus_bitrate
from app.engine_schemas import SynthesizeResponse

FileStatus = Literal["ready", "pending"]
ChunkAudioStatus = Literal["pending", "synthesizing", "ready", "failed", "degraded"]


class DocumentDeleted(Exception):
    """Raised when attempting to write audio for a document that has been deleted."""

    pass


def speed_key(speed: float) -> str:
    return f"{round(speed, 1):.1f}"


# Every engine synthesizes only at this speed; every other speed is derived
# via `derive_speed_variant`'s `ffmpeg -af atempo` from that base file (see
# `Scheduler._run_job`, which hardcodes `from_speed=BASE_SPEED` for live
# playback speed changes -- `export.py` no longer uses this derivation path
# at all, since exports always run at `BASE_SPEED`/1.0). `status()` below
# refuses to serve a non-base
# speed file that isn't tagged `derived_from` this speed -- see its
# docstring for why that check exists.
BASE_SPEED = 1.0


def chunk_audio_dir(doc_id: str, engine_id: str, voice_id: str, speed: float) -> Path:
    return get_docs_dir() / doc_id / "audio" / engine_id / voice_id / speed_key(speed)


def opus_path(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.opus"


def json_path(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.json"


def webm_path(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    """The on-demand WebM/Opus remux of `opus_path(...)`, cached beside it
    -- see `ensure_webm()`. Not written by `write()`/`derive_speed_variant()`
    themselves; MediaSource playback (M10) is the only reader, `.opus`
    remains what `export.py` and the desktop player use."""
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.webm"


# -- ffmpeg helpers -------------------------------------------------------


async def _run_ffmpeg(args: list[str], input_bytes: bytes) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(input=input_bytes)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {stderr.decode(errors='replace')}")
    return stdout


async def encode_wav_to_opus(wav_bytes: bytes, bitrate: str | None = None) -> bytes:
    bitrate = bitrate or get_opus_bitrate()
    return await _run_ffmpeg(
        [
            "-i", "pipe:0",
            "-c:a", "libopus",
            "-b:a", bitrate,
            "-ac", "1",
            "-ar", "24000",
            "-f", "ogg",
            "pipe:1",
        ],
        wav_bytes,
    )


def _atempo_factors(ratio: float) -> list[float]:
    """`atempo` only accepts [0.5, 2.0] per instance; chain instances for a
    ratio outside that range (two are enough for our 0.8-3.0 speed range,
    but this recurses generally just in case)."""
    if 0.5 <= ratio <= 2.0:
        return [ratio]
    if ratio > 2.0:
        return [2.0] + _atempo_factors(ratio / 2.0)
    return [0.5] + _atempo_factors(ratio / 0.5)


async def apply_atempo_opus(opus_bytes: bytes, ratio: float, bitrate: str | None = None) -> bytes:
    bitrate = bitrate or get_opus_bitrate()
    filt = ",".join(f"atempo={f}" for f in _atempo_factors(ratio))
    return await _run_ffmpeg(
        [
            "-i", "pipe:0",
            "-af", filt,
            "-c:a", "libopus",
            "-b:a", bitrate,
            "-ac", "1",
            "-ar", "24000",
            "-f", "ogg",
            "pipe:1",
        ],
        opus_bytes,
    )


async def remux_opus_to_webm_file(opus_bytes: bytes, out_path: Path) -> None:
    """Rewraps Ogg/Opus bytes into a WebM/Opus container at `out_path` --
    `-c:a copy`, so the Opus packets themselves are untouched (a container
    remux, not a re-encode: MediaSource (M10) accepts WebM but not Ogg).

    Writes to a real (seekable) file rather than returning bytes through
    `pipe:1` like the other ffmpeg helpers here: the Matroska/WebM muxer
    only backpatches the Segment's Duration element -- what `ffprobe`
    reports as `format.duration` -- by seeking back into output it has
    already written, which a pipe can't do. Piped WebM output is a valid,
    playable file, just one with no reported duration; writing straight to
    `out_path` (`ensure_webm`'s already-unique `.tmp` path) keeps this a
    true `-c:a copy` remux while also getting a correct duration for free."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i", "pipe:0",
        "-c:a", "copy",
        "-f", "webm",
        str(out_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate(input=opus_bytes)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {stderr.decode(errors='replace')}")


# -- write / status --------------------------------------------------------


async def write(
    *,
    doc_id: str,
    chunk_id: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    synth: SynthesizeResponse,
    words: list[dict[str, Any]],
    timing_source: str,
    text_hash: str,
    degraded: bool = False,
) -> Path:
    """Encodes `synth`'s WAV to Opus and writes the chunk's `.opus` + `.json`
    sidecar. Returns the `.opus` path.

    Raises `DocumentDeleted` if the document's base directory has been deleted."""
    wav_bytes = base64.b64decode(synth.audio_wav_b64)
    opus_bytes = await encode_wav_to_opus(wav_bytes)

    d = chunk_audio_dir(doc_id, engine_id, voice_id, speed)
    doc_dir = d.parents[3]  # <docs>/<doc_id>/audio/<engine_id>/...
    # Check if the document's base directory was deleted (only if audio dir
    # exists or doc_dir is being accessed for the first time, to distinguish
    # from fresh document creation). If doc_dir exists but audio doesn't, it
    # means the doc was created but audio writing is just starting. If doc_dir
    # is missing entirely, it was deleted after synthesis started.
    if not doc_dir.exists():
        raise DocumentDeleted(f"document {doc_id!r} has been deleted")

    # Re-check immediately before mkdir to catch any delete that happened during encoding
    if not doc_dir.exists():
        raise DocumentDeleted(f"document {doc_id!r} has been deleted")

    d.mkdir(parents=True, exist_ok=True)
    opath = d / f"{chunk_id}.opus"
    jpath = d / f"{chunk_id}.json"

    sidecar = {
        "chunk_id": chunk_id,
        "engine_id": engine_id,
        "voice_id": voice_id,
        "speed": speed,
        "duration_s": synth.duration_s,
        "timing_source": timing_source,
        "words": words,
        "text_hash": text_hash,
        "degraded": degraded,
        "meta": synth.meta.model_dump(),
    }
    tmp_opath = opath.with_suffix(".opus.tmp")
    tmp_jpath = jpath.with_suffix(".json.tmp")
    tmp_opath.write_bytes(opus_bytes)
    tmp_jpath.write_text(json.dumps(sidecar), encoding="utf-8")
    tmp_opath.replace(opath)
    tmp_jpath.replace(jpath)
    return opath


# `status()`'s sidecar-parse result, cached by `(json_path, mtime_ns, size)`
# so a repeat check of an unchanged sidecar (the dominant case once a
# document is mostly `ready` -- `synthesis_summary`/`readiness_map` re-check
# every chunk on every poll) skips the open()+json.loads() and only pays for
# the stat that produced the cache key. Holds only the two fields `status()`
# actually needs (`text_hash`, `derived_from`), not the full sidecar (which
# can carry a whole chunk's word-timing list) -- bounded by clearing outright
# past `_SIDECAR_FIELD_CACHE_MAX` entries rather than tracking real LRU
# order, since a document's ready-chunk count (the cache's natural size) is
# itself bounded and a full clear just costs one cold pass after growth.
_SIDECAR_FIELD_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_SIDECAR_FIELD_CACHE_MAX = 200_000


def _sidecar_fields(jpath: Path, jstat: os.stat_result) -> dict[str, Any] | None:
    """Cached `{text_hash, derived_from}` for `jpath`, without re-opening or
    re-parsing its JSON when `jstat` (already obtained by the caller --
    `Path.stat()` or a `os.scandir` `DirEntry.stat()`) matches a previous
    lookup. Returns None on a read/parse error; the caller must treat that
    as "stale, delete the pair" the same way `status()` always has."""
    key = (str(jpath), jstat.st_mtime_ns, jstat.st_size)
    cached = _SIDECAR_FIELD_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        sidecar = json.loads(jpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    fields = {"text_hash": sidecar.get("text_hash"), "derived_from": sidecar.get("derived_from")}
    if len(_SIDECAR_FIELD_CACHE) >= _SIDECAR_FIELD_CACHE_MAX:
        _SIDECAR_FIELD_CACHE.clear()
    _SIDECAR_FIELD_CACHE[key] = fields
    return fields


def _chunk_ready(
    chunk: dict[str, Any], speed: float, opath: Path, jpath: Path, jstat: os.stat_result
) -> bool:
    """Shared ready/stale decision behind both `status()` (single chunk)
    and `_bulk_file_status()` (many chunks against one directory listing) --
    factored out so the stale-pair-deletion rule lives in exactly one place.
    See `status()`'s docstring for what "stale" means and why a non-base
    speed needs the extra `derived_from` check."""
    fields = _sidecar_fields(jpath, jstat)
    if fields is None:
        _remove_pair(opath, jpath)
        return False
    if fields["text_hash"] != chunk.get("text_hash"):
        _remove_pair(opath, jpath)
        return False
    if speed_key(speed) != speed_key(BASE_SPEED) and fields["derived_from"] != speed_key(BASE_SPEED):
        _remove_pair(opath, jpath)
        return False
    return True


def status(chunk: dict[str, Any], doc_id: str, engine_id: str, voice_id: str, speed: float) -> FileStatus:
    """Ground-truth ready/pending check: the opus+json files must exist and
    the sidecar's `text_hash` must match the chunk's *current* hash (a
    re-extraction can change `text_hash` without deleting old cached audio).
    A stale pair is deleted so it isn't mistaken for ready audio again.

    A non-`BASE_SPEED` file must also carry a `derived_from == speed_key(
    BASE_SPEED)` sidecar marker (written by `derive_speed_variant`) or it's
    treated the same as a stale pair. This catches audio left over from
    before every engine was forced through the derive-from-1.0 path
    (Kokoro used to synthesize non-1.0 speeds natively, e.g. a cached
    `kokoro/<voice>/1.5/` file that's real 1.5x-native audio, not an atempo
    derivation) -- such a file is real, playable audio, but no longer the
    file this speed is supposed to serve (native Kokoro speed turned out to
    smear words past ~1.5x -- see the hybrid-speed bug report), so it must
    not be mistaken for a valid derived variant. Deleting it here forces a
    one-time re-derivation from the base the next time this (doc, engine,
    voice, speed) is requested."""
    chunk_id = chunk["id"]
    opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
    jpath = json_path(doc_id, engine_id, voice_id, speed, chunk_id)
    if not opath.exists():
        return "pending"
    try:
        jstat = jpath.stat()
    except OSError:
        return "pending"
    if _chunk_ready(chunk, speed, opath, jpath, jstat):
        return "ready"
    return "pending"


def _list_ready_pairs(doc_id: str, engine_id: str, voice_id: str, speed: float) -> dict[str, os.stat_result]:
    """`chunk_id -> that chunk's sidecar `os.stat_result``, for every chunk
    in the (doc, engine, voice, speed) audio directory that currently has
    BOTH a `.opus` and a `.json` file -- one `os.scandir` of the directory
    instead of the 2 `Path.exists()` calls `status()` does per chunk. Used
    by `_bulk_file_status` for the "check every chunk of a document" call
    sites (`synthesis_summary`/`readiness_map`)."""
    d = chunk_audio_dir(doc_id, engine_id, voice_id, speed)
    try:
        entries = list(os.scandir(d))
    except OSError:
        return {}
    opus_stems: set[str] = set()
    json_entries: dict[str, os.DirEntry] = {}
    for entry in entries:
        name = entry.name
        if name.endswith(".opus"):
            opus_stems.add(name[: -len(".opus")])
        elif name.endswith(".json"):
            json_entries[name[: -len(".json")]] = entry
    return {stem: entry.stat() for stem, entry in json_entries.items() if stem in opus_stems}


def _bulk_file_status(
    chunks: list[dict[str, Any]], doc_id: str, engine_id: str, voice_id: str, speed: float
) -> dict[str, FileStatus]:
    """`status()`, batched over every chunk in `chunks` against one
    directory listing (`_list_ready_pairs`) instead of a fresh `2 stats +
    sidecar parse` per chunk -- semantics (stale-pair deletion included)
    are identical to `status()`, via the shared `_chunk_ready` helper, so
    the two paths can't drift apart. Synchronous and does real disk I/O for
    every chunk missing from the sidecar cache -- callers with many chunks
    (`synthesis_summary`/`readiness_map`) must run this off the event loop
    (see their own `asyncio.to_thread` use)."""
    ready_stats = _list_ready_pairs(doc_id, engine_id, voice_id, speed)
    out: dict[str, FileStatus] = {}
    for chunk in chunks:
        chunk_id = chunk["id"]
        jstat = ready_stats.get(chunk_id)
        if jstat is None:
            out[chunk_id] = "pending"
            continue
        opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
        jpath = json_path(doc_id, engine_id, voice_id, speed, chunk_id)
        out[chunk_id] = "ready" if _chunk_ready(chunk, speed, opath, jpath, jstat) else "pending"
    return out


def read_sidecar(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> dict[str, Any] | None:
    jpath = json_path(doc_id, engine_id, voice_id, speed, chunk_id)
    if not jpath.exists():
        return None
    try:
        return json.loads(jpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _remove_pair(opath: Path, jpath: Path) -> None:
    opath.unlink(missing_ok=True)
    jpath.unlink(missing_ok=True)


async def ensure_webm(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    """Returns the `.webm` remux of this chunk's already-`ready` `.opus`,
    producing it on first request and serving the cached file thereafter.
    Caller must have already confirmed `status(...) == "ready"` (i.e. the
    `.opus`/`.json` pair exists and is current) -- this never (re)derives
    base audio itself, it only rewraps it.

    Written atomically via a per-call-unique `.tmp` name (unlike `write()`/
    `derive_speed_variant()`'s fixed `.tmp` name, which is safe there
    because those run serially per chunk off the scheduler -- this can be
    hit by several concurrent GET requests for the same chunk, e.g. the
    client's Prefetcher racing ahead, so two ffmpeg runs must not be able
    to interleave writes into the same tmp file) so a concurrent reader can
    never observe a half-written file, and two racing producers each
    finish with a byte-identical, individually-valid rename."""
    wpath = webm_path(doc_id, engine_id, voice_id, speed, chunk_id)
    if wpath.exists():
        return wpath
    opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
    opus_bytes = opath.read_bytes()
    tmp_wpath = wpath.with_name(f"{wpath.name}.{uuid.uuid4().hex}.tmp")
    await remux_opus_to_webm_file(opus_bytes, tmp_wpath)
    tmp_wpath.replace(wpath)
    return wpath


# -- speed variants (non-native-speed engines) ------------------------------


async def derive_speed_variant(
    *,
    doc_id: str,
    chunk_id: str,
    engine_id: str,
    voice_id: str,
    from_speed: float,
    to_speed: float,
) -> Path:
    """Derives the `to_speed` opus+sidecar from the already-synthesized
    `from_speed` (always `BASE_SPEED`/1.0 — every caller hardcodes it) pair
    via `ffmpeg -af atempo`, scaling word timings and duration by `1/ratio`.
    Every engine goes through this for every non-1.0 speed (no engine
    synthesizes a non-1.0 speed natively — see the module-level `BASE_SPEED`
    comment and `Scheduler._run_job`). This is a live-playback-only path
    now — `export.py` always exports at `BASE_SPEED`/1.0 and never calls
    this function.

    The written sidecar carries a `derived_from: speed_key(from_speed)`
    marker `status()` checks for — see its docstring for why.

    Raises `DocumentDeleted` if the document's base directory has been deleted."""
    ratio = to_speed / from_speed
    src_opus = opus_path(doc_id, engine_id, voice_id, from_speed, chunk_id)
    src_json = json_path(doc_id, engine_id, voice_id, from_speed, chunk_id)
    if not src_opus.exists() or not src_json.exists():
        raise FileNotFoundError(f"base speed {from_speed} audio missing for {chunk_id!r}")

    # Check if the document's base directory was deleted
    doc_dir = get_docs_dir() / doc_id
    if not doc_dir.exists():
        raise DocumentDeleted(f"document {doc_id!r} has been deleted")

    src_sidecar = json.loads(src_json.read_text(encoding="utf-8"))
    opus_bytes = src_opus.read_bytes()
    new_opus_bytes = await apply_atempo_opus(opus_bytes, ratio)

    # Re-check immediately before mkdir to catch any delete that happened during atempo
    if not doc_dir.exists():
        raise DocumentDeleted(f"document {doc_id!r} has been deleted")

    scaled_words = [
        {**w, "s": w["s"] / ratio, "e": w["e"] / ratio} for w in src_sidecar.get("words") or []
    ]
    new_sidecar = {
        **src_sidecar,
        "speed": to_speed,
        "duration_s": src_sidecar["duration_s"] / ratio,
        "words": scaled_words,
        "derived_from": speed_key(from_speed),
    }

    d = chunk_audio_dir(doc_id, engine_id, voice_id, to_speed)
    d.mkdir(parents=True, exist_ok=True)
    opath = d / f"{chunk_id}.opus"
    jpath = d / f"{chunk_id}.json"
    tmp_opath = opath.with_suffix(".opus.tmp")
    tmp_jpath = jpath.with_suffix(".json.tmp")
    tmp_opath.write_bytes(new_opus_bytes)
    tmp_jpath.write_text(json.dumps(new_sidecar), encoding="utf-8")
    tmp_opath.replace(opath)
    tmp_jpath.replace(jpath)
    return opath


# -- chunk_audio table -------------------------------------------------


async def get_chunk_audio(
    db: aiosqlite.Connection, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
) -> aiosqlite.Row | None:
    cur = await db.execute(
        "SELECT * FROM chunk_audio WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? AND speed=?",
        (doc_id, chunk_id, engine_id, voice_id, speed),
    )
    return await cur.fetchone()


async def set_status(
    db: aiosqlite.Connection,
    doc_id: str,
    chunk_id: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    new_status: ChunkAudioStatus,
    *,
    duration_s: float | None = None,
    timing_source: str | None = None,
    error: str | None = None,
    path: str | None = None,
    attempts: int | None = None,
) -> None:
    row = await get_chunk_audio(db, doc_id, chunk_id, engine_id, voice_id, speed)
    if row is None:
        await db.execute(
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, "
            "duration_s, timing_source, attempts, error, path) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                doc_id, chunk_id, engine_id, voice_id, speed, new_status,
                duration_s, timing_source, attempts or 0, error, path,
            ),
        )
    else:
        fields: dict[str, Any] = {"status": new_status, "error": error}
        if duration_s is not None:
            fields["duration_s"] = duration_s
        if timing_source is not None:
            fields["timing_source"] = timing_source
        if path is not None:
            fields["path"] = path
        if attempts is not None:
            fields["attempts"] = attempts
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        await db.execute(
            f"UPDATE chunk_audio SET {set_clause} WHERE doc_id=? AND chunk_id=? AND engine_id=? "
            "AND voice_id=? AND speed=?",
            (*fields.values(), doc_id, chunk_id, engine_id, voice_id, speed),
        )
    await db.commit()


async def increment_attempts(
    db: aiosqlite.Connection, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
) -> int:
    row = await get_chunk_audio(db, doc_id, chunk_id, engine_id, voice_id, speed)
    attempts = (row["attempts"] if row else 0) + 1
    await set_status(
        db, doc_id, chunk_id, engine_id, voice_id, speed,
        row["status"] if row else "pending", attempts=attempts,
    )
    return attempts


async def readiness_map(
    db: aiosqlite.Connection,
    doc_id: str,
    chunks: list[dict[str, Any]],
    engine_id: str | None,
    voice_id: str | None,
    speed: float | None,
) -> dict[str, ChunkAudioStatus]:
    """The `readiness` map for `GET /docs/{id}/chunks`: file status (ground
    truth for "ready") layered with the `chunk_audio` table (for
    synthesizing/failed/degraded when the file isn't ready yet).

    The DB query stays on the event loop; the per-chunk file-status
    resolution (a directory listing plus, for anything not already
    sidecar-cached, real disk I/O -- see `_bulk_file_status`) runs in a
    worker thread via `asyncio.to_thread` since a large document's chunk
    count makes that a blocking-for-a-while operation, same reasoning as
    `synthesis_summary` below."""
    if not engine_id or not voice_id or speed is None:
        return {c["id"]: "pending" for c in chunks}

    cur = await db.execute(
        "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
        (doc_id, engine_id, voice_id, speed),
    )
    db_status = {r["chunk_id"]: r["status"] for r in await cur.fetchall()}

    def _compute() -> dict[str, ChunkAudioStatus]:
        file_status = _bulk_file_status(chunks, doc_id, engine_id, voice_id, speed)
        out: dict[str, ChunkAudioStatus] = {}
        for c in chunks:
            if file_status[c["id"]] == "ready":
                out[c["id"]] = "degraded" if db_status.get(c["id"]) == "degraded" else "ready"
            else:
                out[c["id"]] = db_status.get(c["id"], "pending")  # type: ignore[assignment]
        return out

    return await asyncio.to_thread(_compute)


async def synthesis_summary(
    db: aiosqlite.Connection,
    doc_id: str,
    engine_id: str | None,
    voice_id: str | None,
) -> dict[str, Any]:
    """Synthesis coverage for `GET /docs/{id}/synthesis`: overall
    ready/degraded/failed/pending/synthesizing counts plus a per-chapter
    ready/total breakdown, always at `BASE_SPEED` (every other speed is an
    `atempo` derivation of the base file -- see the module docstring -- so
    base-speed readiness IS "has this chunk been generated", independent
    of whatever playback speed the document happens to be set to).

    Resolution matches `readiness_map`: file status (ground truth for
    "ready") layered with the `chunk_audio` table for the finer-grained
    states. `ready`/`degraded` are both counted as "generated" for a
    chapter's `ready` count (and for the caller's overall `fraction`) --
    a degraded chunk has real audio, just from a fallback path.

    This is the endpoint the web Library grid calls for every ready
    document on load and every 10s for every document under 100% -- on a
    large document (up to ~7k chunks) reading+parsing `chunks.json` and
    resolving every chunk's file status used to take ~0.9s of blocking
    event-loop time per call. Both the `chunks.json` read and the file-
    status resolution now happen inside one `asyncio.to_thread` call (the
    `chunk_audio` DB query stays awaited on the loop, and its result is
    passed into the thread); returns `total` (the caller previously
    derived this itself from a `chunks` list it read up front) since the
    read now happens in here instead."""
    counts: dict[str, int] = {
        "ready": 0, "degraded": 0, "failed": 0, "pending": 0, "synthesizing": 0,
    }
    per_chapter: dict[str, dict[str, int]] = {}

    def _record(chunk: dict[str, Any], resolved: str) -> None:
        counts[resolved] = counts.get(resolved, 0) + 1
        chap = per_chapter.setdefault(chunk.get("chapter_id", ""), {"total": 0, "ready": 0})
        chap["total"] += 1
        if resolved in ("ready", "degraded"):
            chap["ready"] += 1

    db_status: dict[str, str] = {}
    if engine_id and voice_id:
        cur = await db.execute(
            "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
            (doc_id, engine_id, voice_id, BASE_SPEED),
        )
        db_status = {r["chunk_id"]: r["status"] for r in await cur.fetchall()}

    def _compute() -> dict[str, Any]:
        chunks_path = get_docs_dir() / doc_id / "chunks.json"
        chunks: list[dict[str, Any]] = []
        if chunks_path.exists():
            chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
            chunks.sort(key=lambda c: c.get("index", 0))

        if not engine_id or not voice_id:
            for c in chunks:
                _record(c, "pending")
            return {"counts": counts, "per_chapter": per_chapter, "total": len(chunks)}

        file_status = _bulk_file_status(chunks, doc_id, engine_id, voice_id, BASE_SPEED)
        for c in chunks:
            if file_status[c["id"]] == "ready":
                resolved = "degraded" if db_status.get(c["id"]) == "degraded" else "ready"
            else:
                resolved = db_status.get(c["id"], "pending")
                if resolved not in counts:
                    resolved = "pending"
            _record(c, resolved)

        return {"counts": counts, "per_chapter": per_chapter, "total": len(chunks)}

    return await asyncio.to_thread(_compute)
