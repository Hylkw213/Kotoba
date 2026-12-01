"""Cached-audio storage: paths, WAV -> Opus, and the
`chunk_audio` SQLite bookkeeping that backs the synthesis scheduler and the
`/audio` router.

Layout (per the plan's Storage section)::

    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.opus
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.json
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.pad<ms>.webm  (on demand)
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.pad<ms>.opus  (on demand)

`speed` is the string produced by `speed_key()` (e.g. ``"1.0"``, ``"1.5"``).
The `.pad<ms>.webm` / `.pad<ms>.opus` files are what continuous playback
(desktop MediaSource, phone) is served: the chunk's audio with `<ms>` of
trailing silence (`chunk_pause.tail_pause_ms`) -- `.opus` by appending
pre-encoded silence packets to the chunk's own Ogg stream (`ogg_opus`, no
re-encode), `.webm` by an ffmpeg re-encode -- produced by
`ensure_padded()` on first request and cached beside it from then on. The pad
is in the name so a changed gap/constant can never serve stale padding.
`.opus` remains the file every engine actually writes and what `export.py`
reads; the word-timing `.json` is never padded.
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

Audio is only ever produced at `BASE_SPEED` (1.0): playback speed is the
browser's own `element.playbackRate` (M10.3) and exports always run at
1.0x, so nothing derives other speeds any more. Non-1.0 speed directories
may still hold files from before that (ffmpeg `atempo` derivations tagged
`derived_from` in their sidecar, or older native-speed Kokoro output);
`status()` keeps telling those two apart.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import io
import json
import logging
import os
import uuid
import wave
from pathlib import Path
from collections.abc import Iterable
from typing import Any, Literal

import aiosqlite

from app.config import get_docs_dir, get_opus_bitrate
from app.services import chunk_store, ogg_opus, shutdown
from app.engine_schemas import SynthesizeResponse

_log = logging.getLogger(__name__)

FileStatus = Literal["ready", "pending"]
ChunkAudioStatus = Literal["pending", "synthesizing", "ready", "failed", "degraded"]


class DocumentDeleted(Exception):
    """Raised when attempting to write audio for a document that has been deleted."""

    pass


def speed_key(speed: float) -> str:
    return f"{round(speed, 1):.1f}"


# The only speed audio is produced at -- the scheduler and exports both
# synthesize at it, and the player applies speed itself. `status()` below
# refuses to serve a (legacy) non-base speed file that isn't tagged
# `derived_from` this speed -- see its docstring for why that check exists.
BASE_SPEED = 1.0


def chunk_audio_dir(doc_id: str, engine_id: str, voice_id: str, speed: float) -> Path:
    return get_docs_dir() / doc_id / "audio" / engine_id / voice_id / speed_key(speed)


def opus_path(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.opus"


def json_path(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.json"


def padded_path(
    doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str, ext: Literal["webm", "opus"], pad_ms: int
) -> Path:
    """The `.opus` re-encoded with `pad_ms` of trailing silence, as `ext`."""
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.pad{pad_ms}.{ext}"


def _index_derived(names: Iterable[str]) -> dict[str, list[str]]:
    """`chunk stem -> file names derived from that chunk's `.opus``
    (`<stem>.webm`, `<stem>.pad<N>.<ext>`), built from ONE directory
    listing so no caller needs a per-chunk glob."""
    out: dict[str, list[str]] = {}
    for name in names:
        if name.endswith(".webm"):
            out.setdefault(name[: -len(".webm")], []).append(name)
        i = name.find(".pad")
        while i != -1:
            out.setdefault(name[:i], []).append(name)
            i = name.find(".pad", i + 1)
    return out


# Single-chunk path cache: dir -> (dir st_mtime_ns when listed, derived index).
# Valid only while the directory mtime is unchanged (any create/delete bumps
# it); our own deletions re-stamp it. Keeps `status()` in a loop from
# re-listing a 10k-file directory once per stale chunk.
_DERIVED_DIR_CACHE: dict[str, tuple[int, dict[str, list[str]]]] = {}


def _unlink_derived(opath: Path, derived: Iterable[str] | None = None) -> None:
    """Drops every on-demand file derived from this `.opus` (padded
    `.webm`/`.opus`, and the unpadded `.webm` older versions wrote).
    `derived`: the file names already known from a directory index (bulk
    path); otherwise a mtime-validated cached listing is used."""
    stem = opath.name[: -len(opath.suffix)]
    d = opath.parent
    if derived is not None:
        for name in derived:
            (d / name).unlink(missing_ok=True)
        return
    key = str(d)
    try:
        mtime = d.stat().st_mtime_ns
    except OSError:
        return
    cached = _DERIVED_DIR_CACHE.get(key)
    if cached is not None and cached[0] == mtime:
        index = cached[1]
    else:
        try:
            index = _index_derived(e.name for e in os.scandir(d))
        except OSError:
            return
        if len(_DERIVED_DIR_CACHE) > 256:
            _DERIVED_DIR_CACHE.clear()
    for name in index.pop(stem, ()):
        (d / name).unlink(missing_ok=True)
    try:
        _DERIVED_DIR_CACHE[key] = (d.stat().st_mtime_ns, index)
    except OSError:
        _DERIVED_DIR_CACHE.pop(key, None)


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
        start_new_session=True,  # don't take the api's group SIGTERM (see shutdown.py)
    )
    try:
        stdout, stderr = await proc.communicate(input=input_bytes)
    finally:
        await shutdown.kill_and_reap(proc)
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


async def pad_opus_to_file(opus_bytes: bytes, out_path: Path, pad_ms: int, container: Literal["webm", "ogg"]) -> None:
    """Re-encodes Ogg/Opus bytes to Opus in `container` at `out_path` with
    `pad_ms` of silence appended (`apad`), at the same bitrate/format
    `encode_wav_to_opus` produces. (A re-encode, not a `-c:a copy` remux, since
    the silence has to be part of the stream.)

    Writes to a real (seekable) file rather than returning bytes through
    `pipe:1` like the other ffmpeg helpers here: the Matroska/WebM muxer
    only backpatches the Segment's Duration element -- what `ffprobe`
    reports as `format.duration` -- by seeking back into output it has
    already written, which a pipe can't do. Piped WebM output is a valid,
    playable file, just one with no reported duration; `out_path` is
    `ensure_padded`'s already-unique `.tmp` path."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i", "pipe:0",
        "-af", f"apad=pad_dur={pad_ms / 1000:.3f}",
        "-c:a", "libopus",
        "-b:a", get_opus_bitrate(),
        "-ac", "1",
        "-ar", "24000",
        "-f", container,
        str(out_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _, stderr = await proc.communicate(input=opus_bytes)
    finally:
        await shutdown.kill_and_reap(proc)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {stderr.decode(errors='replace')}")


# Silence packets for `ogg_opus.pad`, per bitrate: encoded once per process
# with exactly the settings `encode_wav_to_opus` uses.
_silence_packets: dict[str, list[bytes]] = {}
_silence_lock = asyncio.Lock()
_SILENCE_SOURCE_S = 3


async def _silence_for(bitrate: str) -> list[bytes]:
    cached = _silence_packets.get(bitrate)
    if cached is not None:
        return cached
    async with _silence_lock:
        cached = _silence_packets.get(bitrate)
        if cached is not None:
            return cached
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", str(_SILENCE_SOURCE_S),
            "-c:a", "libopus", "-b:a", bitrate, "-ac", "1", "-ar", "24000",
            "-f", "ogg", "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            out, err = await proc.communicate()
        finally:
            await shutdown.kill_and_reap(proc)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {err.decode(errors='replace')}")
        packets = ogg_opus.silence_packets_from(out)
        _silence_packets[bitrate] = packets
        return packets


async def _pad_ogg_fast(opus_bytes: bytes, pad_ms: int) -> bytes | None:
    """`opus_bytes` with `pad_ms` of silence appended without re-encoding
    (`ogg_opus.pad`), or None when that can't be done (unexpected stream,
    no ffmpeg for the one-off silence encode) so the caller re-encodes."""
    try:
        silence = await _silence_for(get_opus_bitrate())
        return ogg_opus.pad(opus_bytes, pad_ms, silence)
    except (ValueError, RuntimeError, OSError):
        _log.warning("fast Ogg/Opus padding failed; re-encoding with ffmpeg", exc_info=True)
        return None


# -- silent chunks ---------------------------------------------------------

SILENT_CHUNK_S = 0.4
_SILENT_SAMPLE_RATE = 24000


def has_speakable_text(text: str | None) -> bool:
    """False for text an engine can't say (blank, or no letter/digit at
    all, e.g. an EPUB scene break `* * *`): such a chunk is never sent to
    the engine (it 400s) but completed with `silent_synth()`."""
    return any(c.isalnum() for c in (text or ""))


def silent_synth() -> SynthesizeResponse:
    """A `SILENT_CHUNK_S` clip of silence shaped like an engine response
    (no words, `timing_source="none"`), so it flows through `write()`."""
    n = int(_SILENT_SAMPLE_RATE * SILENT_CHUNK_S)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SILENT_SAMPLE_RATE)
        w.writeframes(b"\x00\x00" * n)
    return SynthesizeResponse(
        sample_rate=_SILENT_SAMPLE_RATE,
        duration_s=SILENT_CHUNK_S,
        audio_wav_b64=base64.b64encode(buf.getvalue()).decode("ascii"),
        words=[],
        timing_source="none",
        meta={"gen_time_s": 0.0, "retries": 0, "degraded": False},
    )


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
    # Drop the stale padded files of the previous `.opus` before swapping
    # in the new one (ensure_padded regenerates them lazily).
    _unlink_derived(opath)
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
    chunk: dict[str, Any], speed: float, opath: Path, jpath: Path, jstat: os.stat_result,
    derived: Iterable[str] | None = None,
) -> bool:
    """Shared ready/stale decision behind both `status()` (single chunk)
    and `_bulk_file_status()` (many chunks against one directory listing) --
    factored out so the stale-pair-deletion rule lives in exactly one place.
    See `status()`'s docstring for what "stale" means and why a non-base
    speed needs the extra `derived_from` check."""
    fields = _sidecar_fields(jpath, jstat)
    if fields is None:
        _remove_pair(opath, jpath, derived)
        return False
    if fields["text_hash"] != chunk.get("text_hash"):
        _remove_pair(opath, jpath, derived)
        return False
    if speed_key(speed) != speed_key(BASE_SPEED) and fields["derived_from"] != speed_key(BASE_SPEED):
        _remove_pair(opath, jpath, derived)
        return False
    return True


def status(chunk: dict[str, Any], doc_id: str, engine_id: str, voice_id: str, speed: float) -> FileStatus:
    """Ground-truth ready/pending check: the opus+json files must exist and
    the sidecar's `text_hash` must match the chunk's *current* hash (a
    re-extraction can change `text_hash` without deleting old cached audio).
    A stale pair is deleted so it isn't mistaken for ready audio again.

    A non-`BASE_SPEED` file must also carry a `derived_from == speed_key(
    BASE_SPEED)` sidecar marker (written by the since-removed ffmpeg `atempo`
    derivation) or it's treated the same as a stale pair. This catches audio left over from
    before every engine was forced through the derive-from-1.0 path
    (Kokoro used to synthesize non-1.0 speeds natively, e.g. a cached
    `kokoro/<voice>/1.5/` file that's real 1.5x-native audio, not an atempo
    derivation) -- such a file is real, playable audio, but no longer the
    file this speed is supposed to serve (native Kokoro speed turned out to
    smear words past ~1.5x -- see the hybrid-speed bug report), so it must
    not be mistaken for a valid derived variant. Nothing produces non-1.0
    audio any more, so deleting it just reports that speed as pending."""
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


def _list_ready_pairs(
    doc_id: str, engine_id: str, voice_id: str, speed: float
) -> tuple[dict[str, os.stat_result], dict[str, list[str]]]:
    """`chunk_id -> that chunk's sidecar `os.stat_result``, for every chunk
    in the (doc, engine, voice, speed) audio directory that currently has
    BOTH a `.opus` and a `.json` file -- one `os.scandir` of the directory
    instead of the 2 `Path.exists()` calls `status()` does per chunk. Used
    by `_bulk_file_status` for the "check every chunk of a document" call
    sites (`synthesis_summary`/`readiness_map`). Also returns the derived-file
    index (`_index_derived`) from the same listing, for stale-pair cleanup."""
    d = chunk_audio_dir(doc_id, engine_id, voice_id, speed)
    try:
        entries = list(os.scandir(d))
    except OSError:
        return {}, {}
    opus_stems: set[str] = set()
    json_entries: dict[str, os.DirEntry] = {}
    for entry in entries:
        name = entry.name
        if name.endswith(".opus"):
            opus_stems.add(name[: -len(".opus")])
        elif name.endswith(".json"):
            json_entries[name[: -len(".json")]] = entry
    stats: dict[str, os.stat_result] = {}
    for stem, entry in json_entries.items():
        if stem in opus_stems:
            try:
                stats[stem] = entry.stat()
            except OSError:  # vanished concurrently
                pass
    return stats, _index_derived(e.name for e in entries)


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
    ready_stats, derived_index = _list_ready_pairs(doc_id, engine_id, voice_id, speed)
    out: dict[str, FileStatus] = {}
    for chunk in chunks:
        chunk_id = chunk["id"]
        jstat = ready_stats.get(chunk_id)
        if jstat is None:
            out[chunk_id] = "pending"
            continue
        opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
        jpath = json_path(doc_id, engine_id, voice_id, speed, chunk_id)
        out[chunk_id] = (
            "ready"
            if _chunk_ready(chunk, speed, opath, jpath, jstat, derived_index.pop(chunk_id, ()))
            else "pending"
        )
    return out


async def file_status_map(
    chunks: list[dict[str, Any]], doc_id: str, engine_id: str, voice_id: str, speed: float
) -> dict[str, FileStatus]:
    """`_bulk_file_status` run off the event loop: pure on-disk truth (no DB
    layering), for callers that must not report a stale `ready` row."""
    return await asyncio.to_thread(_bulk_file_status, chunks, doc_id, engine_id, voice_id, speed)


async def reset_missing_audio(
    db: aiosqlite.Connection,
    chunks: list[dict[str, Any]],
    doc_id: str,
    engine_id: str,
    voice_id: str,
) -> list[str]:
    """Puts every base-speed `ready`/`degraded` row of `chunks` whose audio
    is not on disk (deleted, or a stale pair removed after a re-extraction
    changed its text) back to `pending`, so the scheduler makes it again and
    completion (which reads these rows) waits for it. Returns the chunk ids
    reset. Rows for chunk ids no longer in `chunks` are left alone."""
    files = await file_status_map(chunks, doc_id, engine_id, voice_id, BASE_SPEED)
    cur = await db.execute(
        "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
        "AND status IN ('ready','degraded')",
        (doc_id, engine_id, voice_id, BASE_SPEED),
    )
    stale = [r["chunk_id"] for r in await cur.fetchall() if files.get(r["chunk_id"]) == "pending"]
    if stale:
        await db.executemany(
            "UPDATE chunk_audio SET status='pending', attempts=0, error=NULL "
            "WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? AND speed=?",
            [(doc_id, cid, engine_id, voice_id, BASE_SPEED) for cid in stale],
        )
        await db.commit()
    return stale


def read_sidecar(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> dict[str, Any] | None:
    jpath = json_path(doc_id, engine_id, voice_id, speed, chunk_id)
    if not jpath.exists():
        return None
    try:
        return json.loads(jpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _remove_pair(opath: Path, jpath: Path, derived: Iterable[str] | None = None) -> None:
    opath.unlink(missing_ok=True)
    # The lazy padded files derived from this `.opus` are now stale too.
    _unlink_derived(opath, derived)
    jpath.unlink(missing_ok=True)


async def ensure_padded(
    doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str,
    ext: Literal["webm", "opus"], pad_ms: int,
) -> Path:
    """Returns this chunk's already-`ready` `.opus` re-encoded with `pad_ms`
    of trailing silence (as WebM/Opus for MediaSource, or Ogg/Opus), producing
    it on first request and serving the cached file thereafter. Caller must
    have already confirmed `status(...) == "ready"` (i.e. the `.opus`/`.json`
    pair exists and is current) -- this never (re)derives base audio itself.

    Written atomically via a per-call-unique `.tmp` name (unlike `write()`'s
    fixed `.tmp` name, which is safe there because it runs serially per
    chunk off the scheduler -- this can be
    hit by several concurrent GET requests for the same chunk, e.g. the
    client's Prefetcher racing ahead, so two ffmpeg runs must not be able
    to interleave writes into the same tmp file) so a concurrent reader can
    never observe a half-written file, and two racing producers each
    finish with a byte-identical, individually-valid rename."""
    ppath = padded_path(doc_id, engine_id, voice_id, speed, chunk_id, ext, pad_ms)
    if ppath.exists():
        return ppath
    opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
    opus_bytes = opath.read_bytes()
    tmp_ppath = ppath.with_name(f"{ppath.name}.{uuid.uuid4().hex}.tmp")
    try:
        padded = await _pad_ogg_fast(opus_bytes, pad_ms) if ext == "opus" else None
        if padded is not None:
            tmp_ppath.write_bytes(padded)
        else:
            await pad_opus_to_file(opus_bytes, tmp_ppath, pad_ms, "webm" if ext == "webm" else "ogg")
        tmp_ppath.replace(ppath)
    finally:
        tmp_ppath.unlink(missing_ok=True)
    # The unpadded `.webm` older versions cached is never served now.
    opath.with_suffix(".webm").unlink(missing_ok=True)
    return ppath


async def opus_silence() -> list[bytes] | None:
    """The silence packets `padded_opus_bytes_sync` needs, or None when they
    can't be made (no ffmpeg): callers then use `ensure_padded`."""
    try:
        return await _silence_for(get_opus_bitrate())
    except (RuntimeError, OSError):
        _log.warning("no Opus silence packets; padding falls back to ffmpeg", exc_info=True)
        return None


def padded_opus_bytes_sync(
    doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str,
    pad_ms: int, silence: list[bytes],
) -> bytes | None:
    """`ensure_padded(..., "opus", pad_ms)`'s file contents, all in one go
    and synchronously (call off the event loop): the cached padded file, or
    -- made and cached here -- the chunk's `.opus` with pre-encoded
    [silence] appended. None when the stream can't be padded that way (the
    caller falls back to `ensure_padded`). Same atomic write as there."""
    ppath = padded_path(doc_id, engine_id, voice_id, speed, chunk_id, "opus", pad_ms)
    try:
        return ppath.read_bytes()
    except FileNotFoundError:
        pass
    opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
    try:
        padded = ogg_opus.pad(opath.read_bytes(), pad_ms, silence)
    except ValueError:
        return None
    tmp_ppath = ppath.with_name(f"{ppath.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp_ppath.write_bytes(padded)
        tmp_ppath.replace(ppath)
    finally:
        tmp_ppath.unlink(missing_ok=True)
    opath.with_suffix(".webm").unlink(missing_ok=True)
    return padded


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
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if row is None:
        await db.execute(
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, "
            "duration_s, timing_source, attempts, error, path, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                doc_id, chunk_id, engine_id, voice_id, speed, new_status,
                duration_s, timing_source, attempts or 0, error, path, now,
            ),
        )
    else:
        fields: dict[str, Any] = {"status": new_status, "error": error, "updated_at": now}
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
    ready/total breakdown, always at `BASE_SPEED` (the only speed audio is
    produced at -- see the module docstring -- so base-speed readiness IS "has this chunk been generated", independent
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
        chunks: list[dict[str, Any]] = []
        try:
            # Copy: the store's list is shared and must not be re-sorted.
            chunks = sorted(chunk_store.load_chunks_sync(doc_id), key=lambda c: c.get("index", 0))
        except FileNotFoundError:
            pass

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
                # A `ready`/`degraded` row without its audio (deleted, or
                # stale after a re-extraction changed the text) has nothing
                # to play: it is still to be made.
                if resolved not in counts or resolved in ("ready", "degraded"):
                    resolved = "pending"
            _record(c, resolved)

        return {"counts": counts, "per_chapter": per_chapter, "total": len(chunks)}

    return await asyncio.to_thread(_compute)
