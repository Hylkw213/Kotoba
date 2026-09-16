"""Cached-audio storage: paths, WAV -> Opus, atempo speed variants, and the
`chunk_audio` SQLite bookkeeping that backs the synthesis scheduler and the
`/audio` router.

Layout (per the plan's Storage section)::

    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.opus
    data/docs/<doc_id>/audio/<engine_id>/<voice_id>/<speed>/<chunk_id>.json

`speed` is the string produced by `speed_key()` (e.g. ``"1.0"``, ``"1.5"``).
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
    if not opath.exists() or not jpath.exists():
        return "pending"
    try:
        sidecar = json.loads(jpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        _remove_pair(opath, jpath)
        return "pending"
    if sidecar.get("text_hash") != chunk.get("text_hash"):
        _remove_pair(opath, jpath)
        return "pending"
    if speed_key(speed) != speed_key(BASE_SPEED) and sidecar.get("derived_from") != speed_key(BASE_SPEED):
        _remove_pair(opath, jpath)
        return "pending"
    return "ready"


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
    synthesizing/failed/degraded when the file isn't ready yet)."""
    if not engine_id or not voice_id or speed is None:
        return {c["id"]: "pending" for c in chunks}

    cur = await db.execute(
        "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
        (doc_id, engine_id, voice_id, speed),
    )
    db_status = {r["chunk_id"]: r["status"] for r in await cur.fetchall()}

    out: dict[str, ChunkAudioStatus] = {}
    for c in chunks:
        if status(c, doc_id, engine_id, voice_id, speed) == "ready":
            out[c["id"]] = "degraded" if db_status.get(c["id"]) == "degraded" else "ready"
        else:
            out[c["id"]] = db_status.get(c["id"], "pending")  # type: ignore[assignment]
    return out


async def synthesis_summary(
    db: aiosqlite.Connection,
    doc_id: str,
    chunks: list[dict[str, Any]],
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
    a degraded chunk has real audio, just from a fallback path."""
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

    if not engine_id or not voice_id:
        for c in chunks:
            _record(c, "pending")
        return {"counts": counts, "per_chapter": per_chapter}

    cur = await db.execute(
        "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
        (doc_id, engine_id, voice_id, BASE_SPEED),
    )
    db_status = {r["chunk_id"]: r["status"] for r in await cur.fetchall()}

    for c in chunks:
        if status(c, doc_id, engine_id, voice_id, BASE_SPEED) == "ready":
            resolved = "degraded" if db_status.get(c["id"]) == "degraded" else "ready"
        else:
            resolved = db_status.get(c["id"], "pending")
            if resolved not in counts:
                resolved = "pending"
        _record(c, resolved)

    return {"counts": counts, "per_chapter": per_chapter}
