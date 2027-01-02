"""Cached-audio storage: paths, WAV -> Opus, and the
`chunk_audio` SQLite bookkeeping that backs the synthesis scheduler and the
`/audio` router.

Layout (per the plan's Storage section)::

    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.opus
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.json
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.pad<ms>.webm  (on demand)
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.pad<ms>.opus  (on demand)

`speed` is the string produced by `speed_key()` (e.g. ``"1.0"``, ``"1.5"``).
Continuous playback (desktop MediaSource, phone) is served the chunk's
audio with trailing silence (`chunk_pause.tail_pause_ms`). Padded Ogg/Opus
is made per request by appending pre-encoded silence packets to the
chunk's own Ogg stream (`ogg_opus`, no re-encode; `padded_opus_bytes`) and
is NOT saved: it would be a full second copy of the part for a few silent
packets. Only what needs an ffmpeg re-encode is cached beside the chunk,
by `ensure_padded()`: `.pad<ms>.webm` always, `.pad<ms>.opus` only when
the fast path can't handle a stream. The pad is in the name so a changed
gap/constant can never serve stale padding.
Both are served at the voice's level (`voice_levels`; `.g<dB x 10>` in the
name of a cached file): the `.opus` itself stays as the engine made it.
`.opus` remains the file every engine actually writes and what `export.py`
reads; the word-timing `.json` is never padded.
The sidecar JSON, once expanded (`unpack_sidecar`), is the exact shape
`GET .../audio/{chunk_id}.json` returns (see the pinned M3 API contract) plus
the internal `text_hash`. On disk it is compact (`pack_sidecar`, `"v": 2`):
each word a `[char_start, char_end, s_ms, e_ms, w]` list, no spaces -- a
quarter of the old size, which on a compressing filesystem (btrfs zstd) also
lets most fit inline in the metadata instead of taking a 4 KB block each.
Files written by older versions (`v` absent) still read as is. A stale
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
import binascii
import copy
import datetime
import errno
import io
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
import wave
from collections import OrderedDict
from pathlib import Path
from collections.abc import Iterable
from typing import Any, Literal

import aiosqlite

from app.config import get_docs_dir, get_opus_bitrate
from app.db import Database, Reads, Transaction
from app.services.audio_parts import (
    AUDIO_DELETE_LOCK, Part, load_sidecar as load_sidecar, pack_sidecar, read_part, unpack_sidecar as unpack_sidecar,
)
from app.services import audio_locations, chunk_store, disk_space, ogg_opus, recording_parts, shutdown, voice_levels
from app.engine_schemas import SynthesizeMeta, SynthesizeResponse

_log = logging.getLogger(__name__)

# The Opus bitrate new audio is encoded at: the global
# `settings.opus_bitrate_kbps` (Settings > "Audio quality"), set at startup
# and on every change (`set_opus_bitrate_kbps`). None (before startup
# loaded it, e.g. a bare unit test) falls back to `OPUS_BITRATE` / 24k.
# Only NEW audio uses it: existing parts keep whatever they were made at,
# and a book can mix bitrates (Opus packets are self-describing, and
# `ogg_opus.pad` counts samples per packet).
_opus_bitrate: str | None = None


def set_opus_bitrate_kbps(kbps: int) -> None:
    global _opus_bitrate
    _opus_bitrate = f"{int(kbps)}k"


def current_opus_bitrate() -> str:
    return _opus_bitrate or get_opus_bitrate()

FileStatus = Literal["ready", "pending"]
ChunkAudioStatus = Literal["pending", "synthesizing", "ready", "failed", "degraded"]


class AudioDecodeError(RuntimeError):
    """The engine's audio couldn't be read (bad base64, or ffmpeg can't
    decode the WAV). The engine's fault, not the part's: see
    `_is_engine_side_exc` in `services/scheduler/job_runner.py`."""


class MissingProgramError(Exception):
    """A program Kotoba uses isn't installed. Not the part's fault: it fails
    at once, and is made again when the program is there
    (`JobRunner._rearm_missing_program`)."""

    # Program -> what the error of a part that failed without it looks like.
    # espeak-ng is missed by the engine, which says so in its answer
    # (engines/kokoro/espeak_cli.py).
    LIKE = {"ffmpeg": "ffmpeg isn't installed%", "espeak-ng": "%espeak-ng not found on PATH%"}

    def __init__(self, program: str) -> None:
        super().__init__(f"{program} isn't installed")


# No more audio is made on a disk with less than this: the database, and moving
# books off it, need some.
KEPT_FREE_BYTES = 50_000_000


class AudioWriteError(OSError):
    """Saving a part's audio failed: the disk is full, or the data folder
    isn't writable. Not the part's fault, nor the engine's, and every other
    part would fail the same way, so the scheduler keeps it pending and waits
    a while (see `JobRunner.record_transient_failure`); a full disk is told
    to the user through `disk_space`."""

    def __init__(self, exc: OSError, folder: Path | None = None) -> None:
        self.folder = folder  # where it was to go: each drive has its own space
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            message = "Not enough disk space to save audio"
        elif exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            message = "Can't save audio: Kotoba's data folder isn't writable"
        else:
            message = "Can't save audio"
        super().__init__(exc.errno, f"{message} ({exc.strerror or exc})")


class TextChanged(Exception):
    """The part has other text by now (the book was read again, or its
    language changed): audio of the old text would replace that of the new."""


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
# Not a speed: the folder where a part's own audio waits while the book plays
# that part in another voice (`services/mixed_voices.py`).
OWN_SPEED = 0.0


def chunk_audio_dir(doc_id: str, engine_id: str, voice_id: str, speed: float) -> Path:
    return get_docs_dir() / doc_id / "audio" / engine_id / voice_id / speed_key(speed)


def opus_path(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.opus"


def json_path(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> Path:
    return chunk_audio_dir(doc_id, engine_id, voice_id, speed) / f"{chunk_id}.json"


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


def _dir_mtime_ns(d: Path) -> int | None:
    try:
        return d.stat().st_mtime_ns
    except OSError:
        return None


def _unlink_derived(
    opath: Path, derived: Iterable[str] | None = None, *, mtime_before_own_unlinks: int | None = None
) -> None:
    """Drops every on-demand file derived from this `.opus` (padded
    `.webm`/`.opus`, and the unpadded `.webm` older versions wrote).
    `derived`: the file names already known from a directory index (bulk
    path); otherwise a mtime-validated cached listing is used.
    `mtime_before_own_unlinks`: the directory mtime just before the caller
    deleted non-derived files (the `.opus`/`.json` pair) itself. Those
    deletions bump the mtime but can't change the derived index, so a cache
    stamped with that earlier mtime is still valid; without this, a loop
    over stale chunks re-listed the directory for almost every chunk."""
    stem = opath.name[: -len(opath.suffix)]
    d = opath.parent
    if derived is not None:
        for name in derived:
            (d / name).unlink(missing_ok=True)
        return
    key = str(d)
    mtime = _dir_mtime_ns(d)
    if mtime is None:
        return
    cached = _DERIVED_DIR_CACHE.get(key)
    if cached is not None and cached[0] in (mtime, mtime_before_own_unlinks):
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


async def start_program(program: str, *args: str, stdin: int | None = None) -> asyncio.subprocess.Process:
    """Starts `program` with its output piped. Raises `MissingProgramError`
    when it isn't installed."""
    try:
        return await asyncio.create_subprocess_exec(
            program,
            *args,
            stdin=stdin,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,  # don't take the api's group SIGTERM (see shutdown.py)
        )
    except FileNotFoundError as exc:
        if shutil.which(program) is None:
            raise MissingProgramError(program) from exc
        raise


async def _run_ffmpeg(args: list[str], input_bytes: bytes) -> bytes:
    proc = await start_program(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, stdin=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await proc.communicate(input=input_bytes)
    finally:
        await shutdown.kill_and_reap(proc)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {stderr.decode(errors='replace')}")
    return stdout


async def encode_wav_to_opus(wav_bytes: bytes, bitrate: str | None = None) -> bytes:
    bitrate = bitrate or current_opus_bitrate()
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


VOICE_CLIP_S = 20
VOICE_CLIP_RATE = 24000


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    """Mono 16-bit samples as a WAV file."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


async def voice_clip_wav(path: Path) -> bytes:
    """The first `VOICE_CLIP_S` seconds of sound in a media file, as a mono
    16-bit WAV. Reads a file, not a pipe: an m4a's index is often at its end.
    Raises RuntimeError when ffmpeg finds no sound in it."""
    pcm = await _run_ffmpeg(
        [
            # Local files only: a playlist must not make ffmpeg open others.
            "-protocol_whitelist", "file,pipe",
            "-i", str(path),
            "-map", "0:a:0",
            "-af", "silenceremove=start_periods=1:start_threshold=-45dB",
            "-t", str(VOICE_CLIP_S),
            "-ac", "1",
            "-ar", str(VOICE_CLIP_RATE),
            "-f", "s16le",
            "pipe:1",
        ],
        b"",
    )
    if not pcm:
        raise RuntimeError("no sound")
    # Not ffmpeg's own WAV: written to a pipe, its header has no length.
    return pcm_to_wav(pcm, VOICE_CLIP_RATE)


async def pad_opus_to_file(opus_bytes: bytes, out_path: Path, pad_ms: int, container: Literal["webm", "ogg"]) -> None:
    """Re-encodes Ogg/Opus bytes to Opus in `container` at `out_path` with
    `pad_ms` of silence appended (`apad`), at the same bitrate/format
    `encode_wav_to_opus` produces. Without a pause (a recording) at a higher
    bitrate: that is encoded for the second time here. (A re-encode, not a `-c:a copy` remux, since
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
        *(["-af", f"apad=pad_dur={pad_ms / 1000:.3f}"] if pad_ms else []),
        "-c:a", "libopus",
        "-b:a", current_opus_bitrate() if pad_ms else RECORDING_BITRATE,
        "-ac", "1",
        "-ar", "24000" if pad_ms else "48000",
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
        text = stderr.decode(errors="replace")
        # ffmpeg couldn't write `out_path`: the disk is full (#243). An
        # `OSError`, like any other failed write, so the api says so (507).
        if (full := disk_space.disk_full_error(text)) is not None:
            raise full
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {text}")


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


# -- silent chunks ---------------------------------------------------------

SILENT_CHUNK_S = 0.4
RECORDING_BITRATE = "64k"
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
        meta=SynthesizeMeta(gen_time_s=0.0),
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

    Raises `DocumentDeleted` if the document's base directory has been deleted,
    `TextChanged` if the part's text isn't the one of `text_hash` any more."""
    try:
        wav_bytes = base64.b64decode(synth.audio_wav_b64, validate=True)
    except binascii.Error as exc:
        raise AudioDecodeError(f"engine audio isn't valid base64: {exc}") from exc
    try:
        opus_bytes = await encode_wav_to_opus(wav_bytes)
    except RuntimeError as exc:  # ffmpeg ran and couldn't read it
        raise AudioDecodeError(str(exc)) from exc

    def land() -> Path:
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
        tmp_opath = d / f"{chunk_id}.{uuid.uuid4().hex}.opus.tmp"
        tmp_jpath = d / f"{chunk_id}.{uuid.uuid4().hex}.json.tmp"
        # Locked from the first file on: the folder can't be deleted between
        # writing the new files and swapping them in.
        with AUDIO_DELETE_LOCK:
            try:
                current = chunk_store.chunk_by_id_from_dir_sync(doc_dir, chunk_id)
            except (OSError, ValueError):
                current = None
            if current is not None and current.get("text_hash") != text_hash:
                raise TextChanged(chunk_id)
            try:
                audio_locations.ensure(doc_dir)
                d.mkdir(parents=True, exist_ok=True)
                free = disk_space.free_bytes(d)
                if free is not None and free < KEPT_FREE_BYTES:
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
                tmp_opath.write_bytes(opus_bytes)
                tmp_jpath.write_text(pack_sidecar(sidecar), encoding="utf-8")
                target = _landing_dir(d, chunk_id, engine_id, voice_id, text_hash)
                if target is not d:
                    target.mkdir(parents=True, exist_ok=True)
                    opath, jpath = target / opath.name, target / jpath.name
                # Drop the stale padded files of the previous `.opus` before
                # swapping in the new one (ensure_padded regenerates them lazily).
                _unlink_derived(opath)
                tmp_opath.replace(opath)
                tmp_jpath.replace(jpath)
            except OSError as exc:
                # Disk full or read-only: don't leave half-written temp files
                # behind, and say what went wrong (`AudioWriteError`).
                for tmp in (tmp_opath, tmp_jpath):
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                if not doc_dir.exists():
                    raise DocumentDeleted(f"document {doc_id!r} has been deleted") from exc
                failed = AudioWriteError(exc, audio_locations.saves_to(doc_dir))
                # A first part that didn't fit: the book isn't bound to a full drive.
                try:
                    audio_locations.leave_if_empty(doc_dir)
                except OSError:
                    pass
                raise failed from exc
        return d / f"{chunk_id}.opus"

    # In a thread: `AUDIO_DELETE_LOCK` can be held for a while. A cancel
    # waits for it, so the files never land after the job has let go.
    landing = asyncio.ensure_future(asyncio.to_thread(land))
    try:
        return await asyncio.shield(landing)
    except asyncio.CancelledError:
        # Also when cancelled again meanwhile (several quick voice changes).
        while not landing.done():
            try:
                await asyncio.wait([landing])
            except asyncio.CancelledError:
                pass
        landing.exception()  # seen: the cancel is what the caller gets
        raise


def _landing_dir(folder: Path, chunk_id: str, engine_id: str, voice_id: str, text_hash: str) -> Path:
    """Where new audio goes: `folder`, unless the part there keeps another
    voice (`services/mixed_voices.py`) and is current: then it is set aside
    in the speed folder `OWN_SPEED`."""
    try:
        there = json.loads((folder / f"{chunk_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return folder
    kept = (there.get("engine_id") or engine_id, there.get("voice_id") or voice_id) != (engine_id, voice_id)
    if kept and there.get("text_hash") == text_hash and (folder / f"{chunk_id}.opus").exists():
        return folder.with_name(str(OWN_SPEED))
    return folder


# `status()`'s sidecar-parse result, cached by `(json_path, mtime_ns, size)`
# so a repeat check of an unchanged sidecar (the dominant case once a
# document is mostly `ready` -- `synthesis_summary`/`readiness_map` re-check
# every chunk on every poll) skips the open()+json.loads() and only pays for
# the stat that produced the cache key. Holds only the two fields `status()`
# actually needs (`text_hash`, `derived_from`), as a tuple, not the full
# sidecar (which can carry a whole chunk's word-timing list).
#
# Bounded least-recently-used, not by clearing outright when full: a
# library can hold more ready chunks than the cap (a stress test had 338k),
# and the phone downloading every book walks through all of them. A full
# clear then threw away the books being downloaded right now too, every
# `/audio/durations` became a cold pass re-reading every sidecar (11.8 s for
# an 11k-chunk book), and the clears came round again and again. Workers
# call this from threads (`asyncio.to_thread`), hence the lock.
_SIDECAR_FIELD_CACHE: OrderedDict[tuple[str, int, int], tuple[Any, Any]] = OrderedDict()
_SIDECAR_FIELD_CACHE_MAX = 200_000
_SIDECAR_FIELD_LOCK = threading.Lock()


def _sidecar_fields(jpath: Path, jstat: os.stat_result) -> dict[str, Any] | None:
    """Cached `{text_hash, derived_from}` for `jpath`, without re-opening or
    re-parsing its JSON when `jstat` (already obtained by the caller --
    `Path.stat()` or a `os.scandir` `DirEntry.stat()`) matches a previous
    lookup. Returns None on a read/parse error; the caller must treat that
    as "stale, delete the pair" the same way `status()` always has."""
    key = (str(jpath), jstat.st_mtime_ns, jstat.st_size)
    with _SIDECAR_FIELD_LOCK:
        cached = _SIDECAR_FIELD_CACHE.get(key)
        if cached is not None:
            _SIDECAR_FIELD_CACHE.move_to_end(key)
    if cached is not None:
        return {"text_hash": cached[0], "derived_from": cached[1]}
    try:
        sidecar = json.loads(jpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    fields = (sidecar.get("text_hash"), sidecar.get("derived_from"))
    with _SIDECAR_FIELD_LOCK:
        _SIDECAR_FIELD_CACHE[key] = fields
        while len(_SIDECAR_FIELD_CACHE) > _SIDECAR_FIELD_CACHE_MAX:
            _SIDECAR_FIELD_CACHE.popitem(last=False)
    return {"text_hash": fields[0], "derived_from": fields[1]}


def _chunk_ready(
    chunk: dict[str, Any], speed: float, opath: Path, jpath: Path, jstat: os.stat_result,
    derived: Iterable[str] | None = None,
) -> bool:
    """Shared ready/stale decision behind both `status()` (single chunk)
    and `_bulk_file_status()` (many chunks against one directory listing) --
    factored out so the stale-pair-deletion rule lives in exactly one place.
    See `status()`'s docstring for what "stale" means and why a non-base
    speed needs the extra `derived_from` check."""
    if _sidecar_matches(chunk, speed, jpath, jstat):
        return True
    return _remove_stale_pair(chunk, speed, opath, jpath, derived)


def _sidecar_matches(chunk: dict[str, Any], speed: float, jpath: Path, jstat: os.stat_result) -> bool:
    fields = _sidecar_fields(jpath, jstat)
    if fields is None or fields["text_hash"] != chunk.get("text_hash"):
        return False
    return speed_key(speed) == speed_key(BASE_SPEED) or fields["derived_from"] == speed_key(BASE_SPEED)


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
    key = (doc_id, engine_id, voice_id, speed_key(speed))
    sig = tuple((c["id"], c.get("text_hash")) for c in chunks)
    try:
        dir_mtime: int | None = os.stat(chunk_audio_dir(doc_id, engine_id, voice_id, speed)).st_mtime_ns
    except OSError:
        dir_mtime = None
    if dir_mtime is not None:
        with _BULK_STATUS_LOCK:
            hit = _BULK_STATUS_CACHE.get(key)
            if hit is not None and hit[0] == dir_mtime and hit[1] == sig:
                _BULK_STATUS_CACHE.move_to_end(key)
                return dict(hit[2])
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
    # Only a folder that has been still for a while is remembered: file
    # times are coarse (a few ms), so a part written in the same tick as
    # this listing could otherwise leave its folder's mtime unchanged.
    if dir_mtime is not None and time.time_ns() - dir_mtime > _BULK_STATUS_SETTLED_NS:
        with _BULK_STATUS_LOCK:
            _BULK_STATUS_CACHE[key] = (dir_mtime, sig, dict(out))
            _BULK_STATUS_CACHE.move_to_end(key)
            while len(_BULK_STATUS_CACHE) > _BULK_STATUS_CACHE_MAX:
                _BULK_STATUS_CACHE.popitem(last=False)
    return out


# `_bulk_file_status` results per (doc, engine, voice, speed), reused while
# the audio folder's mtime and the chunk list (ids + text hashes) are
# unchanged. Every change to what is ready goes through the folder: audio
# is written as temp files renamed into place, and stale pairs are deleted,
# so the folder's mtime moves. Without it, every "which parts are ready"
# question listed the folder and checked every part: ~1 s for a long book on
# a busy desktop, asked by `/audio/durations` (each phone download's look),
# `/synthesis` and `GET /api/generation` (every queued book, polled every
# few seconds by the desktop Queue page and the phone's Downloads) -- with
# all 66 books of a library queued from the phone, 3.5 s per queue read.
_BULK_STATUS_CACHE: OrderedDict[tuple[str, str, str, str], tuple[int, tuple, dict[str, FileStatus]]] = OrderedDict()
_BULK_STATUS_CACHE_MAX = 64
_BULK_STATUS_SETTLED_NS = 2_000_000_000
_BULK_STATUS_LOCK = threading.Lock()


async def file_status_map(
    chunks: list[dict[str, Any]], doc_id: str, engine_id: str, voice_id: str, speed: float
) -> dict[str, FileStatus]:
    """`_bulk_file_status` run off the event loop: pure on-disk truth (no DB
    layering), for callers that must not report a stale `ready` row."""
    return await asyncio.to_thread(_bulk_file_status, chunks, doc_id, engine_id, voice_id, speed)


async def reset_missing_audio(
    db: Database,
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
    if audio_locations.away(doc_id):
        return []  # on a drive that isn't connected: not gone
    # The rows first: a part's file is there before its row says so, so one
    # that lands in between isn't taken for missing. The other way round it
    # went back to `pending` with its audio on disk, and its book hung.
    rows = await db.execute_fetchall(
        "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
        "AND status IN ('ready','degraded')",
        (doc_id, engine_id, voice_id, BASE_SPEED),
    )
    files = await file_status_map(chunks, doc_id, engine_id, voice_id, BASE_SPEED)
    stale = [r["chunk_id"] for r in rows if files.get(r["chunk_id"]) == "pending"]
    if stale:
        async with db.transaction() as tx:
            await tx.executemany(
                "UPDATE chunk_audio SET status='pending', attempts=0, error=NULL "
                "WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? AND speed=?",
                [(doc_id, cid, engine_id, voice_id, BASE_SPEED) for cid in stale],
            )
    return stale


def read_sidecar(doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str) -> dict[str, Any] | None:
    jpath = json_path(doc_id, engine_id, voice_id, speed, chunk_id)
    if not jpath.exists():
        return None
    try:
        return load_sidecar(jpath)
    except (ValueError, OSError):
        return None


_SIDECARS_COMPACTED_MARKER = ".sidecars-v2"

def remove_tree(path: Path, ignore_errors: bool = False) -> None:
    """`shutil.rmtree(path)` under `AUDIO_DELETE_LOCK`, with what a book keeps
    on another drive. Blocking."""
    with AUDIO_DELETE_LOCK:
        for link in audio_locations.links_in(path):
            audio_locations.remove_link(link)
            if link == path:
                return
        shutil.rmtree(path, ignore_errors)


def link_or_copy(src: Path, dst: Path) -> None:
    """`dst` becomes the same file as `src` (a copy where links don't work)."""
    tmp = dst.with_name(f"{dst.name}.{uuid.uuid4().hex}.tmp")
    try:
        try:
            os.link(src, tmp)
        except FileNotFoundError:
            raise
        except OSError:
            shutil.copy2(src, tmp)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def compact_sidecars_sync() -> tuple[int, int, int] | None:
    """One-off: rewrites every word-timing sidecar older versions wrote in
    the compact format. Returns `(files, bytes before, bytes after)`, or
    None if it already ran (marker file) or shutdown interrupted it (it
    picks up again next start; done files are skipped). Blocking: call off
    the event loop. A file that changes while being rewritten (the part was
    re-made) is left as the new one."""
    docs = get_docs_dir()
    marker = docs / _SIDECARS_COMPACTED_MARKER
    if marker.exists() or not docs.is_dir():
        return None
    n = before = after = 0
    for doc in os.scandir(docs):
        audio = Path(doc.path) / "audio"
        if not doc.is_dir() or not audio.is_dir():
            continue
        for jpath in audio.glob("*/*/*/*.json"):
            if shutdown.is_shutting_down():
                return None
            try:
                st = jpath.stat()
                raw = jpath.read_bytes()
                data = json.loads(raw)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or "v" in data:
                continue
            packed = pack_sidecar(data).encode()
            tmp = jpath.with_name(f"{jpath.name}.{uuid.uuid4().hex}.tmp")
            # Locked from the tmp write to the rename: a delete then either
            # finished first (the stat below fails, nothing is put back) or
            # starts after, and removes the new file like any other.
            with AUDIO_DELETE_LOCK:
                try:
                    tmp.write_bytes(packed)
                    cur = jpath.stat()
                    if (cur.st_mtime_ns, cur.st_size, cur.st_ino) != (st.st_mtime_ns, st.st_size, st.st_ino):
                        continue
                    tmp.replace(jpath)
                except OSError:
                    continue
                finally:
                    tmp.unlink(missing_ok=True)
            n += 1
            before += len(raw)
            after += len(packed)
    marker.touch()
    return n, before, after


def _remove_pair(opath: Path, jpath: Path, derived: Iterable[str] | None = None) -> None:
    with AUDIO_DELETE_LOCK:
        _remove_pair_locked(opath, jpath, derived)


def _remove_pair_locked(opath: Path, jpath: Path, derived: Iterable[str] | None = None) -> None:
    before = _dir_mtime_ns(opath.parent) if derived is None else None
    opath.unlink(missing_ok=True)
    jpath.unlink(missing_ok=True)
    # The lazy padded files derived from this `.opus` are now stale too.
    _unlink_derived(opath, derived, mtime_before_own_unlinks=before)


def _same_recording(chunk: dict[str, Any], jpath: Path) -> bool:
    """A part read by a person (`recordings/`) whose words are only
    pronounced differently by now: it stays what it was, with the new hash."""
    try:
        sidecar = json.loads(jpath.read_text(encoding="utf-8"))
        if not recording_parts.still_fits(sidecar, chunk):
            return False
        tmp = jpath.with_name(f"{jpath.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(
            json.dumps({**sidecar, "text_hash": chunk.get("text_hash")}, separators=(",", ":"), ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(jpath)
    except (OSError, ValueError, AttributeError):
        return False
    return True


def _remove_stale_pair(
    chunk: dict[str, Any], speed: float, opath: Path, jpath: Path, derived: Iterable[str] | None
) -> bool:
    """Deletes a pair that looked stale, unless a second look under the lock
    says otherwise; returns whether the chunk has its audio after all.

    A re-extraction changes the chunk list and renames the audio to match
    while holding this lock (`audio_rematch.install`). A check that started
    before it has the old `chunk`, or the old file's stat, and must not
    delete what is now another chunk's audio, or this chunk's own."""
    with AUDIO_DELETE_LOCK:
        try:
            if _sidecar_matches(chunk, speed, jpath, jpath.stat()) and opath.exists():
                return True
        except OSError:
            pass
        doc_dir = opath.parents[4]  # <docs>/<doc_id>/audio/<engine>/<voice>/<speed>/<file>
        try:
            current = chunk_store.chunk_by_id_from_dir_sync(doc_dir, chunk["id"])
        except (OSError, ValueError):
            current = None
        if current is not None and current.get("text_hash") != chunk.get("text_hash"):
            return False  # the caller's chunk list is outdated
        if _same_recording(current or chunk, jpath):
            return opath.exists()
        _remove_pair_locked(opath, jpath, derived)
        return False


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
    finish with a byte-identical, individually-valid rename.

    For Ogg/Opus use `padded_opus_bytes` (nothing saved); this is its
    fallback for a stream the fast path can't pad, and always re-encodes."""
    opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
    tmp_ppath = opath.with_name(f"{chunk_id}.pad{pad_ms}.{ext}.{uuid.uuid4().hex}.tmp")
    try:
        while True:
            part = await asyncio.to_thread(read_part, opath)
            ppath, gain = await asyncio.to_thread(_levelled_path, opath, pad_ms, ext, part)
            if ppath.exists():
                return ppath
            made_from = part.stat
            try:
                await pad_opus_to_file(_louder(part.opus, gain), tmp_ppath, pad_ms, "webm" if ext == "webm" else "ogg")
            except RuntimeError:
                opath.stat()  # FileNotFoundError: its folder was deleted meanwhile
                raise
            # Saved only if it is still this part's audio: it can be made
            # again meanwhile, or be another part's after a re-extraction
            # (`audio_rematch`), and nothing would ever replace the copy.
            with AUDIO_DELETE_LOCK:
                now = opath.stat()
                if (now.st_ino, now.st_mtime_ns) == (made_from.st_ino, made_from.st_mtime_ns):
                    tmp_ppath.replace(ppath)
                    break
    except OSError as exc:
        if disk_space.is_storage_error(exc):  # of the book's drive
            raise AudioWriteError(exc, opath.parent) from exc
        raise
    finally:
        tmp_ppath.unlink(missing_ok=True)
    # The unpadded `.webm` older versions cached is never served now.
    opath.with_suffix(".webm").unlink(missing_ok=True)
    if gain:  # nor the one without the gain
        opath.with_name(f"{chunk_id}.pad{pad_ms}.{ext}").unlink(missing_ok=True)
    return ppath


async def padded_bytes(
    doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str,
    ext: Literal["webm", "opus"], pad_ms: int,
) -> bytes:
    """`ensure_padded`'s file. What is made can be played also when its drive
    has no room for that file, or is read-only."""
    args = doc_id, engine_id, voice_id, speed, chunk_id
    try:
        # Read now, not while sending: it could be gone by then.
        return await asyncio.to_thread((await ensure_padded(*args, ext, pad_ms)).read_bytes)
    except AudioWriteError as exc:
        opath = opus_path(*args)
        part = await asyncio.to_thread(read_part, opath)
        _path, gain = await asyncio.to_thread(_levelled_path, opath, pad_ms, ext, part)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / f"part.{ext}"
                await pad_opus_to_file(_louder(part.opus, gain), out, pad_ms, "webm" if ext == "webm" else "ogg")
                return await asyncio.to_thread(out.read_bytes)
        except OSError:
            raise exc from None


def _levelled_path(opath: Path, pad_ms: int, ext: str, part: Part | None = None) -> tuple[Path, float]:
    """The padded file's path and the gain in it (`voice_levels`), which is
    in the name so another gain is never served from the cache."""
    gain = voice_levels.gain_db(opath, part)
    level = f".g{round(gain * 10)}" if gain else ""
    return opath.with_name(f"{opath.stem}.pad{pad_ms}{level}.{ext}"), gain


def _louder(opus_bytes: bytes, gain: float) -> bytes:
    try:
        return ogg_opus.with_gain(opus_bytes, gain)
    except ValueError:
        return opus_bytes


async def padded_opus_bytes(
    doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str, pad_ms: int,
) -> bytes:
    """This chunk's `.opus` with `pad_ms` of trailing silence, as Ogg/Opus
    bytes: silence packets appended in memory (nothing saved), or -- for a
    stream that can't be padded that way -- `ensure_padded`'s cached
    re-encode. Same precondition as `ensure_padded` (chunk `ready`)."""
    silence = await opus_silence()
    if silence is not None:
        padded = await asyncio.to_thread(
            padded_opus_bytes_sync, doc_id, engine_id, voice_id, speed, chunk_id, pad_ms, silence
        )
        if padded is not None:
            return padded
    return await padded_bytes(doc_id, engine_id, voice_id, speed, chunk_id, "opus", pad_ms)


# Marker (in the docs dir) that `remove_saved_padded_opus_sync` has run.
_PADDED_OPUS_CLEARED_MARKER = ".padded-opus-cleared"


def remove_saved_padded_opus_sync() -> tuple[int, int] | None:
    """One-off: deletes the `.pad<ms>.opus` copies earlier versions saved
    for every part played or sent to the phone (a full second copy each;
    `padded_opus_bytes` makes them in memory now). Returns
    `(files, bytes)` removed, or None if it already ran (marker file) or
    was interrupted by shutdown (it runs again next start). Blocking: call
    off the event loop. Anything still needing one re-creates it."""
    docs = get_docs_dir()
    marker = docs / _PADDED_OPUS_CLEARED_MARKER
    if marker.exists() or not docs.is_dir():
        return None
    n = size = 0
    for doc in os.scandir(docs):
        if shutdown.is_shutting_down():
            return None
        audio = Path(doc.path) / "audio"
        if not doc.is_dir() or not audio.is_dir():
            continue
        for f in audio.glob("*/*/*/*.pad*.opus"):
            stem = f.name[: -len(".opus")]
            if not stem[stem.rfind(".pad") + 4 :].isdigit():
                continue
            try:
                size += f.stat().st_size
                f.unlink()
                n += 1
            except FileNotFoundError:
                pass
    marker.touch()
    return n, size


async def opus_silence() -> list[bytes] | None:
    """The silence packets `padded_opus_bytes_sync` needs, or None when they
    can't be made (no ffmpeg): callers then use `ensure_padded`."""
    try:
        return await _silence_for(current_opus_bitrate())
    except (RuntimeError, OSError):
        _log.warning("no Opus silence packets; padding falls back to ffmpeg", exc_info=True)
        return None


def padded_opus_bytes_sync(
    doc_id: str, engine_id: str, voice_id: str, speed: float, chunk_id: str,
    pad_ms: int, silence: list[bytes], part: Part | None = None,
) -> bytes | None:
    """The chunk's `.opus` with pre-encoded [silence] appended, made in
    memory and synchronously (call off the event loop); nothing is saved.
    None when the stream can't be padded that way (the caller falls back to
    `ensure_padded`, which re-encodes and caches that). A re-encoded
    `.pad<ms>.opus` already cached for this chunk is served as is. `part`:
    the audio to pad, when the caller has read it."""
    opath = opus_path(doc_id, engine_id, voice_id, speed, chunk_id)
    part = part or read_part(opath)
    ppath, gain = _levelled_path(opath, pad_ms, "opus", part)
    try:
        return ppath.read_bytes()
    except FileNotFoundError:
        pass
    try:
        return ogg_opus.with_gain(ogg_opus.pad(part.opus, pad_ms, silence), gain)
    except ValueError:
        return None


# -- chunk_audio table -------------------------------------------------


async def get_chunk_audio(
    db: Reads, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
) -> aiosqlite.Row | None:
    cur = await db.execute(
        "SELECT * FROM chunk_audio WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? AND speed=?",
        (doc_id, chunk_id, engine_id, voice_id, speed),
    )
    return await cur.fetchone()


async def set_status(
    db: Database,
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
    async with db.transaction() as tx:
        await set_status_tx(
            tx, doc_id, chunk_id, engine_id, voice_id, speed, new_status,
            duration_s=duration_s, timing_source=timing_source, error=error, path=path, attempts=attempts,
        )


async def set_status_tx(
    tx: Transaction,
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
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    # One upsert, not "read, then INSERT or UPDATE": two tasks reaching the
    # same chunk at once (an m4b and an mp3 export of one book, an export
    # and background preparation) both saw no row across the awaits and
    # the second INSERT failed its whole job with a UNIQUE error. On
    # conflict only the fields this call names change, as before.
    updates = ["status = excluded.status", "error = excluded.error", "updated_at = excluded.updated_at"]
    if duration_s is not None:
        updates.append("duration_s = excluded.duration_s")
    if timing_source is not None:
        updates.append("timing_source = excluded.timing_source")
    if path is not None:
        updates.append("path = excluded.path")
    if attempts is not None:
        updates.append("attempts = excluded.attempts")
    await tx.execute(
        "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, "
        "duration_s, timing_source, attempts, error, path, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(doc_id, chunk_id, engine_id, voice_id, speed) DO UPDATE SET " + ", ".join(updates),
        (
            doc_id, chunk_id, engine_id, voice_id, speed, new_status,
            duration_s, timing_source, attempts or 0, error, path, now,
        ),
    )


async def increment_attempts(
    db: Database, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
) -> int:
    async with db.transaction() as tx:
        row = await get_chunk_audio(tx, doc_id, chunk_id, engine_id, voice_id, speed)
        attempts = (row["attempts"] if row else 0) + 1
        await set_status_tx(
            tx, doc_id, chunk_id, engine_id, voice_id, speed,
            row["status"] if row else "pending", attempts=attempts,
        )
    return attempts


async def readiness_map(
    db: Database,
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

    rows = await db.execute_fetchall(
        "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
        (doc_id, engine_id, voice_id, speed),
    )
    db_status = {r["chunk_id"]: r["status"] for r in rows}
    is_away = audio_locations.away(doc_id)

    def _compute() -> dict[str, ChunkAudioStatus]:
        file_status = _bulk_file_status(chunks, doc_id, engine_id, voice_id, speed)
        out: dict[str, ChunkAudioStatus] = {}
        for c in chunks:
            if file_status[c["id"]] == "ready":
                out[c["id"]] = "degraded" if db_status.get(c["id"]) == "degraded" else "ready"
            else:
                resolved = db_status.get(c["id"], "pending")
                # Its audio is gone (pruned, deleted) or stale: still to be
                # made, as `synthesis_summary` says.
                if resolved in ("ready", "degraded") and not is_away:
                    resolved = "pending"
                out[c["id"]] = resolved
        return out

    return await asyncio.to_thread(_compute)


async def synthesis_summary(
    db: Database,
    doc_id: str,
    engine_id: str | None,
    voice_id: str | None,
    *,
    from_sentence_id: str | None = None,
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
    read now happens in here instead.

    `from_sentence_id` counts only the chunks from that sentence's on
    (`chunk_store.chunks_from`)."""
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
    cache_key = cache_state = None
    is_away = audio_locations.away(doc_id)
    if engine_id and voice_id:
        # Reused while nothing it is built from changed (see
        # `_SUMMARY_CACHE`): the book's chunk list, its audio folder, and
        # how many of its rows are in each state (one grouped query on the
        # covering index).
        rows = await db.execute_fetchall(
            "SELECT status, COUNT(*) AS n FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
            "GROUP BY status",
            (doc_id, engine_id, voice_id, BASE_SPEED),
        )
        db_counts = tuple(sorted((r["status"], r["n"]) for r in rows))
        files = await asyncio.to_thread(_summary_files_state, doc_id, engine_id, voice_id)
        if files is not None:
            cache_key, cache_state = (doc_id, engine_id, voice_id), (files, db_counts, from_sentence_id, is_away)
            with _SUMMARY_LOCK:
                hit = _SUMMARY_CACHE.get(cache_key)
                if hit is not None and hit[0] == cache_state:
                    _SUMMARY_CACHE.move_to_end(cache_key)
                    return copy.deepcopy(hit[1])
        rows = await db.execute_fetchall(
            "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
            (doc_id, engine_id, voice_id, BASE_SPEED),
        )
        db_status = {r["chunk_id"]: r["status"] for r in rows}

    def _compute() -> dict[str, Any]:
        chunks: list[dict[str, Any]] = []
        try:
            # Copy: the store's list is shared and must not be re-sorted.
            chunks = sorted(chunk_store.load_chunks_sync(doc_id), key=lambda c: c.get("index", 0))
        except FileNotFoundError:
            pass
        chunks = chunk_store.chunks_from(chunks, from_sentence_id)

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
                # Unless it is on a drive that isn't connected.
                if resolved not in counts or (resolved in ("ready", "degraded") and not is_away):
                    resolved = "pending"
            _record(c, resolved)

        return {"counts": counts, "per_chapter": per_chapter, "total": len(chunks)}

    out = await asyncio.to_thread(_compute)
    if cache_key is not None and cache_state is not None:
        with _SUMMARY_LOCK:
            _SUMMARY_CACHE[cache_key] = (cache_state, copy.deepcopy(out))
            _SUMMARY_CACHE.move_to_end(cache_key)
            while len(_SUMMARY_CACHE) > _SUMMARY_CACHE_MAX:
                _SUMMARY_CACHE.popitem(last=False)
    return out


def _summary_files_state(doc_id: str, engine_id: str, voice_id: str) -> tuple | None:
    """What of a book's files a `synthesis_summary` depends on: its
    `chunks.json` (mtime, size, inode: a re-extraction rewrites it) and its
    base-speed audio folder's mtime (see `_BULK_STATUS_CACHE` for why that
    covers every ready/not-ready change). None while the folder changed in
    the last moments (coarse file times) or there is no chunk list: then
    the summary is computed afresh and not remembered."""
    try:
        st = chunk_store.chunks_path(doc_id).stat()
    except OSError:
        return None
    try:
        dir_mtime: int | None = os.stat(chunk_audio_dir(doc_id, engine_id, voice_id, BASE_SPEED)).st_mtime_ns
    except OSError:
        dir_mtime = None  # no audio yet; making the folder changes this
    if dir_mtime is not None and time.time_ns() - dir_mtime <= _BULK_STATUS_SETTLED_NS:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino, dir_mtime)


# `synthesis_summary` results per (doc, engine, voice), with the state they
# were built from (`_summary_files_state` + per-status row counts). The
# generation queue (`GET /api/generation`, polled every few seconds by the
# desktop Queue page and the phone's Downloads) summarizes every queued
# book; with a phone downloading a whole library that was 27 books, more
# than `chunk_store` keeps parsed (16), so each read re-parsed every book's
# multi-MB chunks.json: ~3 s per read. A book nobody is synthesizing now
# costs two stats and one small query.
_SUMMARY_CACHE: OrderedDict[tuple[str, str, str], tuple[tuple, dict[str, Any]]] = OrderedDict()
_SUMMARY_CACHE_MAX = 256
_SUMMARY_LOCK = threading.Lock()
