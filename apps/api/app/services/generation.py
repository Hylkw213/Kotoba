"""The explicit generation queue (M11): the one place that owns
`documents.queue_position` (and, alongside it, `documents.background_
synthesis`) -- and the one place `GET /api/generation`'s payload is
assembled.

Before this existed, whole-book background synthesis was a bare boolean
(`documents.background_synthesis`) with no ordering between opted-in
books at all -- the scheduler picked among them by `Scheduler.
_active_order` (most-recently-*touched* first), an implicit, invisible,
racy order (see the generation-queue spec's "What's actually wrong
today"). `queue_position` (schema.sql's comment on the column, and
app/db.py's SCHEMA_VERSION 13 migration) is the explicit, user-controlled
order this module introduces; every function below maintains the
invariant "`background_synthesis = 1` <=> `queue_position IS NOT NULL`" --
no other code in the app writes either column directly.

Callers:
- `app/routers/generation.py` -- (also `POST /queue/batch` and `PUT
  /paused`, "Pause all downloads") the `GET/POST/DELETE /api/generation*`
  HTTP surface (spec section A4), a thin wrapper around the functions
  here plus `refresh_and_publish` for the SSE side effect.
- `app/routers/documents.py::update_document_settings` -- `PATCH
  /api/docs/{id}/settings`'s `background_synthesis` field routes into
  `enqueue_tx`/`dequeue_tx` so that long-standing per-document toggle keeps the
  invariant too, unchanged from the caller's point of view.
- `app/services/scheduler/queue_selection.py::QueueSelector` -- `doc_rank_key` reads
  `queue_position` to rank queued documents against each other (spec
  A3.1); `handle_doc_complete` below is wired (in `app/startup.py`'s
  lifespan) to `Scheduler.add_completion_listener`, firing when a queued
  document's own synthesis finishes on its own (spec A3.4).
  `queue_state` below reads `Scheduler.active_doc_ids()` for the OBSERVED
  (not guessed) `state`/`active_doc_id`/`playing_item` fields -- see that
  method's docstring and `queue_state`'s own for the bug this fixed.

Every mutator wakes the scheduler (`retarget`/`wake_all_engines`) so a
queue change takes effect within one dispatch tick rather than waiting out
`IDLE_POLL_S`, the same way `routers/documents.py::update_document_
settings` already does after any other settings change.
"""

from __future__ import annotations

import datetime
import logging
from pathlib import Path
from typing import Literal

import aiosqlite
from fastapi import FastAPI

from app.config import get_docs_dir
from app.db import Database, Transaction
from app.models import DiskFull, GenerationItem, GenerationState
from app.services import audio_locations, audio_retention, audio_store, disk_space, text_checks, unsettled
from app.services.events import GLOBAL_TOPIC
from app.services.recording_parts import ENGINE_ID as RECORDING

_log = logging.getLogger(__name__)


async def _queued_doc_ids(tx: Transaction) -> list[str]:
    """Every currently-queued doc id, in queue order -- the base list
    every mutator below starts from before recomputing the new order and
    renormalizing. Always read on the mutator's transaction connection,
    inside `Database.transaction()`: the read and the rewrites that follow
    from it are one atomic unit, so two mutators at once (a phone deleting
    many downloads sends their dequeues together) can't let the second
    write a queue_position back onto a book the first had just removed
    (that is how deleted books used to stay queued, 5 of 27 in a stress
    test)."""
    cur = await tx.execute(
        "SELECT id FROM documents WHERE queue_position IS NOT NULL ORDER BY queue_position, rowid"
    )
    return [row["id"] for row in await cur.fetchall()]


async def _renormalize(tx: Transaction, doc_ids_in_order: list[str]) -> None:
    """Rewrites `queue_position` for exactly `doc_ids_in_order` to
    0..n-1, in that order, on the transaction that read the queue it is
    based on. Called at the tail of every mutator below so
    `queue_position` never accumulates gaps large enough to matter --
    `enqueue`'s append-at-the-end would otherwise let repeated
    enqueue/dequeue cycles drift the numbers arbitrarily far apart over a
    long-running app (still correct either way, since only relative order
    matters, but unbounded drift is needless)."""
    for position, doc_id in enumerate(doc_ids_in_order):
        await tx.execute("UPDATE documents SET queue_position = ? WHERE id = ?", (position, doc_id))


async def _set_scope(tx: Transaction, doc_id: str, from_position: bool) -> None:
    """How much of the book preparing covers: from the reading position it
    has now on, or all of it (also when it has no position yet)."""
    await tx.execute(
        "UPDATE documents SET prepare_from_sentence_id = CASE WHEN ? THEN position_sentence_id END WHERE id = ?",
        (int(from_position), doc_id),
    )


async def _still_listened_to(tx: Transaction, doc_id: str) -> bool:
    """A book read by a person, of which the recording isn't cut into parts
    yet: nothing in the queue could make those."""
    cur = await tx.execute(
        "SELECT 1 FROM documents d JOIN recordings r ON r.document_id = d.id "
        "WHERE d.id = ? AND d.engine_id = ? AND r.fitted = 0",
        (doc_id, RECORDING),
    )
    return await cur.fetchone() is not None


async def enqueue_tx(
    tx: Transaction,
    doc_id: str,
    position: int | None = None,
    *,
    from_position: bool | None = None,
    keep_scope: bool = False,
) -> bool:
    """`enqueue`'s writes. The caller wakes the scheduler after the commit.
    `keep_scope`: the book is queued again for the same part of it as before."""
    if await _still_listened_to(tx, doc_id):
        return False
    queued = await _queued_doc_ids(tx)
    added = doc_id not in queued
    if from_position is not None or (added and not keep_scope):
        await _set_scope(tx, doc_id, bool(from_position))
    if not added:
        if position is None:
            return False  # already queued, no explicit reorder requested -- no-op
        queued.remove(doc_id)

    if position is None or position >= len(queued):
        queued.append(doc_id)
    else:
        queued.insert(max(position, 0), doc_id)

    # Queued == per-book audio mode 'full' (ADR 0033).
    await tx.execute(
        "UPDATE documents SET background_synthesis = 1, audio_mode = 'full' WHERE id = ?", (doc_id,)
    )
    await _renormalize(tx, queued)
    return added


async def dequeue_tx(tx: Transaction, doc_id: str, *, keep_mode: bool = False) -> None:
    """`dequeue`'s writes."""
    queued = await _queued_doc_ids(tx)
    if doc_id in queued:
        queued.remove(doc_id)

    await tx.execute(
        "UPDATE documents SET background_synthesis = 0, queue_position = NULL WHERE id = ?", (doc_id,)
    )
    if not keep_mode:
        await tx.execute(
            "UPDATE documents SET audio_mode = 'save', prepared_at = NULL, prepare_from_sentence_id = NULL "
            "WHERE id = ? AND audio_mode = 'full'",
            (doc_id,),
        )
    await _renormalize(tx, queued)


async def _enqueue_many(
    tx: Transaction, doc_ids: list[str], position: int | None = None, from_position: bool | None = None
) -> list[str]:
    """`enqueue_many`'s writes. Returns the ids taken, in the order given."""
    unique = list(dict.fromkeys(doc_ids))
    if not unique:
        return []
    marks = ",".join("?" for _ in unique)
    cur = await tx.execute(
        f"SELECT id FROM documents WHERE id IN ({marks}) AND deleted_at IS NULL AND status = 'ready'",
        unique,
    )
    ok = {row["id"] for row in await cur.fetchall()}
    valid = [d for d in unique if d in ok and not await _still_listened_to(tx, d)]
    if not valid:
        return []

    queued = await _queued_doc_ids(tx)
    queued_set = set(queued)
    if position is None:
        new_order = queued + [d for d in valid if d not in queued_set]
    else:
        valid_set = set(valid)
        rest = [d for d in queued if d not in valid_set]
        at = max(0, min(position, len(rest)))
        new_order = rest[:at] + valid + rest[at:]

    for doc_id in valid:
        if from_position is not None or doc_id not in queued_set:
            await _set_scope(tx, doc_id, bool(from_position))
        await tx.execute(
            "UPDATE documents SET background_synthesis = 1, audio_mode = 'full' WHERE id = ?", (doc_id,)
        )
    await _renormalize(tx, new_order)
    return valid


async def enqueue(
    app: FastAPI, doc_id: str, position: int | None = None, *, from_position: bool | None = None
) -> bool:
    """Turns on background synthesis for `doc_id` and gives it a
    `queue_position`. `position=None` (the default -- "Generate this
    book") appends to the end; `position=0` ("Generate next") puts it
    first, shifting everyone else down one. Idempotent for a doc that's
    already queued and `position=None`: its place is left alone, so
    re-clicking "Download audiobook" on a book already in the queue can't
    silently reorder it. An explicit `position` always moves it there,
    queued or not. Returns True when the doc was not queued before (this
    call added it), False when it only kept or moved its place.

    `from_position=True` prepares only from the current reading position on
    ("From where you are"), False the whole book. None (a client that
    doesn't say) is the whole book too, but leaves a book already in the
    queue as it was asked for."""
    db: Database = app.state.db
    if position == 0:
        position = await _next_place(app, [doc_id])
    async with db.transaction() as tx:
        added = await enqueue_tx(tx, doc_id, position, from_position=from_position)

    if position == 0:
        _first_is(app, [doc_id])
    if added or position is not None or from_position is not None:
        app.state.scheduler.retarget(doc_id)
        # Every part may be there already (made before, or by listening
        # ahead): no part will land then to take the book out of the queue.
        await app.state.scheduler.complete_if_finished(doc_id)
    return added


async def enqueue_many(
    app: FastAPI, doc_ids: list[str], position: int | None = None, *, from_position: bool | None = None
) -> list[str]:
    """Batch `enqueue` ("Download audiobook" on several books at once), in
    ONE transaction and ONE renormalize, then a single scheduler wake.

    Only ids that exist, aren't soft-deleted and are `status = 'ready'` are
    taken; anything else is skipped silently (a stale multi-select must not
    fail the whole batch). Duplicates in `doc_ids` count once, at their
    first occurrence. `position=None` appends the not-yet-queued ids in the
    given order -- already-queued ones keep their place, exactly like
    `enqueue`'s idempotency. `position=0` puts the given ids first, in the
    given order, ahead of the rest of the queue (already-queued ones move).
    Any other `position` inserts the block at that index (clamped), and
    moves already-queued ones like `enqueue` does. `from_position` as in
    `enqueue`, each book from its own position. Returns the ids taken, in
    the order given."""
    db: Database = app.state.db
    if position == 0:
        position = await _next_place(app, doc_ids)
    async with db.transaction() as tx:
        valid = await _enqueue_many(tx, doc_ids, position, from_position)
    if not valid:
        return []

    if position == 0:
        _first_is(app, valid[:1])
    for doc_id in valid:
        app.state.scheduler.retarget(doc_id)
        await app.state.scheduler.complete_if_finished(doc_id)  # see `enqueue`
    app.state.scheduler.wake_all_engines()
    return valid


async def set_paused(app: FastAPI, paused: bool) -> None:
    """"Pause all downloads": persists `settings.downloads_paused` and
    flips the scheduler's cached copy (which also wakes every loop, so a
    resume starts synthesizing within one tick). The queue is untouched."""
    db: Database = app.state.db
    async with db.transaction() as tx:
        await tx.execute("UPDATE settings SET downloads_paused = ? WHERE id = 1", (int(paused),))
    app.state.scheduler.set_downloads_paused(paused)


async def set_audio_mode(app: FastAPI, doc_id: str, mode: str) -> None:
    """Applies a per-book audio mode (ADR 0033): 'full' enqueues (appending,
    a no-op for a book already queued), 'stream'/'save' dequeue it if
    queued and store the mode. Wakes the scheduler either way so the new
    lookahead cap takes effect within one tick. A book whose parts are all
    made already (listened through, or read ahead) completes at once: no
    part will land to fire completion, so it would sit in the queue."""
    db: Database = app.state.db
    if mode == "full":
        await enqueue(app, doc_id)
        await app.state.scheduler.complete_if_finished(doc_id)
    else:
        # Dequeue and mode change are one transaction: a failed mode
        # update leaves the book exactly where it was, still queued.
        async with db.transaction() as tx:
            await dequeue_tx(tx, doc_id)
            await tx.execute("UPDATE documents SET audio_mode = ? WHERE id = ?", (mode, doc_id))
        app.state.scheduler.retarget(doc_id)
    app.state.scheduler.wake_all_engines()


async def dequeue(app: FastAPI, doc_id: str, *, keep_mode: bool = False) -> None:
    """Turns off background synthesis for `doc_id`, clears its
    `queue_position`, and renormalizes everyone behind it. A no-op write
    (still commits, harmlessly) if `doc_id` wasn't queued to begin with --
    callers (the HTTP router, and `handle_doc_complete` below) don't need
    to check first. A user-driven dequeue drops the book's audio mode from
    'full' back to 'save' (ADR 0033); `keep_mode=True` (a book that
    finished generating on its own) leaves it 'full'."""
    db: Database = app.state.db
    async with db.transaction() as tx:
        await dequeue_tx(tx, doc_id, keep_mode=keep_mode)


async def reorder(app: FastAPI, doc_ids: list[str]) -> None:
    """Full reorder, from the panel's up/down controls: `doc_ids` entries
    that aren't currently queued are ignored (reordering never queues a
    document as a side effect); currently-queued ids missing from
    `doc_ids` keep their existing relative order, appended after every id
    that *was* named -- so a client reordering a slightly-stale snapshot
    of the queue can't accidentally drop a book that got queued elsewhere
    a moment ago."""
    db: Database = app.state.db
    async with db.transaction() as tx:
        currently_queued = await _queued_doc_ids(tx)
        currently_queued_set = set(currently_queued)

        named = [d for d in doc_ids if d in currently_queued_set]
        named_set = set(named)
        unnamed = [d for d in currently_queued if d not in named_set]

        await _renormalize(tx, named + unnamed)
    _first_is(app, (named + unnamed)[:1])
    app.state.scheduler.wake_all_engines()


async def _next_place(app: FastAPI, doc_ids: list[str]) -> int:
    """Where "Prepare next" (position 0) puts books: right after the one being
    prepared, which it doesn't interrupt ("Prepare now" does). At the top when
    nothing is, or when that one goes first because it is listened to, from
    further down the queue."""
    scheduler = app.state.scheduler
    queue = scheduler._queue
    async with app.state.db.transaction() as tx:
        rest = [d for d in await _queued_doc_ids(tx) if d not in doc_ids]
    # Never before a "Prepare now", also while that waits: for a pause, say.
    first = int(bool(rest) and rest[0] == scheduler.forced_doc_id)
    book = await queue.current_book()
    if book is None or book["id"] not in rest or book["id"] not in scheduler.active_doc_ids():
        return first
    at = rest.index(book["id"])
    listened = await queue.listened_book()
    return first if at > 0 and listened is not None and listened["id"] == book["id"] else at + 1


def _first_is(app: FastAPI, first: list[str]) -> None:
    """Another book was put at the top of the queue: that takes back an
    earlier "Prepare now"."""
    forced = app.state.scheduler.forced_doc_id
    if forced is not None and first and first[0] != forced:
        app.state.scheduler.prepare_now(None)


async def prepare_now(app: FastAPI, doc_id: str) -> None:
    """"Prepare now": to the top of the queue, and before a book that is being
    listened to (`Scheduler.prepare_now`). Only a book in the queue: the page
    can be behind, and one that just finished must not be made again."""
    async with app.state.db.transaction() as tx:
        queued = await _queued_doc_ids(tx)
        if doc_id not in queued:
            return
        await _renormalize(tx, [doc_id, *(d for d in queued if d != doc_id)])
    app.state.scheduler.prepare_now(doc_id)
    app.state.scheduler.retarget(doc_id)


async def _generation_item(
    db: Database,
    row: aiosqlite.Row,
    position: int,
    state: Literal["generating", "queued", "failed"],
    rate: float | None,
    voice_down: bool,
) -> GenerationItem:
    """Shared per-doc row builder for both `items` entries and
    `playing_item` below -- counts always come from `audio_store.
    synthesis_summary` (exactly what `GET /docs/{id}/synthesis` uses, so
    the panel's numbers and a library card's bar can never disagree, see
    `routers/audio.py::get_synthesis_progress`), but only over the part of
    the book that was asked for (`prepare_from_sentence_id`)."""
    summary = await audio_store.synthesis_summary(
        db, row["id"], row["engine_id"], row["voice_id"], from_sentence_id=row["prepare_from_sentence_id"]
    )
    counts = summary["counts"]
    total = summary["total"]
    ready = counts["ready"] + counts["degraded"]
    # Same "a doc with no chunks is 100%" rule as get_synthesis_progress.
    fraction = 1.0 if total == 0 else ready / total
    remaining = max(total - ready, 0)
    # Nothing pending or synthesizing, but some parts failed: stuck for good
    # (until the user retries), so don't hold the queue.
    if counts["failed"] > 0 and remaining == counts["failed"]:
        state = "failed"
    return GenerationItem(
        doc_id=row["id"],
        title=row["title"],
        position=position,
        state=state,
        engine_id=row["engine_id"],
        voice_id=row["voice_id"],
        total=total,
        ready=ready,
        failed=counts["failed"],
        fraction=fraction,
        remaining=remaining,
        eta_s=(remaining / rate) if rate else None,
        waits_for_voice=voice_down and state != "failed",
    )


async def queue_state(app: FastAPI) -> GenerationState:
    """Builds the `GET /api/generation` payload -- gpu/vram state from
    `EngineManager`, throughput from `Scheduler.recent_chunk_rate`, and
    per-item counts from `audio_store.synthesis_summary` (see
    `_generation_item` above). Called fresh on every read and by every
    mutator's `refresh_and_publish` below -- the queue is small enough
    (a handful of documents) that recomputing it in full is cheap.

    `state`/`active_doc_id`/`playing_item` all come from `Scheduler.
    active_doc_ids()` -- OBSERVED ground truth (what `_reserved` actually
    holds, plus a short anti-flicker grace window), not a guess. The
    original version of this function guessed instead (`playing_doc_id if
    playing_doc_id in queued_ids else rows[0]`), which was wrong in three
    real, user-visible ways: (1) a playing-but-UNQUEUED doc is genuinely
    occupying the engine, but the guess fell back to the queue's front --
    making zero progress -- and labelled THAT "generating"; (2) while
    paused/under vram_pressure nothing is dispatched at all, yet the guess
    still labelled queue position 0 "generating"; (3) a queued doc NOT at
    position 0 that outranks the queue because it's playing was invisible
    as "the" active one. `active_doc_ids()` fixes all three by construction
    (see its own docstring) -- this function just reads it."""
    db: Database = app.state.db
    engines = app.state.engines
    scheduler = app.state.scheduler

    cur = await db.execute(
        "SELECT id, title, engine_id, voice_id, prepare_from_sentence_id FROM documents "
        "WHERE queue_position IS NOT NULL AND deleted_at IS NULL ORDER BY queue_position, rowid"
    )
    rows = await cur.fetchall()
    queued_ids = {row["id"] for row in rows}

    active_ids = scheduler.active_doc_ids()
    playing_doc_id = scheduler.playing_doc_id()
    rate = scheduler.recent_chunk_rate()
    downloads_paused = scheduler.downloads_paused

    def voice_down(engine_id: str) -> bool:
        return (engines.get_cached(engine_id) or {}).get("availability") == "unreachable"

    # One book at a time (ADR 36): the one asked for with "Prepare now", else
    # the one listened to, else the first in the queue. The last parts of the
    # book it took over from can still be under way; that one reads "queued"
    # again at once. While downloads are paused
    # only the playing doc may read "generating" (it is still synthesized for
    # live playback); a queued book never does, grace window or not.
    active_queued = [
        row["id"] for row in rows if row["id"] in active_ids and (not downloads_paused or row["id"] == playing_doc_id)
    ]
    listened = await scheduler._queue.listened_book()
    forced = await scheduler._queue.forced_book()
    if forced is not None:
        # Not the listener's book while its buffer is topped up. Unless
        # nothing can be made for the other one now.
        waits = voice_down(forced["engine_id"]) or engines.books_wait(forced["engine_id"])
        between = playing_doc_id in active_queued and not waits
        generating_id = forced["id"] if forced["id"] in active_queued or between else None
    elif listened is not None and listened["id"] in active_queued:
        generating_id = listened["id"]
    else:
        generating_id = playing_doc_id if playing_doc_id in active_queued else next(iter(active_queued), None)

    items: list[GenerationItem] = []
    remaining_total = 0
    for position, row in enumerate(rows):
        state = "generating" if row["id"] == generating_id else "queued"
        item = await _generation_item(db, row, position, state, rate, voice_down(row["engine_id"]))
        if item.state != "failed":
            remaining_total += item.remaining
        items.append(item)

    # `playing_item`: the playing doc's own row, built ONLY when it's
    # genuinely occupying an engine (`active_ids`, not merely
    # `playing_doc_id`) and has no `queue_position` of its own -- a doc
    # that's BOTH playing and queued already got its `items` entry marked
    # "generating" above (when it's actually active), so a second
    # representation here would just be a duplicate of the same book. See
    # `GenerationState.playing_item`'s docstring for why this is a
    # dedicated field rather than an out-of-band entry in `items` (which
    # must stay exactly "the queue", `items[i].position == i`, always).
    # Deliberately NOT folded into `remaining_total`/`eta_s` below -- those
    # describe the QUEUE ("N books · M chunks left"), and this doc isn't
    # one of the N books; the panel's `GlobalStateLine` already says the
    # playing book jumps ahead of the queue via `playing_doc_id`.
    playing_item: GenerationItem | None = None
    if playing_doc_id is not None and playing_doc_id not in queued_ids and playing_doc_id in active_ids:
        cur = await db.execute(
            "SELECT id, title, engine_id, voice_id, prepare_from_sentence_id FROM documents "
            "WHERE id = ? AND deleted_at IS NULL",
            (playing_doc_id,),
        )
        prow = await cur.fetchone()
        if prow is not None:
            # position=-1: meaningless sentinel, this doc isn't in the
            # queue at all -- see GenerationItem.position's docstring.
            playing_item = await _generation_item(db, prow, -1, "generating", rate, voice_down(prow["engine_id"]))

    # `active_doc_id`: single primary for a caller that doesn't walk
    # `items`/`playing_item` itself (see GenerationState's docstring) --
    # the playing doc when it's genuinely active (playing always outranks
    # the queue, `Scheduler._doc_rank_key`), else the lowest-position
    # queued item that's active, else None when nothing is being
    # synthesized right now at all.
    if playing_doc_id is not None and playing_doc_id in active_ids and (forced is None or generating_id is None):
        active_doc_id: str | None = playing_doc_id
    else:
        active_doc_id = next((item.doc_id for item in items if item.state == "generating"), None)

    return GenerationState(
        paused=await scheduler.held(),
        vram_pressure=engines.vram_pressure,
        downloads_paused=downloads_paused,
        disk_full=_cannot_save(playing_doc_id, [item.doc_id for item in items]),
        active_doc_id=active_doc_id,
        playing_doc_id=playing_doc_id,
        listened_doc_id=listened["id"] if listened is not None else None,
        can_prepare_now=listened is None or not scheduler._queue.one_at_a_time(listened),
        items=items,
        playing_item=playing_item,
        rate_chunks_per_s=rate,
        remaining_total=remaining_total,
        eta_s=(remaining_total / rate) if rate else None,
    )


def _cannot_save(playing: str | None, queued: list[str]) -> DiskFull | None:
    """Why books wait: their drive isn't connected, or it is full. With other
    drives that is said of those books only."""
    books = [*([playing] if playing is not None else []), *(d for d in queued if d != playing)]
    reasons = {
        d: audio_locations.describe_away(get_docs_dir() / d) for d in books if audio_locations.away(d)
    }
    problems = disk_space.problems()
    everything = problems.pop(None, None)
    if everything is not None and playing not in reasons and not (queued and all(d in reasons for d in queued)):
        return everything  # else the drive first
    on_full: dict[str, DiskFull] = {}
    if problems:
        for d in books:
            full = problems.get(audio_locations.next_location(get_docs_dir() / d))
            if d not in reasons and full is not None:
                on_full[d], reasons[d] = full, full.message
    first = next((d for d in books if d in reasons), None)
    if first is None:
        return None
    if first in on_full:
        return on_full[first].model_copy(update={"away": reasons})
    return DiskFull(kind="not_writable", message=reasons[first], away=reasons)


async def refresh_and_publish(app: FastAPI) -> GenerationState:
    """Rebuilds `GenerationState` fresh and publishes it as `generation.
    queue` on the global SSE topic (like `engine.status`, see
    `services/events.py::GLOBAL_TOPIC`) -- the shared tail of every
    mutating HTTP endpoint in `routers/generation.py`, and of
    `handle_doc_complete` below, which has no `Request` to hand a router
    function. Deliberately NOT published per finished chunk (see A3.4/A4
    in the spec) -- the panel polls for the moving numbers; this event is
    only for "the queue itself changed"."""
    state = await queue_state(app)
    await app.state.bus.publish(GLOBAL_TOPIC, "generation.queue", state.model_dump())
    return state


def _left_unchecked(doc_id: str) -> Path:
    """There while a book has left the queue without being called prepared,
    because it wasn't sure that all of it has today's text."""
    return get_docs_dir() / doc_id / ".left-unchecked"


async def handle_doc_complete(app: FastAPI, doc_id: str) -> None:
    """Wired to `Scheduler.add_completion_listener` in `app/startup.py`'s
    lifespan: fires when `doc_id`'s own (engine, voice, speed) has no
    non-ready chunk left (see `scheduler/job_runner.py::JobRunner.run_job`'s completion
    check). Dequeues it and publishes the fresh state so the panel drops
    it from the queue immediately rather than waiting out its 3s poll --
    a book that finishes generating leaves the queue on its own; the
    panel then shows it as done via `audio_store.synthesis_summary`
    (through the normal library-card/reader progress bar), not via this
    queue at all."""
    db: Database = app.state.db
    # Dequeue and the prepared_at stamp are one transaction: a failed
    # stamp leaves the book queued, so it completes again next time.
    async with db.transaction() as tx:
        # Once more, now that nothing else can write: another voice, or more
        # of the book, can have been asked for since it was found complete.
        if not await app.state.scheduler.queued_and_finished(doc_id):
            return
        # Without the check of its text it can miss parts: it doesn't wait for
        # that for ever, but isn't called prepared and loses no audio. Nor when
        # rows of an older text can still say `ready`.
        sure = not text_checks.unsure(doc_id) and not unsettled.marker(get_docs_dir() / doc_id).exists()
        if not sure:
            try:
                _left_unchecked(doc_id).touch()
            except OSError:  # a full disk, say: then no later start finishes it
                _log.warning("couldn't note that document %s wasn't checked", doc_id, exc_info=True)
        await dequeue_tx(tx, doc_id, keep_mode=True)
        await tx.execute(
            "UPDATE documents SET prepared_at = ? WHERE id = ?",
            (datetime.datetime.now(datetime.timezone.utc).isoformat() if sure else None, doc_id),
        )
    if sure:
        _left_unchecked(doc_id).unlink(missing_ok=True)
        # A re-download in a new voice (`revoice`) is done: drop the old one.
        await audio_retention.prune_other_voices(app, doc_id)
    await refresh_and_publish(app)


async def requeue_unchecked(app: FastAPI) -> list[str]:
    """Books that left the queue without being called prepared, because the
    check of their text had failed (`handle_doc_complete`), and that did pass
    it now: they go back in the queue for the same part. One that is complete
    leaves it again at once, as prepared; of the others the parts that changed
    are made, as they would have been. `_left_unchecked` says which these are:
    another book can be 'full' and neither queued nor prepared too, like one
    that was in the trash in a backup without audio. Returns them."""
    back: list[str] = []
    async with app.state.db.transaction() as tx:
        cur = await tx.execute(
            "SELECT id FROM documents WHERE audio_mode = 'full' AND background_synthesis = 0 AND queue_position IS NULL "
            "AND prepared_at IS NULL AND status = 'ready' AND deleted_at IS NULL ORDER BY rowid"
        )
        for row in await cur.fetchall():
            if (
                _left_unchecked(row["id"]).exists()
                and not text_checks.unsure(row["id"])
                and not unsettled.marker(get_docs_dir() / row["id"]).exists()
            ):
                await enqueue_tx(tx, row["id"], keep_scope=True)
                back.append(row["id"])
    for doc_id in back:
        app.state.scheduler.retarget(doc_id)
    if back:
        await refresh_and_publish(app)
    return back


async def revoice(app: FastAPI, doc_id: str) -> None:
    """A downloaded book (`audio_mode = 'full'`) got a new engine/voice
    (`PATCH .../settings`): download it again in that voice. It goes back
    in the queue (keeping its place if it was still there) and stops
    counting as prepared. The previous voice's audio stays, so switching
    back is instant, until the new voice is complete: `handle_doc_complete`
    then deletes it (`audio_retention.prune_other_voices`). If the new voice
    is already complete (switched back), that happens right away."""
    db: Database = app.state.db
    async with db.transaction() as tx:
        added = await revoice_tx(tx, doc_id)
    await after_revoice(app, doc_id, added)


async def revoice_tx(tx: Transaction, doc_id: str) -> bool:
    """`revoice`'s writes; call `after_revoice` once they are committed."""
    await tx.execute("UPDATE documents SET prepared_at = NULL WHERE id = ?", (doc_id,))
    return await enqueue_tx(tx, doc_id, keep_scope=True)


async def after_revoice(app: FastAPI, doc_id: str, added: bool) -> None:
    if added:
        app.state.scheduler.retarget(doc_id)
    if not await app.state.scheduler.complete_if_finished(doc_id):
        await refresh_and_publish(app)
    app.state.scheduler.wake_all_engines()


async def retry_failed(app: FastAPI, doc_id: str) -> int:
    """Resets every `failed` chunk of `doc_id` (any engine/voice/speed) to
    `pending` with zero attempts so the scheduler picks them up again, then
    wakes it. Returns how many chunks were reset. The "Retry" button on the
    Queue page."""
    db: Database = app.state.db
    async with db.transaction() as tx:
        cur = await tx.execute(
            "SELECT chunk_id FROM chunk_audio WHERE doc_id = ? AND status = 'failed'", (doc_id,)
        )
        chunk_ids = [row["chunk_id"] for row in await cur.fetchall()]
        await tx.execute(
            "UPDATE chunk_audio SET status = 'pending', attempts = 0, error = NULL "
            "WHERE doc_id = ? AND status = 'failed'",
            (doc_id,),
        )
    for chunk_id in chunk_ids:
        app.state.scheduler.forget_chunk(doc_id, chunk_id)
    if chunk_ids:
        app.state.scheduler.retarget(doc_id)
        app.state.scheduler.wake_all_engines()
    return len(chunk_ids)


async def remove_download(app: FastAPI, doc_id: str) -> None:
    """User-initiated removal of a download: dequeues the doc if queued and
    drops its audio mode 'full' -> 'save' (so the scheduler doesn't just
    re-synthesize it), and publishes the new queue state. Callers do the
    playing/exporting checks first."""
    await dequeue(app, doc_id)
    app.state.scheduler.retarget(doc_id)
    await refresh_and_publish(app)
