"""M4B/MP3 audiobook export (see the plan's "Research conclusions -> Audio ->
Export" and "Milestones -> M4").

Design note — how missing chunk audio gets synthesized:

The M3 `Scheduler` derives its queue from each *document's* single active
`(engine_id, voice_id, speed)` (the `documents` row) — `_docs_for_engine`
only ever looks at that one column triple, and `_next_job` has no notion of
"give me these specific chunks at this specific (engine, voice, speed)
regardless of the document's current settings". An export's requested
format settings default to the document's active settings but can be
overridden per the API contract (`POST .../exports` accepts
`engine_id`/`voice_id`/`speed`), so an export can legitimately need audio
at a triple the scheduler isn't (and, without mutating the live document
row out from under a reader who might be mid-playback with different
settings, can't safely be made to be) currently serving.

So export.py drives synthesis **directly through `EngineManager`**
(`acquire` + `synthesize`) rather than going through
`Scheduler.priority()`/the derived queue, reusing the actual reusable
pieces — `timings.compute_words` (word-timing mapping), `audio_store.write`
/ `audio_store.status` / `audio_store.derive_speed_variant` (cache I/O,
speed-variant derivation) and the same hallucination-guard bounds the
scheduler uses (`app.services.scheduler.GUARD_*`) — instead of duplicating
them. What's genuinely export-specific and NOT reused is the scheduler's
queue/priority/retry-with-backoff machinery, which an export doesn't need:
its chunk list is already fully known up front, and a single failed
`/synthesize` call should fail the whole export job rather than being
silently retried into the derived queue forever.

One side effect worth calling out: if an export's settings happen to match
the document's live active settings, the scheduler may *also* be
synthesizing the same chunks concurrently for playback. Both paths write
through `audio_store.write`'s atomic tmp-file-then-rename, so this can at
worst duplicate a little GPU work, never corrupt the cache.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

import aiosqlite

from app.config import get_docs_dir
from app.services import audio_store, timings
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import GUARD_MAX_S_PER_CHAR, GUARD_MIN_S_PER_CHAR

logger = logging.getLogger(__name__)

# How much of the job's 0-100 progress bar synthesis vs. encoding occupies.
# Synthesis is the slow, GPU-bound part; assembly/encoding is comparatively
# quick ffmpeg work, so it gets a small fixed slice at the end.
_SYNTH_PROGRESS_MAX = 85.0
_ENCODE_PROGRESS = 90.0

# Sanity-check tolerance between our own cumulative-duration bookkeeping and
# what `ffprobe` reports for the finished file (container/codec framing,
# AAC encoder priming samples, etc. can shift this by tens of ms) — logged,
# not fatal, per the plan ("DO verify the total against ffprobe at the
# end").
_DURATION_SANITY_TOLERANCE_S = 1.5


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _is_degraded(text: str, duration_s: float) -> bool:
    n = max(len(text), 1)
    return duration_s > n * GUARD_MAX_S_PER_CHAR or duration_s < n * GUARD_MIN_S_PER_CHAR


async def _update_job(db: aiosqlite.Connection, job_id: str, **fields: Any) -> None:
    if not fields:
        return
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    await db.execute(f"UPDATE jobs SET {set_clause} WHERE id = ?", (*fields.values(), job_id))
    await db.commit()


async def _publish_progress(bus: EventBus, doc_id: str, job_id: str, progress: float, message: str) -> None:
    await bus.publish(
        f"doc:{doc_id}", "export.progress", {"job_id": job_id, "progress": progress, "message": message}
    )


# -- public entry point -----------------------------------------------------


async def create_export(
    *,
    db: aiosqlite.Connection,
    bus: EventBus,
    engines: EngineManager,
    background_tasks: set,
    doc_id: str,
    fmt: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    include_skippable: bool,
) -> str:
    """Inserts the `jobs` row and schedules the export as a background
    `asyncio.Task` (tracked on `background_tasks`, mirroring
    `services.background.track_background`, so the app lifespan can cancel
    it on shutdown). Returns the new job's id immediately — callers poll
    `GET /api/jobs/{id}` or listen for `export.*` on the doc's SSE topic."""
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    params_json = json.dumps(
        {
            "format": fmt,
            "engine_id": engine_id,
            "voice_id": voice_id,
            "speed": speed,
            "include_skippable": include_skippable,
        }
    )
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, progress, message, params_json, created_at) "
        "VALUES (?, ?, 'export', 'running', 0, 'queued', ?, ?)",
        (job_id, doc_id, params_json, _now_iso()),
    )
    await db.commit()

    task = asyncio.create_task(
        _run_export(
            db=db,
            bus=bus,
            engines=engines,
            doc_id=doc_id,
            job_id=job_id,
            fmt=fmt,
            engine_id=engine_id,
            voice_id=voice_id,
            speed=speed,
            include_skippable=include_skippable,
        )
    )
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return job_id


# -- the export job itself ---------------------------------------------------


async def _run_export(
    *,
    db: aiosqlite.Connection,
    bus: EventBus,
    engines: EngineManager,
    doc_id: str,
    job_id: str,
    fmt: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    include_skippable: bool,
) -> None:
    try:
        doc_cur = await db.execute("SELECT title FROM documents WHERE id = ?", (doc_id,))
        doc_row = await doc_cur.fetchone()
        if doc_row is None:
            raise ValueError(f"document {doc_id!r} not found")
        title = doc_row["title"]

        chunks_path = get_docs_dir() / doc_id / "chunks.json"
        text_path = get_docs_dir() / doc_id / "text.json"
        if not chunks_path.exists() or not text_path.exists():
            raise ValueError(f"document {doc_id!r} has no chunks/text yet")

        chunks = sorted(json.loads(chunks_path.read_text(encoding="utf-8")), key=lambda c: c["index"])
        text_doc = json.loads(text_path.read_text(encoding="utf-8"))
        blocks_by_id = {b["id"]: b for b in text_doc.get("blocks", [])}
        chapter_titles = {c["id"]: c["title"] for c in text_doc.get("chapters", [])}

        included = [
            c
            for c in chunks
            if include_skippable or not blocks_by_id.get(c["block_id"], {}).get("skippable", False)
        ]
        if not included:
            raise ValueError("no chunks to export (document is empty, or all content is skippable)")

        pending = [
            c for c in included if audio_store.status(c, doc_id, engine_id, voice_id, speed) != "ready"
        ]
        total = len(pending)
        start_message = f"synthesizing 0/{total}" if total else "encoding"
        await _update_job(db, job_id, message=start_message)
        await _publish_progress(bus, doc_id, job_id, 0, start_message)

        if total:
            await engines.acquire(engine_id)
            engine_info = engines.get_cached(engine_id) or {}
            supports_speed = bool(engine_info.get("supports_speed", True))

            for i, chunk in enumerate(pending, start=1):
                await _synthesize_chunk(
                    db=db,
                    engines=engines,
                    doc_id=doc_id,
                    chunk=chunk,
                    engine_id=engine_id,
                    voice_id=voice_id,
                    speed=speed,
                    supports_speed=supports_speed,
                )
                await bus.publish(
                    f"doc:{doc_id}",
                    "chunk.ready",
                    {"chunk_id": chunk["id"], "engine_id": engine_id, "voice_id": voice_id, "speed": speed},
                )
                progress = round(i / total * _SYNTH_PROGRESS_MAX, 1)
                message = f"synthesizing {i}/{total}"
                await _update_job(db, job_id, progress=progress, message=message)
                await _publish_progress(bus, doc_id, job_id, progress, message)

        await _update_job(db, job_id, progress=_ENCODE_PROGRESS, message="encoding")
        await _publish_progress(bus, doc_id, job_id, _ENCODE_PROGRESS, "encoding")

        out_path, total_ms = await _assemble(
            doc_id=doc_id,
            title=title,
            chunks=included,
            chapter_titles=chapter_titles,
            engine_id=engine_id,
            voice_id=voice_id,
            speed=speed,
            fmt=fmt,
            job_id=job_id,
        )

        await _update_job(
            db,
            job_id,
            status="done",
            progress=100,
            message="done",
            result_path=str(out_path),
            finished_at=_now_iso(),
        )
        await bus.publish(
            f"doc:{doc_id}",
            "export.done",
            {"job_id": job_id, "result_path": str(out_path), "duration_s": round(total_ms / 1000, 2)},
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - surface any failure on the job/SSE
        logger.exception("export failed for doc %s", doc_id)
        await _update_job(db, job_id, status="failed", message=str(exc), finished_at=_now_iso())
        await bus.publish(f"doc:{doc_id}", "export.failed", {"job_id": job_id, "error": str(exc)})


# -- synthesis (direct EngineManager path — see module docstring) -----------


async def _synthesize_chunk(
    *,
    db: aiosqlite.Connection,
    engines: EngineManager,
    doc_id: str,
    chunk: dict[str, Any],
    engine_id: str,
    voice_id: str,
    speed: float,
    supports_speed: bool,
) -> None:
    chunk_id = chunk["id"]
    if not supports_speed and speed != 1.0:
        # Mirrors `Scheduler._ensure_base_speed` + `audio_store.derive_speed_variant`:
        # non-native-speed engines always synthesize at 1.0 and derive other
        # speeds via `ffmpeg -af atempo`.
        if audio_store.status(chunk, doc_id, engine_id, voice_id, 1.0) != "ready":
            await _synthesize_at_native_speed(
                db=db, engines=engines, doc_id=doc_id, chunk=chunk, engine_id=engine_id, voice_id=voice_id
            )
        await audio_store.derive_speed_variant(
            doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id,
            from_speed=1.0, to_speed=speed,
        )
        sidecar = audio_store.read_sidecar(doc_id, engine_id, voice_id, speed, chunk_id) or {}
        await audio_store.set_status(
            db, doc_id, chunk_id, engine_id, voice_id, speed,
            "degraded" if sidecar.get("degraded") else "ready",
            duration_s=sidecar.get("duration_s"), timing_source=sidecar.get("timing_source"),
        )
    else:
        await _synthesize_at_native_speed(
            db=db, engines=engines, doc_id=doc_id, chunk=chunk, engine_id=engine_id, voice_id=voice_id,
            speed=speed,
        )


async def _synthesize_at_native_speed(
    *,
    db: aiosqlite.Connection,
    engines: EngineManager,
    doc_id: str,
    chunk: dict[str, Any],
    engine_id: str,
    voice_id: str,
    speed: float = 1.0,
) -> None:
    chunk_id = chunk["id"]
    await audio_store.set_status(db, doc_id, chunk_id, engine_id, voice_id, speed, "synthesizing")
    synth = await engines.synthesize(engine_id, chunk["normalized_text"], voice_id, speed)
    words, timing_source_out = timings.compute_words(
        chunk_text=chunk["text"],
        chunk_normalized_text=chunk["normalized_text"],
        engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
        engine_timing_source=synth.timing_source,
        duration_s=synth.duration_s,
    )
    degraded = _is_degraded(chunk["text"], synth.duration_s)
    opath = await audio_store.write(
        doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=speed,
        synth=synth, words=words, timing_source=timing_source_out, text_hash=chunk["text_hash"],
        degraded=degraded,
    )
    await audio_store.set_status(
        db, doc_id, chunk_id, engine_id, voice_id, speed, "degraded" if degraded else "ready",
        duration_s=synth.duration_s, timing_source=timing_source_out, path=str(opath),
    )


# -- assembly: decode -> silence gaps -> concat demuxer -> encode -----------


async def _run_ffmpeg(args: list[str]) -> None:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {stderr.decode(errors='replace')}")


async def _ffprobe_duration(path: Path) -> float | None:
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        return None
    try:
        return float(out.decode().strip())
    except ValueError:
        return None


async def _decode_opus_to_wav(src: Path, dst: Path) -> None:
    await _run_ffmpeg(["-i", str(src), "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)])


async def _make_silence(dst: Path, duration_s: float) -> None:
    duration_s = max(duration_s, 0.001)
    await _run_ffmpeg(
        [
            "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
            "-t", f"{duration_s:.3f}", "-c:a", "pcm_s16le", str(dst),
        ]
    )


def _concat_line(path: Path) -> str:
    # Concat-demuxer list entries are single-quoted; escape any literal `'`
    # in the path (tmp dirs are uuid-named so this is defensive, not load
    # bearing).
    escaped = str(path).replace("'", "'\\''")
    return f"file '{escaped}'"


_METADATA_ESCAPE_RE = re.compile(r"([=;#\\\n])")


def _esc_meta(value: str) -> str:
    return _METADATA_ESCAPE_RE.sub(r"\\\1", value)


def _build_ffmetadata(title: str, chapter_bounds: dict[str, dict[str, Any]]) -> str:
    lines = [
        ";FFMETADATA1",
        f"title={_esc_meta(title)}",
        "artist=Local Speechify",
        f"album={_esc_meta(title)}",
        "genre=Audiobook",
        "",
    ]
    for chap in chapter_bounds.values():
        lines.append("[CHAPTER]")
        lines.append("TIMEBASE=1/1000")
        lines.append(f"START={int(round(chap['start']))}")
        lines.append(f"END={int(round(chap['end']))}")
        lines.append(f"title={_esc_meta(chap['title'])}")
        lines.append("")
    return "\n".join(lines) + "\n"


async def _assemble(
    *,
    doc_id: str,
    title: str,
    chunks: list[dict[str, Any]],
    chapter_titles: dict[str, str],
    engine_id: str,
    voice_id: str,
    speed: float,
    fmt: str,
    job_id: str,
) -> tuple[Path, float]:
    """Decodes each included chunk's cached `.opus` to WAV, generates
    silence WAVs for `gap_before_ms`, and encodes the concat-demuxer
    sequence to the final m4b/mp3. Returns `(output_path, total_duration_ms)`.

    Chapter boundaries: `chapter_bounds[chapter_id]["start"]` is the
    cumulative timeline position (including that chapter's own leading gap,
    e.g. the "1s before headings" pause) at the moment its first included
    chunk begins; `"end"` is the position right after its last included
    chunk's audio finishes (NOT including the next chapter's leading gap,
    which belongs to that next chapter). This makes chapters contiguous
    (`end[i] == start[i+1]`) and the first chapter start exactly 0.
    """
    out_dir = get_docs_dir() / doc_id / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    export_id = f"exp-{uuid.uuid4().hex[:12]}"
    ext = "m4b" if fmt == "m4b" else "mp3"
    out_path = out_dir / f"{export_id}.{ext}"

    with tempfile.TemporaryDirectory(prefix=f"audiobook-export-{job_id}-") as tmp:
        tmp_path = Path(tmp)
        list_lines: list[str] = []
        cumulative_ms = 0.0
        chapter_bounds: dict[str, dict[str, Any]] = {}
        current_chapter_id: str | None = None
        seq = 0

        for chunk in chunks:
            chap_id = chunk["chapter_id"]
            if chap_id != current_chapter_id:
                if current_chapter_id is not None:
                    chapter_bounds[current_chapter_id]["end"] = cumulative_ms
                current_chapter_id = chap_id
                chapter_bounds[chap_id] = {
                    "start": cumulative_ms,
                    "end": cumulative_ms,
                    "title": chapter_titles.get(chap_id, chap_id),
                }

            gap_ms = chunk.get("gap_before_ms") or 0
            if gap_ms > 0:
                silence_path = tmp_path / f"seg-{seq:05d}-gap.wav"
                await _make_silence(silence_path, gap_ms / 1000.0)
                list_lines.append(_concat_line(silence_path))
                seq += 1

            opus_path = audio_store.opus_path(doc_id, engine_id, voice_id, speed, chunk["id"])
            wav_path = tmp_path / f"seg-{seq:05d}.wav"
            await _decode_opus_to_wav(opus_path, wav_path)
            list_lines.append(_concat_line(wav_path))
            seq += 1

            sidecar = audio_store.read_sidecar(doc_id, engine_id, voice_id, speed, chunk["id"]) or {}
            duration_s = float(sidecar.get("duration_s") or 0.0)
            cumulative_ms += gap_ms + duration_s * 1000.0

        if current_chapter_id is not None:
            chapter_bounds[current_chapter_id]["end"] = cumulative_ms

        list_txt = tmp_path / "list.txt"
        list_txt.write_text("\n".join(list_lines) + "\n", encoding="utf-8")

        if fmt == "m4b":
            chapters_txt = tmp_path / "chapters.txt"
            chapters_txt.write_text(_build_ffmetadata(title, chapter_bounds), encoding="utf-8")
            await _run_ffmpeg(
                [
                    "-f", "concat", "-safe", "0", "-i", str(list_txt),
                    "-i", str(chapters_txt), "-map_metadata", "1",
                    "-vn", "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-ar", "24000",
                    "-movflags", "+faststart", "-f", "mp4", str(out_path),
                ]
            )
        else:
            await _run_ffmpeg(
                [
                    "-f", "concat", "-safe", "0", "-i", str(list_txt),
                    "-vn", "-c:a", "libmp3lame", "-b:a", "64k", "-ac", "1", "-ar", "24000",
                    "-metadata", f"title={title}",
                    "-metadata", "artist=Local Speechify",
                    "-metadata", f"album={title}",
                    "-metadata", "genre=Audiobook",
                    "-id3v2_version", "3",
                    str(out_path),
                ]
            )

    probed = await _ffprobe_duration(out_path)
    expected_s = cumulative_ms / 1000.0
    if probed is not None and abs(probed - expected_s) > _DURATION_SANITY_TOLERANCE_S:
        logger.warning(
            "export %s: assembled duration %.2fs vs ffprobe-reported %.2fs (diff %.2fs) for %s",
            job_id, expected_s, probed, abs(probed - expected_s), out_path,
        )

    return out_path, cumulative_ms
