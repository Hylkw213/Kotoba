"""M4B/MP3 audiobook export (see the plan's "Research conclusions -> Audio ->
Export" and "Milestones -> M4").

Design note — export always runs at 1.0x:

Exports are always synthesized and assembled at the engine's native 1.0x
speed, regardless of the document's live playback `speed` setting — 1.0x
is cheaper (no `ffmpeg -af atempo` derivation pass) and lossless (no
re-encode artifact), and every audiobook player already has its own speed
control. `POST .../exports` accepts a `speed` field only for backward
compatibility with old web clients; the router ignores its value and this
module is always invoked with `speed=1.0` (see `part_synthesis.make_part`,
the only synthesis path exports use — there is no atempo-derivation branch
here). The `speed` parameter still threads through this module's functions
(rather than being dropped) since it's still meaningful for cache keying
(`audio_store` layout, `chunks.json` re-use across a document's history)
and keeps this module's functions honest about which `(engine, voice,
speed)` triple they're reading/writing — it's just always 1.0 in practice.

Design note — how missing chunk audio gets synthesized:

The M3 `Scheduler` derives its queue from each *document's* single active
`(engine_id, voice_id, speed)` (the `documents` row) — `_docs_for_engine`
only ever looks at that one column triple, and `_next_job` has no notion of
"give me these specific chunks at this specific (engine, voice, speed)
regardless of the document's current settings". An export's requested
format settings default to the document's active settings but can be
overridden per the API contract (`POST .../exports` accepts
`engine_id`/`voice_id`), so an export can legitimately need audio at a
triple the scheduler isn't (and, without mutating the live document row out
from under a reader who might be mid-playback with different settings,
can't safely be made to be) currently serving.

So export.py drives synthesis **directly through `EngineManager`**
(`acquire` + `synthesize`) rather than going through
`Scheduler.priority()`/the derived queue, reusing the actual reusable
pieces — `timings.compute_words` (word-timing mapping), `audio_store.write`
/ `audio_store.status` (cache I/O) and the same hallucination-guard bounds
the scheduler uses (`app.services.scheduler.GUARD_*`) — instead of
duplicating them. What's genuinely export-specific and NOT reused
is the scheduler's queue/priority/retry-with-backoff machinery, which an
export doesn't need: its chunk list is already fully known up front, and a
single failed `/synthesize` call should fail the whole export job rather
than being silently retried into the derived queue forever.

One side effect worth calling out: if an export's settings happen to match
the document's live active settings, the scheduler may *also* be
synthesizing the same chunks concurrently for playback. Both paths write
through `audio_store.write`'s atomic tmp-file-then-rename, so this can at
worst duplicate a little GPU work, never corrupt the cache.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import uuid
from pathlib import Path
from time import monotonic
from typing import Any, Awaitable, Callable

import httpx

from textpipe.language import spoken_length

from app.config import card_later_engines, get_docs_dir
from app.models import ExportTimeline, TimelineChapter, TimelineSegment
from app.db import Database
from app.services import (
    audio_locations, audio_store, chunk_pause, chunk_store, disk_space, mixed_voices, part_synthesis, shutdown, text_checks, voice_levels,
)
from app.services.engines import EngineManager, EngineTooBigError, EngineVramWaitError, lost_engine
from app.services.events import GLOBAL_TOPIC, EventBus
from app.services.progress import ProgressTracker
from app.services.recording_parts import ENGINE_ID as RECORDING, unread_parts
from app.services.scheduler import GUARD_MAX_S_PER_CHAR, GUARD_MIN_S_PER_CHAR
from app.services.scheduler.job_runner import describe_exc

logger = logging.getLogger(__name__)

# How much of the job's legacy 0-100 progress number each stage occupies --
# kept only for old readers of `jobs.progress`/`message`; the
# `ProgressTracker` snapshot (`jobs.progress_json`, `export.progress`'s
# richer payload) is the source of truth now. Synthesis is the slow,
# GPU-bound part and gets most of the range; `_assemble`'s decoding
# (opus->wav per chunk) and final encoding (concat demuxer -> aac/mp3)
# stages each measurably take from seconds to low minutes on a long book
# (see `_assemble`'s docstring / this module's progress-instrumentation
# design note) and get real, tracker-fraction-driven slices of the
# remaining range rather than one frozen number.
_SYNTH_PROGRESS_MAX = 85.0
_DECODE_PROGRESS_MAX = 92.0
_ENCODE_PROGRESS_MAX = 99.0

# Sanity-check tolerance between our own cumulative-duration bookkeeping and
# what `ffprobe` reports for the finished file (container/codec framing,
# AAC encoder priming samples, etc. can shift this by tens of ms) — logged,
# not fatal, per the plan ("DO verify the total against ffprobe at the
# end").
_DURATION_SANITY_TOLERANCE_S = 1.5

# A rough per-character audio-duration estimate for chunks that haven't
# been synthesized yet, used ONLY to size a `ProgressTracker`'s total
# "weight" (estimated total audio-seconds) so the fraction/ETA reflect
# remaining AUDIO rather than remaining CHUNK COUNT -- once a chunk is
# actually synthesized its real duration replaces the estimate. Reuses the
# scheduler's own duration-guard bounds (the codebase's one existing dial
# for "how many seconds of audio a character of normalized text should
# produce") rather than inventing a second one.
_EXPECTED_S_PER_CHAR = (GUARD_MIN_S_PER_CHAR + GUARD_MAX_S_PER_CHAR) / 2

# Running exports' asyncio Tasks, keyed by job id, so `cancel_export()` can
# find and cancel one. Populated in `create_export()`, cleaned up via each
# task's `add_done_callback` regardless of how it ends (done/failed/
# cancelled) -- module-level rather than on some request-scoped object
# since a cancel request arrives on its own, unrelated request.
_RUNNING_EXPORTS: dict[str, asyncio.Task] = {}

# Job ids whose cancellation was explicitly requested by the user (via
# `cancel_export`). `_run_export`'s CancelledError handler uses this to tell
# a user cancel (terminal `cancelled`) from a shutdown cancel (lifespan
# cancelling background tasks), which leaves the job `pending` so
# `resume_interrupted_exports` restarts it on the next startup.
_USER_CANCELLED: set[str] = set()

# Called with the doc id after every part an export made itself: it can be
# the last one a queued book was waiting for, and no scheduler job lands then
# to notice (`Scheduler.complete_if_finished`).
PartMade = Callable[[str], Awaitable[object]]

# While another app fills the graphics card (`EngineManager.vram_pressure`) a
# whole book waits, also with a voice that could be on the CPU (ADR 56).
WAITING_MESSAGE = "Waiting for another app to free up the graphics card"
# No other app fills it, but there is too little left for this voice.
NO_ROOM_MESSAGE = "Waiting for enough free memory on the graphics card"
PRESSURE_POLL_S = 5.0
# Its process stopped, and the desktop app starts it again (ADR 56).
ENGINE_STOPPED_MESSAGE = "Waiting for the voice to start again"
ENGINE_STARTS_MESSAGE = "Waiting for the voice to start"
# It gives up when that happens this often without a part made in between (the
# part may be what stops it), or this often in all in `STOPS_WITHIN_S`.
MAX_STOPS_PER_PART = 3
MAX_STOPS = 5
STOPS_WITHIN_S = 600.0

INTERRUPTED_MESSAGE = "interrupted when Kotoba closed; resumes on next start"


def timeline_path_for(export_path: Path) -> Path:
    """Sidecar `<export file>.timeline.json` (e.g. `exp-x.m4b.timeline.json`)."""
    return export_path.with_name(export_path.name + ".timeline.json")


# An export file nothing references is only removed once it's this old, so
# one still being encoded (written to continuously) is never touched.
#: Longest `chapters_label` that still spells the chapters out.
MAX_CHAPTERS_LABEL = 60
ORPHAN_MIN_AGE_S = 3600


async def sweep_orphan_exports(db: Database, *, min_age_s: float = ORPHAN_MIN_AGE_S) -> int:
    """Deletes `docs/*/exports/exp-*` files (and their timeline sidecars)
    that no export job references and that haven't been written to for
    `min_age_s`; returns how many. Two things leave such files behind,
    mostly on Windows: deleting an export while it is being downloaded
    (Windows can't delete an open file; the job row goes anyway), and an
    app stopped mid-encode (Windows stops the api with taskkill /F, so the
    cleanup in `_assemble` never runs, and the retry writes a new file).
    A file still open is skipped and tried again next time. The same for the
    working folder (`.parts-<job id>`) of an export that isn't running or
    waiting any more."""
    cur = await db.execute("SELECT result_path FROM jobs WHERE kind = 'export' AND result_path IS NOT NULL")
    keep = {_same_file_key(Path(r[0])) for r in await cur.fetchall()}
    cur = await db.execute("SELECT id FROM jobs WHERE kind = 'export' AND status IN ('pending', 'running')")
    working = {f".parts-{r[0]}" for r in await cur.fetchall()}
    now = datetime.datetime.now().timestamp()
    emptied: set[str] = set()

    def sweep() -> int:
        removed = 0
        for d in get_docs_dir().glob("*/exports/.parts-*"):
            try:
                if d.name in working or now - d.stat().st_mtime < min_age_s:
                    continue
            except OSError:
                continue
            audio_store.remove_tree(d, True)
            removed += not d.exists()
            emptied.add(d.parent.parent.name)
        for f in get_docs_dir().glob("*/exports/exp-*"):
            main = f.with_name(f.name.removesuffix(".timeline.json"))
            if _same_file_key(main) in keep:
                continue
            try:
                if now - f.stat().st_mtime < min_age_s:
                    continue
                f.unlink()
                removed += 1
                emptied.add(f.parent.parent.name)
            except OSError:
                continue  # open (Windows) or already gone: next time
        return removed

    removed = await asyncio.to_thread(sweep)
    for doc_id in emptied:
        await leave_place(db, doc_id)
    return removed


def _same_file_key(p: Path) -> str:
    # Windows paths compare case-insensitively.
    return os.path.normcase(os.path.abspath(p))


def _estimate_chunk_duration_s(chunk: dict[str, Any]) -> float:
    return max(0.05, spoken_length(chunk.get("normalized_text", "")) * _EXPECTED_S_PER_CHAR)


def cancel_export(job_id: str) -> bool:
    """Requests cooperative cancellation of a running export job: calls
    `Task.cancel()`, which raises `asyncio.CancelledError` at whatever
    `await` the task is currently suspended on -- including an in-flight
    `/synthesize` HTTP call, which is fine to abandon: the ENGINE keeps
    computing that one chunk on its own and we simply never use the
    (discarded) response. `_run_export`'s `except asyncio.CancelledError`
    handler does the actual bookkeeping (job status, cleanup, the
    `export.cancelled` event).

    Returns `False` if `job_id` isn't a currently-running export (already
    finished, or unknown) -- the caller (the `/cancel` router) turns that
    into a 404/409 as appropriate."""
    task = _RUNNING_EXPORTS.get(job_id)
    if task is None or task.done():
        return False
    if job_id in _USER_CANCELLED:
        return True  # cancelling: a second one would cut that short, and leave the job `running`
    _USER_CANCELLED.add(job_id)
    task.cancel()
    return True


async def cancel_document_exports(db: Database, doc_id: str) -> None:
    """A book moved to the Trash (#265): its unfinished exports are cancelled,
    as if Cancel had been pressed, so no engine keeps making a whole book's
    audio for it. A running one goes through `cancel_export`; one left
    `pending` by a shutdown (not running in this process) is marked
    cancelled here, so `resume_interrupted_exports` won't start it again.
    Finished exports stay: they may already be on the phone."""
    cur = await db.execute(
        "SELECT id FROM jobs WHERE kind = 'export' AND doc_id = ? AND status IN ('pending', 'running')", (doc_id,)
    )
    for row in await cur.fetchall():
        if not cancel_export(row["id"]):
            await _update_job(
                db, row["id"], status="cancelled", message="cancelled: the book was moved to the Trash",
                finished_at=_now_iso(),
            )


async def cancel_waiting(db: Database, bus: EventBus, doc_id: str, job_id: str) -> bool:
    """One that waits for the next start (`card_later_engines`) or for a drive,
    so that nothing runs."""
    if not card_later_engines() and job_id not in waiting_for_drive:
        return False
    waiting_for_drive.pop(job_id, None)
    message = "cancelled"
    await _update_job(db, job_id, status="cancelled", message=message, finished_at=_now_iso())
    await bus.publish(f"doc:{doc_id}", "export.cancelled", {"job_id": job_id, "message": message})
    return True


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


async def _update_job(db: Database, job_id: str, **fields: Any) -> None:
    if not fields:
        return
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    async with db.transaction() as tx:
        await tx.execute(f"UPDATE jobs SET {set_clause} WHERE id = ?", (*fields.values(), job_id))


END_RETRY_S = 5.0


async def _end_job(db: Database, job_id: str, **fields: Any) -> None:
    """`_update_job` for how an export ended, tried until it is written: on a
    full disk the database can't be written to either, and the job said
    `running` until Kotoba started again."""
    while True:
        try:
            return await _update_job(db, job_id, **fields)
        except sqlite3.OperationalError:
            logger.warning("could not record how export %s ended; trying again", job_id, exc_info=True)
        try:
            await asyncio.sleep(END_RETRY_S)
        except asyncio.CancelledError:
            if job_id not in _USER_CANCELLED:  # shutdown: it starts again next time
                raise


def _legacy_progress_number(tracker: ProgressTracker) -> float:
    """The old flat 0-100 number `jobs.progress` and pre-`ProgressTracker`
    SSE subscribers expect -- derived from the tracker so it stays
    consistent with the richer snapshot rather than tracked separately."""
    if tracker.stage == "decoding":
        return round(_SYNTH_PROGRESS_MAX + tracker.fraction * (_DECODE_PROGRESS_MAX - _SYNTH_PROGRESS_MAX), 1)
    if tracker.stage == "encoding":
        return round(_DECODE_PROGRESS_MAX + tracker.fraction * (_ENCODE_PROGRESS_MAX - _DECODE_PROGRESS_MAX), 1)
    if tracker.stage in ("done",):
        return 100.0
    return round(tracker.fraction * _SYNTH_PROGRESS_MAX, 1)


async def _publish_tracker(
    db: Database, bus: EventBus, doc_id: str, job_id: str, tracker: ProgressTracker
) -> None:
    """Persists the tracker's `snapshot()` on the job row (`progress_json`)
    alongside the legacy `progress`/`message` columns, and publishes the
    same snapshot (plus `job_id` and the legacy `progress` number, for old
    subscribers) as an `export.progress` SSE event."""
    snapshot = tracker.snapshot()
    progress_number = _legacy_progress_number(tracker)
    message = snapshot["message"] or tracker.stage
    await _update_job(
        db, job_id, progress=progress_number, message=message, progress_json=json.dumps(snapshot)
    )
    await bus.publish(
        f"doc:{doc_id}",
        "export.progress",
        {"job_id": job_id, "progress": progress_number, "message": message, **snapshot},
    )


# How often (wall-clock) the decoding/encoding stages are allowed to hit the
# DB + SSE bus via `_publish_tracker` -- those stages tick far more often
# than that's worth publishing for (once per chunk decoded, once per ffmpeg
# `-progress` block, both well under a second apart on a fast machine).
_STAGE_PUBLISH_INTERVAL_S = 1.0


def _make_throttled_publisher(
    db: Database, bus: EventBus, doc_id: str, job_id: str, tracker: ProgressTracker
) -> Callable[..., Awaitable[None]]:
    """Returns an async `publish(force=False)` closure around
    `_publish_tracker` that silently no-ops unless at least
    `_STAGE_PUBLISH_INTERVAL_S` has passed since the last publish IT
    actually performed -- `force=True` bypasses the throttle, for the
    handful of stage-boundary calls (start, stage switch, the final tick)
    that must land regardless of timing. One instance is shared across
    the whole job so the throttle window is job-wide, not per-stage."""
    last_published = 0.0

    async def publish(force: bool = False) -> None:
        nonlocal last_published
        now = monotonic()
        if not force and (now - last_published) < _STAGE_PUBLISH_INTERVAL_S:
            return
        last_published = now
        await _publish_tracker(db, bus, doc_id, job_id, tracker)

    return publish


# -- export planning: what needs synthesizing, what's already cached -------


async def read_skip_references(db: Database, doc_id: str) -> bool:
    cur = await db.execute("SELECT skip_references FROM documents WHERE id = ?", (doc_id,))
    row = await cur.fetchone()
    return True if row is None else bool(row["skip_references"])


async def read_skip_credits(db: Database) -> bool:
    """The global `settings.skip_credits` flag (default on)."""
    cur = await db.execute("SELECT skip_credits FROM settings WHERE id = 1")
    row = await cur.fetchone()
    return True if row is None else bool(row["skip_credits"])


async def read_start(db: Database, doc_id: str) -> tuple[str | None, str | None]:
    """The doc's `(body-start chapter id, sentence id)` when the global
    `start_at_body` setting is on, else `(None, None)` (export everything)."""
    cur = await db.execute(
        "SELECT d.body_start_chapter_id AS ch, d.body_start_sentence_id AS sent, s.start_at_body AS on_ FROM documents d "
        "LEFT JOIN settings s ON s.id = 1 WHERE d.id = ?",
        (doc_id,),
    )
    row = await cur.fetchone()
    if row is None or (row["on_"] is not None and not row["on_"]):
        return None, None
    return row["ch"], row["sent"]


def chunks_from_start(
    chunks: list[dict[str, Any]],
    chapters: list[dict[str, Any]],
    start_chapter_id: str | None,
    start_sentence_id: str | None,
) -> list[dict[str, Any]]:
    """`chunks` (ascending by index) from the body start on: drops chunks in
    chapters before `start_chapter_id`, and (when the start is inside its
    chapter) that chapter's chunks before the chunk holding
    `start_sentence_id`. Pure. Unknown ids filter nothing."""
    before = skipped_chapter_ids(chapters, start_chapter_id)
    out = [c for c in chunks if c["chapter_id"] not in before]
    if start_chapter_id and start_sentence_id:
        first = next(
            (c["index"] for c in out
             if c["chapter_id"] == start_chapter_id and start_sentence_id in c.get("sentence_ids", ())),
            None,
        )
        if first is not None:
            out = [c for c in out if c["chapter_id"] != start_chapter_id or c["index"] >= first]
    return out


def skipped_chapter_ids(chapters: list[dict[str, Any]], start_chapter_id: str | None) -> set[str]:
    """Ids of the chapters BEFORE `start_chapter_id` (by `index`, falling back
    to list order). Empty when there is no start or it is unknown. Pure."""
    if not start_chapter_id:
        return set()
    ordered = sorted(chapters, key=lambda c: c.get("index", 0))
    ids = [c["id"] for c in ordered]
    if start_chapter_id not in ids:
        return set()
    return set(ids[: ids.index(start_chapter_id)])


def chapters_label(positions: list[int]) -> str:
    """`[3, 4]` -> "Chapters 3-4", `[1, 3, 4, 5]` -> "Chapters 1, 3-5", from
    1-based positions (ascending). A long
    selection becomes "12 chapters": the label ends up in file names."""
    runs: list[list[int]] = []
    for p in positions:
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    parts = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)
    label = f"Chapter {parts}" if len(positions) == 1 else f"Chapters {parts}"
    return label if len(label) <= MAX_CHAPTERS_LABEL else f"{len(positions)} chapters"


def resolve_chapters(
    chapter_ids: list[str], known: dict[str, str], whole_book: list[dict[str, Any]]
) -> tuple[list[str] | None, str | None]:
    """A request's chapter selection as `(ids in book order, label)`, or
    `(None, None)` when it covers the whole book.

    `known` is the book's `{chapter id: title}` and `whole_book` the chunks a
    whole-book export includes (both from `compute_export_plan`). Only
    chapters with something to read count, also for the numbers in the label:
    with an unread cover page first, "Chapter 1" is still the first chapter.
    Raises `ValueError` for an unknown id or when nothing is left to read."""
    wanted = set(chapter_ids)
    if unknown := sorted(wanted - set(known)):
        raise ValueError(f"unknown chapter(s): {', '.join(unknown)}")
    readable = list(dict.fromkeys(c["chapter_id"] for c in whole_book))
    positions = [i for i, cid in enumerate(readable, start=1) if cid in wanted]
    if not positions:
        raise ValueError("there is nothing to read in the selected chapters")
    if len(positions) == len(readable):
        return None, None
    return [readable[p - 1] for p in positions], chapters_label(positions)


def compute_export_plan(
    doc_id: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    include_skippable: bool,
    skip_credits: bool = True,
    start_chapter_id: str | None = None,
    start_sentence_id: str | None = None,
    *,
    skip_references: bool = True,
    chapter_ids: list[str] | None = None,
    one_voice: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict], dict[str, str]]:
    """Reads `chunks.json`/`text.json` and returns
    `(included, pending, blocks_by_id, chapter_titles)`: `included` is
    every chunk that will end up in the assembled file after the
    skip-skippable filter; `pending` is the subset of those that still
    need synthesis at `(engine_id, voice_id, speed)` per
    `audio_store.status`. Raises `ValueError` on a missing/empty doc.

    `chapter_ids` narrows that to the selected chapters (None = whole book).
    An id the book no longer has (re-extracted since) is an error, never
    silently the whole book.

    `one_voice`: parts that keep another voice (`mixed_voices`) count as
    pending unless this voice has audio of its own for them.

    The one source of truth for "what counts as already done" -- used both
    by the `/exports` router (to report `resumed_from` immediately in its
    response) and `_run_export` (the actual synthesis loop), so the two
    never disagree about which chunks are cached."""
    included, blocks_by_id, chapter_titles = _included_parts(
        doc_id, engine_id, include_skippable, skip_credits, start_chapter_id, start_sentence_id, skip_references, chapter_ids
    )
    missing = mixed_voices.current_mix(doc_id, (engine_id, voice_id), included)[1] if one_voice else set()
    pending = [
        c for c in included
        if c["id"] in missing or audio_store.status(c, doc_id, engine_id, voice_id, speed) != "ready"
    ]
    return included, pending, blocks_by_id, chapter_titles


def reads_id(title: str, included: list[dict[str, Any]]) -> str:
    """Names what an export reads aloud, to tell later whether the book still
    reads the same: its text and language, what is skipped, where it starts.
    And its title, which is in the file's tags."""
    parts = [title, *(c.get("text_hash") or "" for c in included)]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


async def reads_now(
    db: Database, doc_id: str, title: str, engine_id: str, include_skippable: bool, chapter_ids: list[str] | None
) -> str | None:
    """The `reads_id` an export made now would get; None when it can't be made."""
    skip_credits = await read_skip_credits(db)
    start = await read_start(db, doc_id)
    skip_references = await read_skip_references(db, doc_id)
    try:
        included, _blocks, _titles = await asyncio.to_thread(
            _included_parts, doc_id, engine_id, include_skippable, skip_credits, *start, skip_references, chapter_ids
        )
    except (OSError, ValueError):
        return None
    return reads_id(title, included)


def _included_parts(
    doc_id: str,
    engine_id: str,
    include_skippable: bool,
    skip_credits: bool,
    start_chapter_id: str | None,
    start_sentence_id: str | None,
    skip_references: bool,
    chapter_ids: list[str] | None,
) -> tuple[list[dict[str, Any]], dict[str, dict], dict[str, str]]:
    """`compute_export_plan` without what still has to be made. Blocking."""
    text_path = get_docs_dir() / doc_id / "text.json"
    try:
        chunks = sorted(chunk_store.load_chunks_sync(doc_id), key=lambda c: c["index"])
    except FileNotFoundError:
        raise ValueError(f"document {doc_id!r} has no chunks/text yet") from None
    if not text_path.exists():
        raise ValueError(f"document {doc_id!r} has no chunks/text yet")
    text_doc = json.loads(text_path.read_text(encoding="utf-8"))
    blocks_by_id = {b["id"]: b for b in text_doc.get("blocks", [])}
    chapter_titles = {c["id"]: c["title"] for c in text_doc.get("chapters", [])}

    unread = unread_parts(get_docs_dir() / doc_id) if engine_id == RECORDING else {}

    def _wanted(c: dict[str, Any]) -> bool:
        if engine_id == RECORDING:  # all that is read, and no more
            return c["id"] not in unread
        block = blocks_by_id.get(c["block_id"], {})
        if block.get("kind") == "credit":
            # Follows the global setting, not the per-export flag alone.
            return include_skippable or not skip_credits
        if block.get("kind") == "reference":
            # Follows the book's own toggle.
            return include_skippable or not skip_references
        return include_skippable or not block.get("skippable", False)

    # Filter by the start BEFORE the skippable filter, so the start
    # sentence's chunk is found even if it would be skipped itself.
    from_start = chunks_from_start(chunks, text_doc.get("chapters", []), start_chapter_id, start_sentence_id)
    included = [c for c in from_start if _wanted(c)]
    if chapter_ids is not None:
        if any(cid not in chapter_titles for cid in chapter_ids):
            raise ValueError("the selected chapters are no longer in this book; choose them again")
        selected = set(chapter_ids)
        included = [c for c in included if c["chapter_id"] in selected]
        if not included:
            raise ValueError("there is nothing to read in the selected chapters")
    if not included:
        raise ValueError("no chunks to export (document is empty, or all content is skippable)")
    return included, blocks_by_id, chapter_titles


# -- public entry point -----------------------------------------------------


async def create_export(
    *,
    db: Database,
    bus: EventBus,
    engines: EngineManager,
    background_tasks: set,
    doc_id: str,
    fmt: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    include_skippable: bool,
    chapter_ids: list[str] | None = None,
    chapters_label: str | None = None,
    one_voice: bool = False,
    mix_id: str | None = None,
    reads: str | None = None,
    on_part_made: PartMade | None = None,
) -> str:
    """Inserts the `jobs` row and schedules the export as a background
    `asyncio.Task` (tracked on `background_tasks`, mirroring
    `services.background.track_background`, so the app lifespan can cancel
    it on shutdown). Returns the new job's id immediately — callers poll
    `GET /api/jobs/{id}` or listen for `export.*` on the doc's SSE topic."""
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    params: dict[str, Any] = {
        "format": fmt,
        "engine_id": engine_id,
        "voice_id": voice_id,
        "speed": speed,
        "include_skippable": include_skippable,
    }
    if chapter_ids is not None:
        params["chapter_ids"] = chapter_ids
        params["chapters_label"] = chapters_label
    if one_voice:
        params["one_voice"] = True
    if mix_id is not None:
        params["mix_id"] = mix_id
    if reads is not None:
        params["reads"] = reads
    params_json = json.dumps(params)
    async with db.transaction() as tx:
        await tx.execute(
            "INSERT INTO jobs (id, doc_id, kind, status, progress, message, params_json, created_at) "
            "VALUES (?, ?, 'export', 'running', 0, 'queued', ?, ?)",
            (job_id, doc_id, params_json, _now_iso()),
        )

    _spawn_export(
        db=db,
        bus=bus,
        engines=engines,
        background_tasks=background_tasks,
        doc_id=doc_id,
        job_id=job_id,
        fmt=fmt,
        engine_id=engine_id,
        voice_id=voice_id,
        speed=speed,
        include_skippable=include_skippable,
        chapter_ids=chapter_ids,
        chapters_label=chapters_label,
        one_voice=one_voice,
        on_part_made=on_part_made,
    )
    return job_id


def _spawn_export(
    *,
    db: Database,
    bus: EventBus,
    engines: EngineManager,
    background_tasks: set,
    doc_id: str,
    job_id: str,
    fmt: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    include_skippable: bool,
    chapter_ids: list[str] | None,
    chapters_label: str | None,
    one_voice: bool = False,
    on_part_made: PartMade | None = None,
) -> asyncio.Task:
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
            chapter_ids=chapter_ids,
            chapters_label=chapters_label,
            one_voice=one_voice,
            on_part_made=on_part_made,
        )
    )
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    _RUNNING_EXPORTS[job_id] = task

    def _cleanup(_t: asyncio.Task, jid: str = job_id) -> None:
        _RUNNING_EXPORTS.pop(jid, None)
        _USER_CANCELLED.discard(jid)

    task.add_done_callback(_cleanup)
    return task


# Interrupted ones of a book whose drive wasn't there at start.
waiting_for_drive: dict[str, str] = {}  # job id -> book


async def resume_interrupted_exports(
    *,
    db: Database,
    bus: EventBus,
    engines: EngineManager,
    background_tasks: set,
    on_part_made: PartMade | None = None,
    only: set[str] | None = None,
) -> int:
    """Startup, and for the jobs in `only` once their drive is back: restarts
    export jobs a previous process left unfinished --
    `pending` (shutdown-cancelled, see `_run_export`) or `running` (hard
    crash / SIGKILL; nothing in this fresh process can be running yet) --
    under the SAME job id and params, so watchers keep following them.
    Already-synthesized chunk audio is reused by the export plan. Returns
    the number resumed."""
    cur = await db.execute(
        "SELECT id, doc_id, params_json FROM jobs WHERE kind = 'export' AND status IN ('pending', 'running')"
    )
    rows = await cur.fetchall()
    if only is None:
        waiting_for_drive.clear()
    for gone in (only or set()) - {r["id"] for r in rows}:
        waiting_for_drive.pop(gone, None)
    resumed = 0
    for row in rows:
        if row["id"] in _RUNNING_EXPORTS or (only is not None and row["id"] not in only):
            continue
        if await asyncio.to_thread(audio_locations.is_away, get_docs_dir() / row["doc_id"]):
            waiting_for_drive[row["id"]] = row["doc_id"]
            await _update_job(db, row["id"], status="pending", message=audio_locations.describe_away(get_docs_dir() / row["doc_id"]))
            continue
        if only is not None and waiting_for_drive.pop(row["id"], None) is None:
            continue  # cancelled just now
        try:
            params = json.loads(row["params_json"] or "{}")
            fmt = params["format"]
            engine_id = params["engine_id"]
            voice_id = params["voice_id"]
            speed = float(params["speed"])
            include_skippable = bool(params.get("include_skippable", False))
            chapter_ids = params.get("chapter_ids")
            label = params.get("chapters_label")
            one_voice = bool(params.get("one_voice", False))
        except (ValueError, KeyError, TypeError):
            await _update_job(
                db, row["id"], status="failed",
                message="could not resume: missing export parameters", finished_at=_now_iso(),
            )
            continue
        if engine_id in card_later_engines():
            await _update_job(db, row["id"], status="pending", message="Waiting for the graphics card")
            continue
        await _update_job(db, row["id"], status="running", message="resuming")
        _spawn_export(
            db=db, bus=bus, engines=engines, background_tasks=background_tasks,
            doc_id=row["doc_id"], job_id=row["id"], fmt=fmt, engine_id=engine_id,
            voice_id=voice_id, speed=speed, include_skippable=include_skippable,
            chapter_ids=chapter_ids, chapters_label=label, one_voice=one_voice,
            on_part_made=on_part_made,
        )
        resumed += 1
    return resumed


# Waits while the book is moved to another drive (`audio_moves`). Set at start.
settled: Callable[[str], Awaitable[None]] | None = None


# -- the export job itself ---------------------------------------------------


async def _run_export(
    *,
    db: Database,
    bus: EventBus,
    engines: EngineManager,
    doc_id: str,
    job_id: str,
    fmt: str,
    engine_id: str,
    voice_id: str,
    speed: float,
    include_skippable: bool,
    chapter_ids: list[str] | None = None,
    chapters_label: str | None = None,
    one_voice: bool = False,
    on_part_made: PartMade | None = None,
) -> None:
    tracker: ProgressTracker | None = None
    parts_dir = get_docs_dir() / doc_id / "exports" / f".parts-{job_id}"
    try:
        doc_cur = await db.execute("SELECT title FROM documents WHERE id = ?", (doc_id,))
        doc_row = await doc_cur.fetchone()
        if doc_row is None:
            raise ValueError(f"document {doc_id!r} not found")
        title = doc_row["title"]
        if chapters_label:
            title = f"{title} - {chapters_label}"

        if settled is not None:
            await settled(doc_id)
        await asyncio.to_thread(_make_place, doc_id)
        # Or after an update it would keep the audio of the old text next to new.
        await text_checks.checked(doc_id)
        included, pending, _blocks_by_id, chapter_titles = compute_export_plan(
            doc_id, engine_id, voice_id, speed, include_skippable, await read_skip_credits(db),
            *await read_start(db, doc_id),
            skip_references=await read_skip_references(db, doc_id),
            chapter_ids=chapter_ids,
            one_voice=one_voice,
        )
        # Again here: the check above, or the time until a restart, can have changed it.
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE jobs SET params_json = json_set(params_json, '$.reads', ?) WHERE id = ?",
                (reads_id(doc_row["title"], included), job_id),
            )
        # The export reads its own links to the parts, taken now: the book's
        # audio can change under it (another voice for a stretch, #161).
        await asyncio.to_thread(audio_store.remove_tree, parts_dir, True)
        todo = {c["id"] for c in pending}
        taken = await asyncio.to_thread(
            _take_parts, parts_dir, doc_id, engine_id, voice_id, speed, [c for c in included if c["id"] not in todo],
            one_voice,
        )
        pending = [c for c in included if c["id"] not in taken]
        pending_ids = {c["id"] for c in pending}

        # Size the tracker's weighted total from ACTUAL cached durations
        # where known (already-`ready` chunks) and an estimate otherwise
        # (see `_estimate_chunk_duration_s`) -- and seed `done`/`done_weight`
        # from those same already-ready chunks, so a resumed export (same
        # settings as a prior run/cancellation) starts at its true
        # completion fraction instead of 0%.
        total_weight = 0.0
        done_weight = 0.0
        for c in included:
            if c["id"] in pending_ids:
                total_weight += _estimate_chunk_duration_s(c)
            else:
                sidecar = _part_sidecar(parts_dir, c["id"])
                dur = float(sidecar.get("duration_s") or _estimate_chunk_duration_s(c))
                total_weight += dur
                done_weight += dur

        tracker = ProgressTracker()
        publish = _make_throttled_publisher(db, bus, doc_id, job_id, tracker)
        already_done = len(included) - len(pending)
        # Always starts in "synthesizing" even when `pending` is empty (a
        # fully-cached resume) -- `_assemble` switches to "decoding" then
        # "encoding" itself (each with its own `total`/`unit` via
        # `set_stage(..., total=...)`), so there's no need to pre-guess
        # which stage label applies before synthesis has even been
        # skipped.
        tracker.start(len(included), "chunks", total_weight=total_weight, weight_unit="audio_s", stage="synthesizing")
        tracker.seed_done(already_done, done_weight=done_weight)
        tracker.set_stage("synthesizing", f"synthesizing {already_done}/{len(included)} chunks")
        await publish(force=True)

        # Chunks a permanent (4xx) synthesis failure ruled out -- e.g. text
        # that normalizes to nothing (a lone "*" scene-break marker) trips
        # the engine's "text must not be empty" 400. `services/scheduler/`
        # already treats a permanent 4xx as "the input is the problem, can't
        # succeed" and gives up on that one chunk without failing the rest
        # of the document (see its `_run_job`/`httpx.HTTPStatusError`
        # handling); an export has to be just as tolerant of the same dead
        # chunk, or a single unsynthesizable chunk anywhere in the book
        # permanently blocks every export (and every Retry) of it. Skipped
        # chunks are passed to `_assemble` so it knows not to look for their
        # (nonexistent) cached audio.
        skipped_ids: set[str] = set()
        last_refusal = ""

        stops: list[float] = []  # when the engine was found to have stopped
        stops_at_part = 0

        async def show(stage: str, message: str) -> None:
            if (tracker.stage, tracker.message) != (stage, message):
                if stage == "waiting":
                    tracker.forget_rate()  # the wait isn't work, and nobody knows how long it takes
                tracker.set_stage(stage, message)
                await publish(force=True)

        async def engine_back(exc: Exception) -> None:
            """Waits until the engine runs again after `exc`, or raises."""
            nonlocal stops_at_part
            logger.warning("export %s: lost the engine %r: %s", job_id, engine_id, exc)
            now = monotonic()
            stops[:] = [*(t for t in stops if now - t < STOPS_WITHIN_S), now]
            stops_at_part += 1
            if stops_at_part >= MAX_STOPS_PER_PART or len(stops) >= MAX_STOPS:
                raise RuntimeError("the speech engine keeps stopping; try again later, or with another voice") from exc
            await show("waiting", ENGINE_STOPPED_MESSAGE if engines.has_answered(engine_id) else ENGINE_STARTS_MESSAGE)
            if not await engines.wait_until_back(engine_id):
                raise RuntimeError("the speech engine isn't running") from exc

        async def ready_engine() -> None:
            """Loads the voice, and waits for the graphics card as long as that
            takes, unless this voice can never fit on it."""
            refused = False
            while True:
                if engines.books_wait(engine_id):
                    engines.check_fits(engine_id)
                    await show("waiting", WAITING_MESSAGE if engines.vram_pressure else NO_ROOM_MESSAGE)
                elif refused and not await engines.worth_trying(engine_id):
                    await show("waiting", NO_ROOM_MESSAGE)
                else:
                    await show("synthesizing", f"synthesizing {int(tracker.done)}/{int(tracker.total)} chunks")
                    try:
                        return await engines.acquire(engine_id)
                    except EngineTooBigError:
                        raise
                    except EngineVramWaitError:
                        refused = True
                        await show("waiting", NO_ROOM_MESSAGE)
                    except Exception as exc:
                        if not lost_engine(exc):
                            raise
                        await engine_back(exc)
                        continue
                await asyncio.sleep(PRESSURE_POLL_S)

        if pending:
            await ready_engine()
            # Export only ever runs at the base 1.0x speed (see the module
            # docstring's "export always runs at 1.0x" note), as does the
            # scheduler -- nothing derives non-1.0 speeds any more.

            for chunk in pending:
                stops_at_part = 0
                if engines.books_wait(engine_id):
                    await ready_engine()  # it may be unloaded by then
                try:
                    tries = 3  # taken away again before it was linked: once more
                    while tries > 0:
                        chunk = await _spoken_now(doc_id, chunk)
                        try:
                            await part_synthesis.make_part(
                                db=db,
                                engines=engines,
                                doc_id=doc_id,
                                chunk=chunk,
                                engine_id=engine_id,
                                voice_id=voice_id,
                                speed=speed,
                                one_voice=one_voice,
                            )
                        except audio_store.TextChanged:
                            tries -= 1
                            continue
                        except Exception as exc:
                            if not lost_engine(exc):
                                raise
                            await engine_back(exc)
                            await ready_engine()
                            continue
                        tries -= 1
                        if await asyncio.to_thread(
                            _take_parts, parts_dir, doc_id, engine_id, voice_id, speed, [chunk], one_voice
                        ):
                            break
                    else:
                        raise ValueError(f"the audio of part {chunk['index'] + 1} keeps disappearing")
                except httpx.HTTPStatusError as exc:
                    permanent = exc.response is not None and exc.response.status_code < 500
                    if not permanent:
                        raise
                    logger.warning(
                        "export %s: chunk %s permanently failed synthesis (%s) -- "
                        "skipping it, keeping the rest of the export",
                        job_id, chunk["id"], exc,
                    )
                    skipped_ids.add(chunk["id"])
                    last_refusal = describe_exc(exc)
                    tracker.advance(1, weight=_estimate_chunk_duration_s(chunk))
                    tracker.set_stage("synthesizing", f"synthesizing {int(tracker.done)}/{int(tracker.total)} chunks")
                    await publish(force=True)
                    continue
                sidecar = _part_sidecar(parts_dir, chunk["id"])
                actual_duration_s = float(sidecar.get("duration_s") or _estimate_chunk_duration_s(chunk))
                tracker.advance(1, weight=actual_duration_s)
                if on_part_made is not None:
                    await on_part_made(doc_id)
                await bus.publish(
                    f"doc:{doc_id}",
                    "chunk.ready",
                    {"chunk_id": chunk["id"], "engine_id": engine_id, "voice_id": voice_id, "speed": speed},
                )
                tracker.set_stage("synthesizing", f"synthesizing {int(tracker.done)}/{int(tracker.total)} chunks")
                # Unthrottled (force=True): synthesis is the GPU-bound,
                # seconds-per-chunk part of the job, so one publish per
                # chunk is exactly the update cadence readers want -- unlike
                # `_assemble`'s decode/encode ticks (see `publish` usage
                # below), which fire far more often than that.
                await publish(force=True)

        if len(skipped_ids) == len(included):
            raise ValueError(f"no part of it could be made into audio ({last_refusal})")

        # `_assemble` drives the tracker itself from here -- "decoding"
        # then "encoding", each `set_stage(..., total=..., unit=...)` with
        # its own units, via the same throttled `publish` closure.
        out_path, total_ms = await _assemble(
            doc_id=doc_id,
            title=title,
            chunks=included,
            chapter_titles=chapter_titles,
            engine_id=engine_id,
            voice_id=voice_id,
            speed=speed,
            fmt=fmt,
            tracker=tracker,
            publish=publish,
            job_id=job_id,
            skip_audio_ids=skipped_ids,
            parts_dir=parts_dir,
        )

        tracker.set_stage("done", "done")
        await _end_job(
            db,
            job_id,
            status="done",
            progress=100,
            message="done",
            result_path=str(out_path),
            finished_at=_now_iso(),
            progress_json=json.dumps(tracker.snapshot()),
        )
        await bus.publish(
            f"doc:{doc_id}",
            "export.done",
            {"job_id": job_id, "result_path": str(out_path), "duration_s": round(total_ms / 1000, 2)},
        )
    except asyncio.CancelledError:
        if job_id not in _USER_CANCELLED:
            # Shutdown (lifespan cancelling background tasks), not the user:
            # leave the job resumable. `pending` is non-terminal everywhere
            # (web/desktop/phone) and `resume_interrupted_exports` picks it
            # up on the next start with the same id.
            logger.info("export %s interrupted by shutdown (doc %s)", job_id, doc_id)
            try:
                await _update_job(db, job_id, status="pending", message=INTERRUPTED_MESSAGE)
            except Exception:  # noqa: BLE001 - db may already be closing; startup recovers 'running' rows too
                logger.warning("could not mark export %s interrupted", job_id, exc_info=True)
            raise
        logger.info("export %s cancelled for doc %s", job_id, doc_id)
        if tracker is not None:
            # `tracker.unit_label` (not a hardcoded "chunks") because a
            # cancel landing during `_assemble`'s "decoding"/"encoding"
            # stages sees `done`/`total` in that stage's own unit --
            # "chunks" during decoding, "s" of audio muxed during
            # encoding -- not the synthesis stage's chunk count.
            message = (
                f"cancelled at {int(tracker.done)}/{int(tracker.total)} {tracker.unit_label}; "
                "already-synthesized audio is kept"
            )
            tracker.set_stage("cancelled", message)
            snapshot = tracker.snapshot()
        else:
            message = "cancelled"
            snapshot = None
        await _end_job(
            db,
            job_id,
            status="cancelled",
            message=message,
            finished_at=_now_iso(),
            progress_json=json.dumps(snapshot) if snapshot is not None else None,
        )
        await bus.publish(
            f"doc:{doc_id}",
            "export.cancelled",
            {"job_id": job_id, "message": message, **(snapshot or {})},
        )
        raise
    except Exception as exc:  # noqa: BLE001 - surface any failure on the job/SSE
        if shutdown.is_shutting_down() and job_id not in _USER_CANCELLED:
            # A failure while the app is going down (e.g. ffmpeg killed by
            # the same signal) is an interruption, not a real failure.
            logger.info("export %s interrupted during shutdown (%s)", job_id, exc)
            try:
                await _update_job(db, job_id, status="pending", message=INTERRUPTED_MESSAGE)
            except Exception:  # noqa: BLE001
                logger.warning("could not mark export %s interrupted", job_id, exc_info=True)
            return
        logger.exception("export failed for doc %s", doc_id)
        doc_dir = get_docs_dir() / doc_id
        away = await asyncio.to_thread(audio_locations.is_away, doc_dir)  # else it is ffmpeg's text
        if away:
            error = audio_locations.describe_away(doc_dir)
        elif disk_space.is_storage_error(exc):
            own = isinstance(exc, sqlite3.Error)  # the database
            # The book can have lost its place on the drive since (`leave_if_empty`).
            folder = get_docs_dir() if own else getattr(exc, "folder", None) or doc_dir / "exports"
            error = disk_space.describe_at(exc, folder, "and try again")
        else:
            error = str(exc)
        snapshot = None
        if tracker is not None:
            tracker.set_stage("failed", error)
            snapshot = tracker.snapshot()
        await _end_job(
            db, job_id, status="failed", message=error, finished_at=_now_iso(),
            progress_json=json.dumps(snapshot) if snapshot is not None else None,
        )
        await bus.publish(f"doc:{doc_id}", "export.failed", {"job_id": job_id, "error": error})
    finally:
        await asyncio.shield(_tidy(db, bus, doc_id, parts_dir))


async def _tidy(db: Database, bus: EventBus, doc_id: str, parts_dir: Path) -> None:
    await asyncio.to_thread(audio_store.remove_tree, parts_dir, True)
    if await asyncio.to_thread(audio_locations.is_away, get_docs_dir() / doc_id):
        audio_locations.unsure.add(doc_id)  # `tidy_book`, when it is back
    if await leave_place(db, doc_id):
        await bus.publish(GLOBAL_TOPIC, "storage.changed", {"reason": "locations"})


async def is_running(db: Database, doc_id: str) -> bool:
    return bool(await db.execute_fetchall(
        "SELECT 1 FROM jobs WHERE doc_id = ? AND kind = 'export' AND status IN ('pending','running') LIMIT 1", (doc_id,)
    ))


async def tidy_book(db: Database, doc_id: str) -> None:
    """What exports that ended without the book's drive left on it."""
    rows = await db.execute_fetchall(
        "SELECT id FROM jobs WHERE doc_id = ? AND kind = 'export' AND status IN ('pending','running')", (doc_id,)
    )
    working = {f".parts-{r['id']}" for r in rows} | {f".parts-{job_id}" for job_id in _RUNNING_EXPORTS}

    def remove() -> None:
        for d in (get_docs_dir() / doc_id / "exports").glob(".parts-*"):
            if d.name not in working:
                audio_store.remove_tree(d, True)

    await asyncio.to_thread(remove)
    await leave_place(db, doc_id)


async def leave_place(db: Database, doc_id: str) -> bool:
    """After an export is gone or failed: a book without any files has no place
    on another drive any more, which would keep that from being removed."""
    def leave() -> bool:
        with audio_store.AUDIO_DELETE_LOCK:
            return audio_locations.leave_if_empty(get_docs_dir() / doc_id)

    try:
        if await is_running(db, doc_id):
            return False  # it uses the place, also when the app stops now
        return await asyncio.to_thread(leave)
    except Exception:  # noqa: BLE001
        logger.warning("couldn't tidy up the exports of %s", doc_id, exc_info=True)
        return False


def _make_place(doc_id: str) -> None:
    with audio_store.AUDIO_DELETE_LOCK:
        audio_locations.ensure(get_docs_dir() / doc_id)


async def _spoken_now(doc_id: str, chunk: dict[str, Any]) -> dict[str, Any]:
    """The part as the book has it now: how its text is spoken can change
    during the export (the book's language). With other text the book was read
    again, and the parts already taken don't go with the new ones."""
    try:
        now = await chunk_store.chunk_by_id(doc_id, chunk["id"])
    except (OSError, ValueError):
        return chunk
    if now is None or now.get("text") != chunk.get("text"):
        raise ValueError("the book's text changed while it was exported; export it again")
    return now


def _take_parts(
    parts_dir: Path, doc_id: str, engine_id: str, voice_id: str, speed: float, chunks: list[dict[str, Any]],
    one_voice: bool = False,
) -> set[str]:
    """Links the current audio of `chunks` into `parts_dir`; returns the ids
    of those that had any. `one_voice`: only audio made by that voice, also
    when the part itself keeps another (its own audio then waits in the `OWN_SPEED` folder)."""
    taken = set()
    for chunk in chunks:
        with audio_store.AUDIO_DELETE_LOCK:
            if not (get_docs_dir() / doc_id).is_dir():
                raise ValueError(f"document {doc_id!r} was deleted during the export")
            parts_dir.mkdir(parents=True, exist_ok=True)
            for at in (speed, audio_store.OWN_SPEED) if one_voice else (speed,):
                opus = audio_store.opus_path(doc_id, engine_id, voice_id, at, chunk["id"])
                sidecar = audio_store.json_path(doc_id, engine_id, voice_id, at, chunk["id"])
                try:
                    side = audio_store.load_sidecar(sidecar)
                    if side.get("text_hash") != chunk.get("text_hash"):
                        continue
                    if one_voice and mixed_voices.made_by(side, (engine_id, voice_id)) != (engine_id, voice_id):
                        continue
                    audio_store.link_or_copy(opus, parts_dir / opus.name)
                    audio_store.link_or_copy(sidecar, parts_dir / sidecar.name)
                except (FileNotFoundError, ValueError):
                    continue
                taken.add(chunk["id"])
                break
    return taken


def _part_sidecar(parts_dir: Path, chunk_id: str) -> dict[str, Any]:
    try:
        return audio_store.load_sidecar(parts_dir / f"{chunk_id}.json")
    except (OSError, ValueError):
        return {}


# -- synthesis (direct EngineManager path — see module docstring) -----------


# -- assembly: decode -> silence gaps -> concat demuxer -> encode -----------


async def _run_ffmpeg(args: list[str]) -> None:
    proc = await audio_store.start_program(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args,
    )
    try:
        _, stderr = await proc.communicate()
    finally:
        # Any abnormal exit (cancellation, other exception) must not leave
        # the child running or unreaped. `TemporaryDirectory` cleanup in
        # `_assemble` still removes the tmp WAV/concat files.
        await _kill_and_reap(proc)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {stderr.decode(errors='replace')}")


_kill_and_reap = shutdown.kill_and_reap


class _FfmpegProgressParser:
    """Incrementally parses ffmpeg's `-progress pipe:1 -nostats` machine-
    readable progress stream, fed one line at a time as it arrives from
    the subprocess (or, in tests, from a captured sample with no
    subprocess involved).

    The format (see `ffmpeg -h full` / `Progress information`) is a
    repeating sequence of plain `key=value` lines, one full "block" of
    stats per report -- terminated by ffmpeg's own `progress=continue` (or
    `progress=end` on the last one) line, e.g.:

        bitrate=  70.1kbits/s
        total_size=1029952
        out_time_us=117533500
        out_time_ms=117533500
        out_time=00:01:57.533500
        dup_frames=0
        drop_frames=0
        speed= 185x
        progress=continue

    `feed_line` returns the completed block as a `{key: value}` dict the
    moment the terminator line arrives, and `None` for every line before
    that (an in-progress block's fields aren't meaningful on their own --
    e.g. `out_time_us` without the paired `progress=` line could be read
    mid-update).
    """

    def __init__(self) -> None:
        self._current: dict[str, str] = {}

    def feed_line(self, line: str) -> dict[str, str] | None:
        line = line.strip()
        if not line or "=" not in line:
            return None
        key, _, value = line.partition("=")
        self._current[key] = value.strip()
        if key != "progress":
            return None
        block, self._current = self._current, {}
        return block


def _progress_out_time_s(block: dict[str, str]) -> float | None:
    """Extracts the elapsed output position (seconds) from one parsed
    `-progress` block. Prefers `out_time_us` (microseconds, per ffmpeg's
    own docs) over `out_time_ms` -- despite its name, `out_time_ms` is
    ALSO reported in microseconds by ffmpeg (a long-standing quirk/bug
    across ffmpeg versions: the two fields carry the same raw value), so
    treating it as milliseconds would overstate progress by 1000x. Only
    falls back to it at all in case some ffmpeg build ever omits
    `out_time_us`."""
    for key in ("out_time_us", "out_time_ms"):
        raw = block.get(key)
        if raw is None:
            continue
        try:
            return int(raw) / 1_000_000.0
        except ValueError:
            continue
    return None


async def _run_ffmpeg_encode(
    args: list[str], *, on_progress: Callable[[float], Awaitable[None]] | None = None
) -> None:
    """Like `_run_ffmpeg`, but for the final concat-demuxer -> aac/mp3 mux
    specifically: appends `-progress pipe:1 -nostats` and streams stdout
    line-by-line through `_FfmpegProgressParser`, `await`ing
    `on_progress(out_time_s)` for each completed block -- this is what
    lets `_assemble` advance a `ProgressTracker` in real time during the
    mux instead of the tracker sitting frozen from the moment "encoding"
    starts until ffmpeg exits (the bug this function exists to fix; long
    books' final mux takes minutes, not the sub-second per-chunk ffmpeg
    calls used everywhere else in this module).

    stdout and stderr are drained concurrently (`asyncio.gather`) rather
    than via `communicate()` -- `communicate()` buffers the whole output
    and only returns after the process exits, which is exactly the
    "invisible until done" behavior being fixed here.

    Any exit other than normal completion (cancellation, or an exception
    from `on_progress` such as a failed DB write) kills and reaps the ffmpeg
    child before propagating.
    """
    proc = await audio_store.start_program(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, "-progress", "pipe:1", "-nostats",
    )
    stdout, stderr = proc.stdout, proc.stderr
    assert stdout is not None and stderr is not None

    async def _drain_progress() -> None:
        parser = _FfmpegProgressParser()
        async for raw_line in stdout:
            block = parser.feed_line(raw_line.decode(errors="replace"))
            if block is None or on_progress is None:
                continue
            out_s = _progress_out_time_s(block)
            if out_s is not None:
                await on_progress(out_s)

    try:
        _, err = await asyncio.gather(_drain_progress(), stderr.read())
        await proc.wait()
    finally:
        # on_progress raising, cancellation, anything: don't leave ffmpeg
        # blocked on a full stdout pipe, and always reap it.
        await _kill_and_reap(proc)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {err.decode(errors='replace')}")


async def _ffprobe_duration(path: Path) -> float | None:
    proc = await audio_store.start_program(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path),
    )
    try:
        out, _ = await proc.communicate()
    finally:
        await _kill_and_reap(proc)
    if proc.returncode != 0:
        return None
    try:
        return float(out.decode().strip())
    except ValueError:
        return None


async def _decode_opus_to_wav(src: Path, dst: Path, pad_ms: int = 0, gain_db: float = 0.0) -> None:
    """Decodes `src` to WAV, `gain_db` louder and with `pad_ms` of trailing
    silence appended."""
    filters = [f"volume={gain_db}dB"] if gain_db else []
    if pad_ms > 0:
        filters.append(f"apad=pad_dur={pad_ms / 1000:.3f}")
    chain = ["-af", ",".join(filters)] if filters else []
    await _run_ffmpeg(["-i", str(src), *chain, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)])


def _concat_line(path: Path) -> str:
    # Concat-demuxer list entries are single-quoted; escape any literal `'`
    # in the path (tmp dirs are uuid-named so this is defensive, not load
    # bearing).
    escaped = str(path).replace("'", "'\\''")
    return f"file '{escaped}'"


_METADATA_ESCAPE_RE = re.compile(r"([=;#\\\n])")


def _esc_meta(value: str) -> str:
    escaped = _METADATA_ESCAPE_RE.sub(r"\\\1", value)
    # ffmpeg takes a line end after a backslash for part of the value, also
    # when that backslash is escaped itself ("Backup of D:\\"). A NUL ends the
    # value too, and isn't kept.
    return f"{escaped}\0" if escaped.endswith("\\") else escaped


def _build_ffmetadata(title: str, chapter_bounds: dict[str, dict[str, Any]]) -> str:
    lines = [
        ";FFMETADATA1",
        f"title={_esc_meta(title)}",
        "artist=Kotoba",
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
    tracker: ProgressTracker | None = None,
    publish: Callable[..., Awaitable[None]] | None = None,
    skip_audio_ids: frozenset[str] | set[str] = frozenset(),
    parts_dir: Path | None = None,
) -> tuple[Path, float]:
    """Decodes each included chunk's cached `.opus` to WAV with the same
    trailing silence live playback serves (`chunk_pause`: `CHUNK_PAUSE_MS`
    plus the next played chunk's `gap_before_ms`), and encodes the
    concat-demuxer sequence to the final m4b/mp3. Returns
    `(output_path, total_duration_ms)`.

    The pause is the TAIL of the chunk before it, so a chapter starts exactly
    at its heading's audio: `chapter_bounds[chapter_id]["start"]` is the
    cumulative position where its first included chunk's audio begins;
    `"end"` is the position after its last chunk's audio AND tail pause (the
    heading gap before the next chapter therefore ends the previous one).
    This keeps chapters contiguous (`end[i] == start[i+1]`) with the first
    start exactly 0. The first chunk's own `gap_before_ms` is not rendered
    (nothing precedes it), same as live playback.

    Progress instrumentation (both `tracker`/`publish` optional -- callers
    that don't care about progress, e.g. a future direct/test caller, can
    omit both and get the old silent behavior): drives `tracker` through
    two stages of its own, each sized with `set_stage(..., total=...,
    unit=...)` --

    - **"decoding"**: one unit per chunk as its `.opus` (+ any silence gap)
      is decoded to WAV. Measured on this repo's sample book
      (`doc-bb7a81c4ae24`, 771 chunks, ~135 min of audio): ~40s wall time
      -- dominated by ffmpeg's own process-spawn overhead (one subprocess
      per chunk, ~38ms each) rather than chunk audio length, hence tracking
      it in chunks (not decoded-seconds) like the synthesis stage. That
      ~40s is NOT trivial next to the final encode step measured on the
      same book (~44s, see "encoding" below) -- comparable magnitude, not
      a rounding error -- so it gets its own tracked stage rather than
      being silently absorbed into "encoding" or left unaccounted for.
    - **"encoding"**: seconds of output muxed, fed by `_run_ffmpeg_encode`
      parsing the final ffmpeg's own `-progress pipe:1` stream in real
      time (see `_FfmpegProgressParser`) -- this is the fix for the bug
      this stage was added for: previously the tracker's snapshot just
      sat frozen (`fraction: 1.0` left over from synthesis, `elapsed_s`
      not advancing between publishes) for the whole mux, which the same
      771-chunk book takes ~44s wall time to run (real ffmpeg `speed=`
      reported ~185x realtime -- i.e. `rate_label` here reads something
      like "185.0x realtime", not a placeholder).

    `publish` is expected to be a throttled closure (see
    `_make_throttled_publisher`) -- it's called after every chunk decoded
    and every encode progress tick, both of which fire far more often than
    is worth a DB write + SSE publish, so the throttling has to live in
    `publish` itself, not here.
    """
    out_dir = get_docs_dir() / doc_id / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    export_id = f"exp-{uuid.uuid4().hex[:12]}"
    ext = "m4b" if fmt == "m4b" else "mp3"
    out_path = out_dir / f"{export_id}.{ext}"

    # Pre-calculate total audio duration for decoding stage (for accurate
    # progress rate tracking in audio-seconds per compute-second).
    # A recording has its own pauses.
    pauses = (
        dict.fromkeys((c["id"] for c in chunks), 0) if engine_id == RECORDING
        else chunk_pause.tail_pauses_ms(chunks, skip_audio_ids)
    )
    parts = parts_dir or audio_store.chunk_audio_dir(doc_id, engine_id, voice_id, speed)
    decoding_total_s = 0.0
    for chunk in chunks:
        if chunk["id"] in skip_audio_ids:
            continue
        gap_ms = pauses[chunk["id"]]
        sidecar = _part_sidecar(parts, chunk["id"])
        duration_s = float(sidecar.get("duration_s") or 0.0)
        decoding_total_s += (gap_ms / 1000.0) + duration_s

    if tracker is not None:
        # Guard against degenerate case: if no sidecars / zero durations,
        # fall back to chunk-count weighting so fraction still advances.
        decoding_weight = decoding_total_s if decoding_total_s > 0 else None
        tracker.set_stage(
            "decoding",
            f"decoding 0/{len(chunks)} chunks",
            total=len(chunks),
            total_weight=decoding_weight,
            unit="chunks",
            weight_unit="audio_s" if decoding_weight is not None else "chunks",
        )
        if publish is not None:
            await publish(force=True)

    try:
        # The whole book uncompressed, about 170 MB an hour: next to the book,
        # not in /tmp, which is memory on many Linux systems.
        if parts_dir is not None:
            parts_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"audiobook-export-{job_id}-", dir=parts_dir) as tmp:
            tmp_path = Path(tmp)
            list_lines: list[str] = []
            cumulative_ms = 0.0
            chapter_bounds: dict[str, dict[str, Any]] = {}
            current_chapter_id: str | None = None
            seq = 0
            # Phone-companion timeline: one entry per included chunk that has
            # audio in the file. Spans the chunk's audio plus its trailing
            # pause, so segments are contiguous, exactly as live playback lays
            # the (padded) chunks out.
            timeline_segments: list[TimelineSegment] = []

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

                # `skip_audio_ids` chunks (e.g. a permanently-failed synthesis
                # `_run_export` already logged and skipped) have no cached
                # `.opus` to decode and contribute nothing to the file.
                if chunk["id"] in skip_audio_ids:
                    if tracker is not None:
                        tracker.advance(1, weight=0.0)
                        tracker.set_stage("decoding", f"decoding {int(tracker.done)}/{int(tracker.total)} chunks")
                    continue
                pad_ms = pauses[chunk["id"]]
                audio_start_ms = cumulative_ms
                opus_path = parts / f"{chunk['id']}.opus"
                wav_path = tmp_path / f"seg-{seq:05d}.wav"
                gain_db = await asyncio.to_thread(voice_levels.gain_db, opus_path)
                await _decode_opus_to_wav(opus_path, wav_path, pad_ms, gain_db)
                list_lines.append(_concat_line(wav_path))
                seq += 1

                sidecar = _part_sidecar(opus_path.parent, chunk["id"])
                duration_s = float(sidecar.get("duration_s") or 0.0)
                cumulative_ms += pad_ms + duration_s * 1000.0
                sentence_ids = chunk.get("sentence_ids") or []
                if sentence_ids:
                    timeline_segments.append(TimelineSegment(
                        chunk_id=chunk["id"],
                        sentence_id=sentence_ids[0],
                        sentence_ids=sentence_ids,
                        start_ms=round(audio_start_ms),
                        end_ms=round(cumulative_ms),
                    ))

                if tracker is not None:
                    chunk_duration_s = (pad_ms / 1000.0) + duration_s
                    tracker.advance(1, weight=chunk_duration_s)
                    tracker.set_stage("decoding", f"decoding {int(tracker.done)}/{int(tracker.total)} chunks")
                    if publish is not None:
                        await publish()

            if current_chapter_id is not None:
                chapter_bounds[current_chapter_id]["end"] = cumulative_ms

            # One whose parts were all left out has nothing to go to.
            chapter_bounds = {c: b for c, b in chapter_bounds.items() if b["end"] > b["start"]}

            list_txt = tmp_path / "list.txt"
            list_txt.write_text("\n".join(list_lines) + "\n", encoding="utf-8")

            expected_s = cumulative_ms / 1000.0

            if tracker is not None:
                tracker.set_stage("encoding", "encoding", total=max(expected_s, 0.001), unit="s", weight_unit="audio_s")
                if publish is not None:
                    await publish(force=True)

            async def _on_encode_progress(out_time_s: float) -> None:
                if tracker is None:
                    return
                # Clamp: ffmpeg's own `out_time` can overshoot the expected
                # total by a hair (encoder priming/trailing samples) -- never
                # let the tracker's `done` exceed its `total`.
                capped = min(out_time_s, expected_s)
                delta = capped - tracker.done
                if delta > 0:
                    tracker.advance(delta, weight=delta)
                tracker.set_stage("encoding", f"encoding ({tracker.rate_label or '...'})")
                if publish is not None:
                    await publish()

            on_progress = _on_encode_progress if tracker is not None else None

            if fmt == "m4b":
                chapters_txt = tmp_path / "chapters.txt"
                chapters_txt.write_text(_build_ffmetadata(title, chapter_bounds), encoding="utf-8")
                await _run_ffmpeg_encode(
                    [
                        "-f", "concat", "-safe", "0", "-i", str(list_txt),
                        "-i", str(chapters_txt), "-map_metadata", "1",
                        "-vn", "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-ar", "24000",
                        "-movflags", "+faststart", "-f", "mp4", str(out_path),
                    ],
                    on_progress=on_progress,
                )
            else:
                await _run_ffmpeg_encode(
                    [
                        "-f", "concat", "-safe", "0", "-i", str(list_txt),
                        "-vn", "-c:a", "libmp3lame", "-b:a", "64k", "-ac", "1", "-ar", "24000",
                        "-metadata", f"title={title}",
                        "-metadata", "artist=Kotoba",
                        "-metadata", f"album={title}",
                        "-metadata", "genre=Audiobook",
                        "-id3v2_version", "3",
                        str(out_path),
                    ],
                    on_progress=on_progress,
                )

            if tracker is not None:
                # ffmpeg's LAST `-progress` block isn't guaranteed to land
                # exactly on `expected_s` (see the clamp above) -- force the
                # stage to a clean 100% and publish once more so the final
                # snapshot before "done" doesn't show e.g. 99.4%.
                delta = expected_s - tracker.done
                if delta > 0:
                    tracker.advance(delta, weight=delta)
                if publish is not None:
                    await publish(force=True)
        probed = await _ffprobe_duration(out_path)
        if probed is not None and abs(probed - expected_s) > _DURATION_SANITY_TOLERANCE_S:
            logger.warning(
                "export %s: assembled duration %.2fs vs ffprobe-reported %.2fs (diff %.2fs) for %s",
                job_id, expected_s, probed, abs(probed - expected_s), out_path,
            )
        timeline = ExportTimeline(
            export_id=export_id,
            doc_id=doc_id,
            duration_ms=round(cumulative_ms),
            chapters=[
                TimelineChapter(title=b["title"], start_ms=round(b["start"]), end_ms=round(b["end"]))
                for b in chapter_bounds.values()
            ],
            segments=timeline_segments,
        )
        timeline_path_for(out_path).write_text(timeline.model_dump_json(), encoding="utf-8")
    except BaseException:
        timeline_path_for(out_path).unlink(missing_ok=True)
        # `out_path` is a fresh per-run uuid name, so this never touches a
        # previously completed export; remove any partial output.
        out_path.unlink(missing_ok=True)
        raise

    return out_path, cumulative_ms
