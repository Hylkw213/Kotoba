"""Per-instance dispatch: one loop per engine-pool instance, document
claiming, dispatch backoff and wake events. See the package docstring for
the reserved / background role split.

`InstanceDispatcher` operates on state owned by the `Scheduler` (`_tasks`,
`_background_tasks`, `_wake`, `_reserved`, `_claimed_docs`, the backoff
maps), all keyed by instance id. It calls back through the scheduler for
`_next_job`, `_claim_next_document`, `_run_job` and the re-arm sweep.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from app.config import card_later_engines
from app.services import disk_space
from app.services import scheduler as tunables  # tunables are read at call time

if TYPE_CHECKING:
    from app.services.scheduler.core import Scheduler

logger = logging.getLogger(__name__)


async def _wait_for_wake(wake: asyncio.Event, timeout: float) -> None:
    """Clears `wake`, then sleeps until it is set or `timeout` passes."""
    wake.clear()
    try:
        await asyncio.wait_for(wake.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass


class RepeatLog:
    """Logs a job that failed: the first time with its traceback, then the
    same failure at most once every `every_s`, as one line with a count
    (#244: a failure that repeats hundreds of times a second used to log a
    traceback each time, about 1 MB a second)."""

    def __init__(self, every_s: float = 60.0) -> None:
        self.every_s = every_s
        self._seen: dict[str, tuple[float, int]] = {}  # key -> (last logged, repeats since)

    def failed(self, exc: BaseException, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        key = f"{type(exc).__name__}: {exc}"[:300]
        last = self._seen.get(key)
        if last is None:
            logger.error("scheduler job failed", exc_info=exc)
            self._seen[key] = (now, 0)
        elif now - last[0] >= self.every_s:
            logger.warning(
                "scheduler job failed %d more times in the last %.0f s: %s", last[1] + 1, now - last[0], key
            )
            self._seen[key] = (now, 0)
        else:
            self._seen[key] = (last[0], last[1] + 1)
        if len(self._seen) > 100:  # many different failures: forget the oldest
            self._seen.pop(next(iter(self._seen)))


class InstanceDispatcher:
    def __init__(self, sched: Scheduler) -> None:
        self._s = sched
        self.repeat_log = RepeatLog()

    # -- tasks, pool shape, wake events --------------------------------------

    def ensure_engine_task(self, engine_id: str) -> None:
        """Ensures the RESERVED instance's task exists (keyed by the bare
        engine id in `_tasks`) and, for a pool-backed engine, one background
        task per additional replica in `configs[engine_id].replica_urls`
        (keyed by instance id in `_background_tasks`). Pool membership is
        static config; which instances are currently usable is each loop's
        own business (backoff + claim release)."""
        s = self._s
        if s._stopping or engine_id in card_later_engines():
            return  # its parts wait for the next start, which has the graphics card
        task = s._tasks.get(engine_id)
        if task is None or task.done():
            s._wake.setdefault(engine_id, asyncio.Event())
            s._reserved.setdefault(engine_id, set())
            s._tasks[engine_id] = asyncio.create_task(s._instance_loop(engine_id, engine_id))

        cfg = s.engines.configs.get(engine_id)
        if cfg is None:
            return
        for inst in s.engines._pool(cfg)[1:]:
            instance_id = inst.instance_id
            bg_task = s._background_tasks.get(instance_id)
            if bg_task is None or bg_task.done():
                s._wake.setdefault(instance_id, asyncio.Event())
                s._reserved.setdefault(instance_id, set())
                s._background_tasks[instance_id] = asyncio.create_task(
                    s._instance_loop(engine_id, instance_id)
                )

    def instance_ids_for_engine(self, engine_id: str) -> list[str]:
        """Every instance id in `engine_id`'s pool (itself for replica 0,
        `f"{engine_id}#i"` per `replica_urls` entry). Reads the static
        config, not `list_instances()` (which does a live status refresh)."""
        cfg = self._s.engines.configs.get(engine_id)
        if cfg is None:
            return [engine_id]
        return [inst.instance_id for inst in self._s.engines._pool(cfg)]

    def pool_size(self, engine_id: str) -> int:
        """The current number of pool members (config, not a live
        availability count; it changes at runtime when the desktop scales
        the engine pool). Falls back to 1 for an unknown engine."""
        cfg = self._s.engines.configs.get(engine_id)
        return len(self._s.engines._pool(cfg)) if cfg is not None else 1

    def wake_instance(self, instance_id: str) -> None:
        ev = self._s._wake.get(instance_id)
        if ev is not None:
            ev.set()

    def wake_engine(self, engine_id: str) -> None:
        """Wakes every instance loop of `engine_id`. The reserved instance
        is the one priority/position work must interrupt promptly; waking
        the background instances is a cheap no-op when they have nothing
        new, and matters for a pause/resume (they must release or start
        claiming without waiting out `IDLE_POLL_S`)."""
        for instance_id in self.instance_ids_for_engine(engine_id):
            self.wake_instance(instance_id)

    def wake_siblings(self, instance_id: str) -> None:
        """Wakes every other instance loop of `instance_id`'s engine."""
        engine_id = instance_id.split("#", 1)[0]
        for other in self.instance_ids_for_engine(engine_id):
            if other != instance_id:
                self.wake_instance(other)

    def wake_all(self) -> None:
        """Wakes every existing instance loop task, for every engine."""
        for instance_id in list(self._s._wake.keys()):
            self.wake_instance(instance_id)

    def concurrency(self, engine_id: str, instance_id: str) -> int:
        """How many parts `instance_id` gets at once. Several keep a GPU
        busy; on a CPU they compete with the one the listener is waiting
        for, so it gets one at a time while a book is playing. Read before
        every dispatch: playing, and the device, change at runtime."""
        if self._s.playing_doc_id() is not None and self._s.engines.instance_on_cpu(instance_id):
            return 1
        return tunables.ENGINE_CONCURRENCY.get(engine_id, tunables.DEFAULT_CONCURRENCY)

    # -- claiming ---------------------------------------------------------------

    def release_claim(self, doc_id: str, instance_id: str) -> None:
        """Drops `instance_id` from `doc_id`'s claimants. Guarded on the
        instance actually being one, so a stale or duplicate release never
        touches another instance's claim; the entry goes when its last
        claimant leaves."""
        s = self._s
        owners = s._claimed_docs.get(doc_id)
        if owners is None or instance_id not in owners:
            return
        owners.discard(instance_id)
        if not owners:
            del s._claimed_docs[doc_id]

    async def claim_next_document(self, engine_id: str, instance_id: str) -> str | None:
        """Assigns `instance_id` to the top-ranked queued document
        (`background_synthesis=1`): the one being listened to first
        (`QueueSelector.listened_book`), else in `doc_rank_key` order the
        ones not playing (a playing stream/save book belongs to the reserved
        instance's priority/position handling), WHETHER OR NOT other instances already work on
        it: the pool prepares one book at a time with every engine on it,
        which is what gets a single book done fastest (one Kokoro process
        at batch 1 leaves most of the GPU idle; ADR 36). Different instances
        never dispatch the same chunk: `QueueSelector.first_eligible` skips
        every instance's in-flight keys. Books whose remaining parts have
        all failed are passed over. Returns `None`, leaving the instance
        idle, when there is nothing queued."""
        s = self._s
        listened = await s._queue.listened_book()
        if listened is not None:
            doc_id = listened["id"]
            if listened["engine_id"] != engine_id or doc_id in s._deleted_docs:
                return None  # the other books wait for it
            s._claimed_docs.setdefault(doc_id, set()).add(instance_id)
            logger.debug("instance %r claimed %r, which is listened to", instance_id, doc_id)
            return doc_id
        docs = await s._queue.docs_for_engine(engine_id)
        queued = [d for d in docs if d["background_synthesis"] and not s.is_playing(d["id"])]
        queued.sort(key=s._queue.doc_rank_key)
        # A book whose only remaining parts have failed has nothing to offer;
        # claiming it would keep it ahead of the next book forever.
        for doc in queued:
            if await s._queue.is_stuck(doc):
                continue
            doc_id = doc["id"]
            if s.is_playing(doc_id) or doc_id in s._deleted_docs:
                continue  # changed during the await above
            s._claimed_docs.setdefault(doc_id, set()).add(instance_id)
            logger.debug("instance %r claimed queued document %r", instance_id, doc_id)
            return doc_id
        return None

    # -- backoff ------------------------------------------------------------------

    def note_engine_unreachable(self, instance_id: str) -> None:
        """Advances `instance_id`'s dispatch backoff (capped exponential,
        `ENGINE_BACKOFF_BASE_S` doubling up to `ENGINE_BACKOFF_CAP_S`) so the
        loop stops hammering a down, erroring or VRAM-evicted replica. Keyed
        by instance: one replica backing off never blocks a sibling. Cleared
        by `reset_failed_for_engine` when the engine reads reachable again."""
        s = self._s
        prev_delay = s._engine_backoff_delay.get(instance_id)
        delay = min(prev_delay * 2, tunables.ENGINE_BACKOFF_CAP_S) if prev_delay else tunables.ENGINE_BACKOFF_BASE_S
        s._engine_backoff_delay[instance_id] = delay
        s._engine_backoff_until[instance_id] = time.monotonic() + delay
        logger.warning(
            "instance %r unreachable/erroring; backing off its synthesis queue for %.1fs", instance_id, delay
        )

    def note_storage_failure(self) -> None:
        """A part's audio couldn't be saved (full or read-only disk, #243):
        every instance waits `STORAGE_RETRY_S` before dispatching again. Not
        the engine's fault, so its backoff is left alone; and a fixed wait,
        so preparing goes on soon after space is freed."""
        s = self._s
        s._storage_wait_until = time.monotonic() + tunables.STORAGE_RETRY_S

    async def job_escaped(self, exc: BaseException) -> None:
        """A job raised past its own handlers: most often because even
        recording its failure failed, e.g. a read-only database (#244).
        Without a wait the part was dispatched again at once, hundreds of
        times a second. Every instance waits `STORAGE_RETRY_S`, the failure is
        told to the user if it is a storage one, and it is logged once
        (`RepeatLog`)."""
        self.note_storage_failure()
        self.repeat_log.failed(exc)
        await disk_space.report_storage_error(exc)

    def hold_remaining(self, instance_id: str) -> float:
        """Seconds before `instance_id` may dispatch again: its own backoff,
        or the wait after a failed save, whichever ends later."""
        s = self._s
        until = max(s._engine_backoff_until.get(instance_id, 0.0), s._storage_wait_until)
        return until - time.monotonic()

    # -- the loop -----------------------------------------------------------------

    def _start_job(self, instance_id: str, job: dict, reserved: set[tuple]) -> asyncio.Task:
        s = self._s
        key = job["key"]
        reserved.add(key)
        task = asyncio.create_task(s._run_job(instance_id, job, reserved))
        s._job_tasks[key] = task

        def finished(_task: asyncio.Task) -> None:
            if s._job_tasks.get(key) is not task:
                return  # the same part was already dispatched again
            del s._job_tasks[key]
            s._outdated_jobs.discard(key)
            # `run_job` does this itself, unless it was cancelled before it
            # ever ran.
            reserved.discard(key)

        task.add_done_callback(finished)
        return task

    async def run(self, engine_id: str, instance_id: str) -> None:
        """One dispatch loop per pool instance. `instance_id == engine_id` is
        the reserved instance (replica 0); that is the only thing
        distinguishing the roles, everything else is shared machinery.

        An instance that backs off (unreachable, or a VRAM-governor eviction
        surfacing as a failed acquire/synthesize) releases its claim
        IMMEDIATELY, before waiting out the backoff, so the document goes to
        a live instance (or back to the reserved instance's own fallback)
        instead of sitting frozen behind a dead replica's timer."""
        s = self._s
        is_reserved = instance_id == engine_id
        wake = s._wake[instance_id]
        reserved = s._reserved[instance_id]
        inflight: set[asyncio.Task] = set()
        # The document this instance owns via `_claimed_docs`. Background
        # instances always claim; the reserved instance only when
        # `pool_size > 1` and it falls back to background work. In a pool of
        # 1 it never claims: the whole-queue path covers every queued doc.
        assigned_doc_id: str | None = None

        def release() -> None:
            nonlocal assigned_doc_id
            if assigned_doc_id is not None:
                s._release_claim(assigned_doc_id, instance_id)
                assigned_doc_id = None

        def dispatch_gated() -> bool:
            # Same gate as `QueueSelector.next_job`'s top: no work while
            # the graphics card is full.
            return s.engines.books_wait(instance_id)

        try:
            while not s._stopping:
                # While backed off, dispatch nothing new to this instance;
                # wait out the delay (or an early wake, e.g. recovery
                # clearing it). In-flight jobs are still awaited below.
                backoff_remaining = self.hold_remaining(instance_id)
                if backoff_remaining > 0 and not inflight:
                    release()
                    await _wait_for_wake(wake, min(tunables.IDLE_POLL_S, backoff_remaining))
                    continue

                if not is_reserved:
                    # A background instance does no work under VRAM pressure.
                    if dispatch_gated():
                        release()
                        await _wait_for_wake(wake, tunables.IDLE_POLL_S)
                        continue
                    if assigned_doc_id is not None and not await s._queue.may_claim(assigned_doc_id):
                        # Another book goes first now: the user moved it to
                        # the top of the queue or started listening to it. Or
                        # this one is listened to and only gets a buffer,
                        # which the reserved instance fills.
                        release()
                    if assigned_doc_id is None:
                        assigned_doc_id = await s._claim_next_document(engine_id, instance_id)
                elif assigned_doc_id is not None:
                    # The reserved instance's own claimed fallback: hand back
                    # a doc it may no longer work on (as above), and release on a
                    # pressure change rather than hold a claim that
                    # dispatch refuses to touch anyway.
                    # (A pool that shrank back to 1 never claims: hand the
                    # claim back so the whole-queue path sees the doc.)
                    if (
                        self.pool_size(engine_id) <= 1
                        or dispatch_gated()
                        or not await s._queue.may_claim(assigned_doc_id)
                    ):
                        release()

                while (
                    len(inflight) < self.concurrency(engine_id, instance_id)
                    and self.hold_remaining(instance_id) <= 0
                ):
                    if is_reserved:
                        # Priority + position first, always. In a pool of 1,
                        # `priority_position_only=False` gives the plain
                        # whole-queue single-stream algorithm. In a larger
                        # pool the reserved instance's background help goes
                        # through the same claim protocol as every other
                        # instance, so it never dispatches a chunk a
                        # background instance is already draining.
                        job = await s._next_job(
                            instance_id, reserved, priority_position_only=self.pool_size(engine_id) > 1
                        )
                        # Don't spend a `_claim_next_document` round trip (or
                        # hold a claim) while it could never dispatch.
                        if job is None and self.pool_size(engine_id) > 1 and not dispatch_gated():
                            if assigned_doc_id is None:
                                assigned_doc_id = await s._claim_next_document(engine_id, instance_id)
                            if assigned_doc_id is not None:
                                # Re-check on EVERY slot: this inner loop can
                                # dispatch up to `concurrency` chunks without
                                # returning to the checks above, while the
                                # user starts listening mid-batch.
                                if not await s._queue.may_claim(assigned_doc_id):
                                    release()
                                else:
                                    job = await s._next_job(
                                        instance_id, reserved, assigned_doc_id=assigned_doc_id
                                    )
                    else:
                        if assigned_doc_id is None:
                            break  # nothing claimed -- nothing to dispatch this tick
                        if not await s._queue.may_claim(assigned_doc_id):
                            # Same mid-batch hand-back as above. `break`:
                            # only the outer loop advances the claim, so
                            # nothing more can be dispatched this batch.
                            release()
                            break
                        job = await s._next_job(instance_id, reserved, assigned_doc_id=assigned_doc_id)
                    if job is None:
                        break
                    inflight.add(self._start_job(instance_id, job, reserved))

                if assigned_doc_id is not None and not await s._queue.may_claim(assigned_doc_id):
                    # Same hand-back once more: a book that starts playing
                    # also lowers `concurrency` on a CPU, which ends the loop
                    # above before its own check.
                    release()

                if not inflight:
                    if assigned_doc_id is not None:
                        # Nothing left to dispatch for the claimed doc and
                        # nothing in flight for it: it is done, or stuck on a
                        # permanently failed chunk that `next_job` will never
                        # re-offer. Release so the slot frees up. The wait
                        # matters: a stuck doc (still queued, so no completion
                        # listener fires) stays the top-ranked candidate and
                        # would otherwise be re-claimed and re-released on
                        # every event-loop tick, hammering the DB.
                        drained = assigned_doc_id
                        release()
                        # Or its rows disagree with the files on disk (a
                        # `pending` row whose audio landed): repair them so
                        # it completes instead of blocking the queue.
                        if await s.heal_drained_claim(drained):
                            continue
                        await _wait_for_wake(wake, tunables.IDLE_POLL_S)
                        continue
                    if (
                        is_reserved and self.pool_size(engine_id) <= 1 and not dispatch_gated()
                        and await s.heal_queued(engine_id)
                    ):
                        # The same repair for the only instance, which never
                        # claims a book.
                        continue
                    if is_reserved and await s._maybe_rearm_transient_failures(engine_id):
                        # Something just returned to `pending`: dispatch
                        # immediately. Only the reserved instance sweeps,
                        # since the rows are keyed by engine id, not instance.
                        continue
                    await _wait_for_wake(wake, tunables.IDLE_POLL_S)
                    continue

                done, pending = await asyncio.wait(
                    inflight, timeout=tunables.IDLE_POLL_S, return_when=asyncio.FIRST_COMPLETED
                )
                inflight = pending
                for t in done:
                    if t.cancelled():
                        continue  # its book switched voice (`cancel_outdated_jobs`)
                    exc = t.exception()
                    if exc:
                        await self.job_escaped(exc)
        except asyncio.CancelledError:
            for t in inflight:
                t.cancel()
            release()
            raise
        except Exception:
            # Any other exception would kill the task and leave
            # `_claimed_docs[doc_id]` pointing at a dead instance, making
            # that document permanently unclaimable. Release the claim, then
            # re-raise so the crash stays visible. In-flight jobs are NOT
            # cancelled: they are independent tasks past dispatch, and
            # discarding in-progress synthesis because this loop's
            # bookkeeping crashed would be worse.
            logger.exception(
                "instance %r dispatch loop crashed; releasing its claim (if any) so the queue isn't stalled",
                instance_id,
            )
            release()
            raise
