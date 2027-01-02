"""Queue derivation: which chunk should an instance synthesize next?

`QueueSelector` answers that from the database, the on-disk audio cache and
a handful of in-memory structures, with every dependency passed in
explicitly so it can be exercised without a running `Scheduler`:

- `db`, `engines`: the documents table and `books_wait`.
- `is_playing(doc_id)`: owns the clock and the playing marks.
- `priority`, `active_order`, `claimed_docs`, `reserved_by_instance`:
  mutable containers owned by the caller and shared by reference (explicit
  priority lists, touch recency, doc id -> claiming instance ids, instance
  id -> in-flight job keys).
- `status_fn`: `audio_store.status`-compatible; defaults to resolving
  `audio_store.status` at call time.

Candidates are generated in exactly ascending priority order and the first
*eligible* one (not reserved, not failed, not ready) wins, so a chunk ranked
worse than the winner is never visited. See the package docstring for the
tier order.
"""

from __future__ import annotations

import json
import time
from bisect import bisect_left
from typing import Any, Callable

import aiosqlite
from textpipe.language import is_cjk

from app.config import get_docs_dir
from app.db import Database
from app.services import audio_locations, audio_store, chunk_store, early_text, text_checks
from app.services import scheduler as tunables  # tunables are read at call time
from app.services.engines import EngineManager
from app.services.scheduler.completion import doc_settled_with_failures


class _ReadyCache:
    """Set-like memo of job keys `(doc_id, chunk_id, engine, voice, speed)`
    already confirmed `ready`, bucketed by doc id so dropping a document
    (or one chunk of it) is O(that doc) instead of rebuilding the whole
    set."""

    def __init__(self) -> None:
        self._by_doc: dict[str, set[tuple]] = {}

    def add(self, key: tuple) -> None:
        self._by_doc.setdefault(key[0], set()).add(key)

    def __contains__(self, key: object) -> bool:
        bucket = self._by_doc.get(key[0]) if isinstance(key, tuple) and key else None
        return bucket is not None and key in bucket

    def __len__(self) -> int:
        return sum(len(b) for b in self._by_doc.values())

    def discard(self, key: tuple) -> None:
        bucket = self._by_doc.get(key[0])
        if bucket:
            bucket.discard(key)

    def discard_doc(self, doc_id: str) -> None:
        self._by_doc.pop(doc_id, None)

    def discard_chunk(self, doc_id: str, chunk_id: str) -> None:
        bucket = self._by_doc.get(doc_id)
        if bucket:
            bucket.difference_update({k for k in bucket if k[1] == chunk_id})


class QueueSelector:
    def __init__(
        self,
        db: Database,
        engines: EngineManager,
        *,
        is_playing: Callable[[str], bool],
        priority: dict[str, list[str]],
        active_order: list[str],
        claimed_docs: dict[str, set[str]],
        reserved_by_instance: dict[str, set[tuple]] | None = None,
        status_fn: Callable[..., str] | None = None,
        is_deleted: Callable[[str], bool] | None = None,
        is_listening: Callable[[str], bool] | None = None,
    ) -> None:
        self.db = db
        self.engines = engines
        self._is_playing = is_playing
        # Playing, or paused a moment ago (`Scheduler.is_listening`).
        self._is_listening = is_listening or is_playing
        self._down_since: dict[str, float] = {}  # engine id -> first seen unreachable
        self._priority = priority
        self._active_order = active_order
        self._claimed_docs = claimed_docs
        self._reserved_by_instance = reserved_by_instance if reserved_by_instance is not None else {}
        self._status_fn = status_fn
        # Docs the scheduler has stopped (soft-deleted / mid re-extraction):
        # never selectable, even if the DB row says otherwise.
        # Nor while the drive with their audio isn't connected, or is full.
        self._is_deleted = lambda doc_id: (
            (is_deleted is not None and is_deleted(doc_id))
            or audio_locations.away(doc_id) or audio_locations.held(doc_id)
        )

        # doc_id -> (chunks ascending by index, block id -> block kind).
        self.doc_cache: dict[str, tuple[list[dict[str, Any]], dict[str, str]]] = {}
        # chunk id -> chunk, built only for docs with a live priority list.
        self._chunk_by_id_cache: dict[str, dict[str, dict[str, Any]]] = {}
        # Job keys already confirmed `ready`: avoids a disk stat + sidecar
        # parse per ready chunk on every dispatch call.
        self.ready_cache = _ReadyCache()
        # Stream/save books (`is_capped`): docs whose buffer fell below
        # `LOOKAHEAD_REFILL_BELOW_S` and are refilling to `LOOKAHEAD_BUFFER_S`.
        self.lookahead_refilling: set[str] = set()
        # Global `settings.skip_credits`; loaded in Scheduler.start() and
        # refreshed by PUT /api/settings.
        self.skip_credits: bool = True
        # Global `settings.start_at_body`; loaded in Scheduler.start().
        self.start_at_body: bool = True
        # Global `settings.downloads_paused` ("Pause all downloads"); loaded
        # in Scheduler.start(), flipped by Scheduler.set_downloads_paused.
        self.downloads_paused: bool = False
        # The book "Prepare now" was asked for (Scheduler.prepare_now): first,
        # also before the one being listened to, until it is done.
        self.forced_doc_id: str | None = None

    def _status(self, chunk: dict[str, Any], doc_id: str, engine_id: str, voice_id: str, speed: float) -> str:
        fn = self._status_fn or audio_store.status
        return fn(chunk, doc_id, engine_id, voice_id, speed)

    # -- caches ----------------------------------------------------------

    def invalidate_doc(self, doc_id: str) -> None:
        """Drops everything cached about `doc_id` (chunk list, ready memo,
        lookahead-refill state)."""
        self.doc_cache.pop(doc_id, None)
        self._chunk_by_id_cache.pop(doc_id, None)
        self.ready_cache.discard_doc(doc_id)
        self.lookahead_refilling.discard(doc_id)
        chunk_store.invalidate(doc_id)

    def forget_chunk(self, doc_id: str, chunk_id: str) -> None:
        """Drops the ready memo for one chunk so it is re-verified (and
        re-synthesized if its audio is gone)."""
        self.ready_cache.discard_chunk(doc_id, chunk_id)

    def cached_ready(self, key: tuple) -> bool:
        """`key in ready_cache`, self-healing: a memoized-ready chunk whose
        `.opus` file has vanished (cache cleared, pruned, deleted by hand)
        is dropped from the memo and reported not-ready, so it gets
        re-synthesized instead of being skipped forever."""
        if key not in self.ready_cache:
            return False
        doc_id, chunk_id, engine_id, voice_id, speed = key
        if audio_store.opus_path(doc_id, engine_id, voice_id, speed, chunk_id).exists():
            return True
        self.ready_cache.discard(key)
        return False

    def load_doc_data(self, doc_id: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
        cached = self.doc_cache.get(doc_id)
        if cached is not None:
            return cached
        text_path = get_docs_dir() / doc_id / "text.json"
        try:
            chunks = chunk_store.load_chunks_sync(doc_id)
        except FileNotFoundError:
            return [], {}
        # The position candidate generator binary-searches by `index` and
        # relies on ascending order; textpipe writes it that way, but guard
        # against a chunks.json that doesn't.
        if chunks and any(chunks[i]["index"] > chunks[i + 1]["index"] for i in range(len(chunks) - 1)):
            chunks = sorted(chunks, key=lambda c: c["index"])
        block_kind: dict[str, str] = {}
        if text_path.exists():
            text_doc = json.loads(text_path.read_text(encoding="utf-8"))
            for b in text_doc.get("blocks", []):
                block_kind[b["id"]] = b["kind"]
        result = (chunks, block_kind)
        self.doc_cache[doc_id] = result
        return result

    def chunk_by_id(self, doc_id: str) -> dict[str, dict[str, Any]]:
        """Memoized `chunk_id -> chunk`, so resolving a handful of explicit
        priority ids never scans a huge chunk list."""
        cached = self._chunk_by_id_cache.get(doc_id)
        if cached is not None:
            return cached
        chunks, _block_kind = self.load_doc_data(doc_id)
        result = {c["id"]: c for c in chunks}
        self._chunk_by_id_cache[doc_id] = result
        return result

    # -- documents and ranking --------------------------------------------

    @staticmethod
    def position_index(position_sentence_id: str | None, chunks: list[dict[str, Any]]) -> int:
        if not position_sentence_id:
            return 0
        for c in chunks:
            if position_sentence_id in c.get("sentence_ids", ()):
                return c["index"]
        return 0

    @classmethod
    def scope_start(cls, doc_row: aiosqlite.Row, chunks: list[dict[str, Any]]) -> int:
        """The first chunk index preparing covers: 0, or the reading position
        the book was queued at ("From where you are")."""
        return cls.position_index(doc_row["prepare_from_sentence_id"], chunks)

    def effective_position_sentence(self, doc_row: aiosqlite.Row) -> str | None:
        """The saved position, else (setting on) the detected body start, so a
        never-opened book is synthesized from its first chapter."""
        if doc_row["position_sentence_id"]:
            return doc_row["position_sentence_id"]
        if self.start_at_body and "body_start_sentence_id" in doc_row.keys():
            return doc_row["body_start_sentence_id"]
        return None

    def is_skipped(self, chunk: dict[str, Any], block_kind: dict[str, str], doc_row: aiosqlite.Row) -> bool:
        kind = block_kind.get(chunk["block_id"])
        if kind == "credit":
            return self.skip_credits  # global setting, cached (see Scheduler.set_skip_credits)
        if kind == "caption":
            return bool(doc_row["skip_captions"])
        if kind == "footnote":
            return bool(doc_row["skip_footnotes"])
        if kind == "metadata":
            return bool(doc_row["skip_front_matter"])
        if kind == "table":
            return bool(doc_row["skip_tables"])
        if kind == "reference":
            return bool(doc_row["skip_references"])
        return False

    def doc_rank_key(self, doc: aiosqlite.Row) -> tuple[int, int]:
        """Where `doc` sits in the per-engine dispatch order. Every doc
        reaching here is playing, queued, or both, so there are two tiers:

          (0, active_rank): currently playing (or paused a moment ago) -- never let the queue starve
              what the user is listening to. Several playing docs break
              ties by `active_order` (most recently touched first).
          (1, queue_position): queued (`documents.background_synthesis = 1`)
              and not playing, ordered by `documents.queue_position`
              ascending (explicit user intent, not touch recency). A queued
              doc missing its position sorts last rather than crashing
              dispatch.
        """
        doc_id = doc["id"]
        if self._is_listening(doc_id):
            try:
                active_rank = self._active_order.index(doc_id)
            except ValueError:
                active_rank = 10**9
            return (0, active_rank)
        queue_position = doc["queue_position"]
        return (1, queue_position if queue_position is not None else 10**9)

    async def docs_for_engine(self, engine_id: str) -> list[aiosqlite.Row]:
        """The docs this engine may synthesize for right now: those opted
        into background synthesis plus whichever are playing. Soft-deleted
        docs (`deleted_at` set) are excluded outright.

        With `downloads_paused` ("Pause all downloads") only the playing
        docs remain: this is the single choke point where background work
        is picked (the whole-queue path ranks these rows, and
        `Dispatcher.claim_next_document` claims from them), so a queued
        non-playing doc simply is not a candidate. A playing doc keeps its
        normal treatment -- queued or not, same lookahead and same drain."""
        paused = self.downloads_paused
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE engine_id = ? AND voice_id IS NOT NULL AND deleted_at IS NULL",
            (engine_id,),
        )
        rows = await cur.fetchall()
        # One book at a time across ALL engines (ADR 36): queued, not-playing
        # books are offered only to the engine of the book being prepared
        # (`current_book`); within that engine they keep their queue order.
        # Without this every engine type prepared its own top book, so a
        # Zonos book and a Kokoro book were both "Preparing" at once.
        offer_queued = False
        if not paused and any(r["background_synthesis"] and not self._is_playing(r["id"]) for r in rows):
            top = await self.current_book()
            offer_queued = top is not None and top["engine_id"] == engine_id
        return [
            r for r in rows
            if not self._is_deleted(r["id"])
            and (self._is_playing(r["id"]) or (r["background_synthesis"] and offer_queued))
        ]

    def _engine_runs(self, engine_id: str) -> bool:
        configs = getattr(self.engines, "configs", None)
        if configs is None:
            return True
        cfg = configs.get(engine_id)
        return cfg is not None and bool(self.engines._pool(cfg))

    def _engine_down(self, engine_id: str) -> bool:
        """Whether this voice hasn't answered for `ENGINE_DOWN_S`: its books
        can't be made, and must not hold up those of another voice."""
        status = self.engines.get_cached(engine_id) or {}
        if status.get("availability") != "unreachable" or status.get("starting"):
            self._down_since.pop(engine_id, None)
            return False
        since = self._down_since.setdefault(engine_id, time.monotonic())
        limit = tunables.ENGINE_START_S if engine_id in self.engines.being_started else tunables.ENGINE_DOWN_S
        return time.monotonic() - since > limit

    def _can_be_made(self, doc: aiosqlite.Row) -> bool:
        return self._engine_runs(doc["engine_id"]) and not self._engine_down(doc["engine_id"])

    async def listened_book(self) -> aiosqlite.Row | None:
        """The queued book that is being listened to (or was, a moment ago:
        `LISTENING_GRACE_S`), when it still has work to offer: it goes before every other queued book, wherever it is in
        the queue, with every engine on it (ADR 36). Not a stream/save book
        (`is_capped`): that only gets its buffer. None when downloads are
        paused."""
        if self.downloads_paused:
            return None
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE background_synthesis = 1 AND voice_id IS NOT NULL AND deleted_at IS NULL"
        )
        listening = [d for d in await cur.fetchall() if self._is_listening(d["id"])]
        for d in sorted(listening, key=self.doc_rank_key):
            if self._is_deleted(d["id"]) or self.is_capped(d) or not self._can_be_made(d):
                continue
            if not await self.has_nothing_now(d) and self._is_listening(d["id"]):
                return d
        return None

    def one_at_a_time(self, listened: aiosqlite.Row) -> bool:
        """On the CPU only the queued book being listened to is prepared: a
        second one would take the processor from what is heard next. Not a
        voice that only starts there and then moves to the graphics card, nor
        once it is paused."""
        return self._is_playing(listened["id"]) and self.engines.stays_on_cpu(listened["engine_id"])

    async def forced_book(self) -> aiosqlite.Row | None:
        """The queued book "Prepare now" was asked for, while it goes first.
        A book being listened to then only gets its buffer (`yields`). On the
        CPU it waits until nobody listens to another queued book
        (`one_at_a_time`)."""
        doc_id = self.forced_doc_id
        if doc_id is None:
            return None
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE id = ? AND background_synthesis = 1 AND deleted_at IS NULL", (doc_id,)
        )
        doc = await cur.fetchone()
        if doc is None:
            if self.forced_doc_id == doc_id:
                self.forced_doc_id = None  # done, or taken out of the queue
            return None
        if self.downloads_paused or not doc["voice_id"] or self._is_deleted(doc_id):
            return None
        if not self._can_be_made(doc) or await self.has_nothing_now(doc):
            return None
        listened = await self.listened_book()
        if listened is not None and listened["id"] != doc_id and self.one_at_a_time(listened):
            return None
        return doc

    async def front_book(self) -> aiosqlite.Row | None:
        """The queued book that goes before the queue order, if any."""
        return await self.forced_book() or await self.listened_book()

    async def may_claim(self, doc_id: str) -> bool:
        """Whether the pool may work on `doc_id` now: only on `current_book`.
        So a book put first in the queue, or one the user starts listening
        to, gets the engines at once and not after the book they were on."""
        book = await self.current_book()
        return book is not None and book["id"] == doc_id

    async def current_book(self) -> aiosqlite.Row | None:
        """The one queued book being prepared right now, whatever its engine:
        the one asked for with "Prepare now" (`forced_book`), else the one
        being listened to (`listened_book`), else the first in queue order
        that is not playing (a playing stream/save book is served on its own),
        has work left (not stuck on failed parts), and whose engine is running.
        One whose voice doesn't answer only when no other can be made. None when downloads are paused or nothing
        is waiting. `docs_for_engine` offers queued books only to this book's
        engine, and the engine scaler grows that engine's pool."""
        if self.downloads_paused:
            return None
        front = await self.front_book()
        if front is not None:
            return front
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE background_synthesis = 1 AND voice_id IS NOT NULL "
            "AND deleted_at IS NULL ORDER BY queue_position IS NULL, queue_position, rowid"
        )
        down: aiosqlite.Row | None = None
        for d in await cur.fetchall():
            if self._is_deleted(d["id"]) or self._is_playing(d["id"]):
                continue
            if not self._engine_runs(d["engine_id"]) or (down is not None and self._engine_down(d["engine_id"])):
                continue
            if await self.has_nothing_now(d):
                continue
            if not self._engine_down(d["engine_id"]):
                return d
            down = d
        return down

    async def has_nothing_now(self, doc: aiosqlite.Row) -> bool:
        """Stuck on failed parts, or made as far as its text goes while the
        rest is still read in (or its text is still checked): the other books
        go on meanwhile."""
        if await self.is_stuck(doc):
            return True
        doc_id = doc["id"]
        if not (early_text.is_open(doc_id) or text_checks.waits(doc_id)):
            return False
        if any(key[0] == doc_id for keys in self._reserved_by_instance.values() for key in keys):
            return False

        def candidates():
            yield from self.priority_candidates([doc])
            yield from self._drain(doc)

        return await self.first_eligible(doc["engine_id"], set(), candidates()) is None

    def _drain(self, doc: aiosqlite.Row, *, position_done: bool = False):
        """All of `doc`, from the reading position on and then what lies before
        it. `position_done`: the position pass has been through already."""
        chunks, _block_kind = self.load_doc_data(doc["id"])
        pos = self.position_index(self.effective_position_sentence(doc), chunks)
        if not position_done:
            yield from self.position_candidates([doc], None, pos)
        yield from self.backlog_candidates(doc, pos)
        yield from self.skipped_candidates(doc)

    async def is_stuck(self, doc: aiosqlite.Row) -> bool:
        """The doc has failed parts and nothing else left to synthesize (see
        `completion.doc_settled_with_failures`): it has no work to offer."""
        if not doc["voice_id"]:
            return False
        # Asked several times per part: only a book with a failed part needs
        # the look at all of them.
        cur = await self.db.execute(
            "SELECT 1 FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
            "AND status='failed' LIMIT 1",
            (doc["id"], doc["engine_id"], doc["voice_id"], audio_store.BASE_SPEED),
        )
        if await cur.fetchone() is None:
            return False
        chunks, _kinds = self.load_doc_data(doc["id"])
        chunks = chunk_store.chunks_from(chunks, doc["prepare_from_sentence_id"])
        return await doc_settled_with_failures(self.db, chunks, doc["id"], doc["engine_id"], doc["voice_id"])

    async def failed_chunk_ids(self, doc_id: str, engine_id: str, voice_id: str, speed: float) -> set[str]:
        """Chunks that gave up (`failed`). `audio_store.status` only reports
        ready/pending from files on disk, so without this a permanently
        failed chunk would be reselected forever."""
        rows = await self.db.execute_fetchall(
            "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
            "AND status='failed'",
            (doc_id, engine_id, voice_id, speed),
        )
        return {r["chunk_id"] for r in rows}

    # -- tier candidate generators ----------------------------------------
    #
    # Each yields `(doc, chunk)` pairs in ascending-priority order, and
    # `first_eligible` returns the first usable one:
    #
    #   explicit priority, any doc, in `priority`'s own order
    #   position forward-fill of `docs[0]` only, ascending index
    #   then for each doc in `doc_rank_key` order: that doc's backlog
    #       (docs[0]: only what is BEHIND its reading position), followed
    #       by that SAME doc's skippable-and-currently-skipped chunks,
    #       before the next doc starts.
    #
    # For a stream/save docs[0] (`is_capped`) the position pass runs only
    # while it is playing, up to `lookahead_fill_limit`, and its backlog/
    # skipped passes are dead. A claimed document (see `next_job_for_claimed_doc`)
    # reuses the same per-document building blocks.

    def is_capped(self, doc: aiosqlite.Row) -> bool:
        """Per-book audio mode 'stream'/'save' (ADR 0033): this doc only
        ever gets a `LOOKAHEAD_BUFFER_S` lookahead."""
        try:
            return doc["audio_mode"] in ("stream", "save")
        except (IndexError, KeyError):
            return False

    def _pri_ids(self, doc_id: str) -> list[str]:
        """The chunk ids backlog/position/skipped passes must leave to the
        priority pass."""
        return self._priority.get(doc_id, [])

    def priority_candidates(self, docs: list[aiosqlite.Row]):
        for doc in docs:
            doc_id = doc["id"]
            pri_list = self._priority.get(doc_id, [])
            if not pri_list:
                continue
            chunk_by_id = self.chunk_by_id(doc_id)
            for chunk_id in pri_list:  # most-recent-first == ascending priority
                chunk = chunk_by_id.get(chunk_id)
                if chunk is not None:
                    yield doc, chunk

    def position_candidates(
        self,
        docs: list[aiosqlite.Row],
        limit: int | None,
        pos_index0: int | None,
        before_scope_limit: int | None = None,
    ):
        """`docs[0]` only: forward-fill from the reading position, ascending
        index, stopping before chunk index `limit` if given (the stream/save
        lookahead). In a book prepared from a later point on (`scope_start`),
        what lies before that point is filled only up to
        `before_scope_limit` (None: not at all)."""
        if not docs or pos_index0 is None:
            return
        doc = docs[0]
        chunks, block_kind = self.load_doc_data(doc["id"])
        if not chunks:
            return
        pri_list = self._pri_ids(doc["id"])
        start = bisect_left(chunks, pos_index0, key=lambda c: c["index"])
        scope = self.scope_start(doc, chunks)
        for chunk in chunks[start:]:
            if limit is not None and chunk["index"] >= limit:
                break  # ascending by index: nothing past here can qualify
            if chunk["index"] < scope and (before_scope_limit is None or chunk["index"] >= before_scope_limit):
                continue
            if chunk["id"] in pri_list:
                continue  # explicit priority takes it
            if self.is_skipped(chunk, block_kind, doc):
                continue  # the skipped pass takes it
            yield doc, chunk

    def skipped_candidates(self, doc: aiosqlite.Row):
        """`doc`'s skippable-and-currently-skipped chunks: deprioritized to
        the end of THIS doc's queue, not excluded."""
        doc_id = doc["id"]
        chunks, block_kind = self.load_doc_data(doc_id)
        if not chunks:
            return
        pri_list = self._pri_ids(doc_id)
        for chunk in chunk_store.chunks_from(chunks, doc["prepare_from_sentence_id"]):
            if chunk["id"] in pri_list:
                continue
            if self.is_skipped(chunk, block_kind, doc):
                yield doc, chunk

    def backlog_candidates(self, doc: aiosqlite.Row, pos_index0: int | None):
        """`doc`'s non-priority, non-skipped chunks. `pos_index0` is passed
        (non-None) only for `docs[0]`: chunks at/after the reading position
        belong to the position pass, so they are excluded to avoid yielding
        them twice."""
        doc_id = doc["id"]
        chunks, block_kind = self.load_doc_data(doc_id)
        if not chunks:
            return
        pri_list = self._pri_ids(doc_id)
        for chunk in chunk_store.chunks_from(chunks, doc["prepare_from_sentence_id"]):
            if chunk["id"] in pri_list:
                continue
            if self.is_skipped(chunk, block_kind, doc):
                continue  # this doc's skipped pass takes it
            if pos_index0 is not None and chunk["index"] >= pos_index0:
                continue  # the position pass takes it
            yield doc, chunk

    # -- picking the next job ----------------------------------------------

    async def next_job(
        self,
        instance_id: str,
        reserved: set[tuple],
        *,
        assigned_doc_id: str | None = None,
        priority_position_only: bool = False,
    ) -> dict[str, Any] | None:
        """The next job for `instance_id` (a bare engine id for replica 0,
        `f"{engine_id}#N"` otherwise; the logical engine id, which every DB
        row and `audio_store` call keys on, is the part before `#`).

        Two mutually exclusive shapes, selected by `assigned_doc_id`:

        - `assigned_doc_id` given (a background instance, or the reserved
          instance's claimed fallback): drain only that document, via
          `next_job_for_claimed_doc`.
        - `assigned_doc_id=None`: the whole-eligible-queue algorithm, with
          documents claimed by other instances excluded before ranking. With nothing claimed (a pool of 1) this is the plain
          single-stream algorithm. `priority_position_only=True` (the
          reserved instance in a pool larger than 1) stops after the
          priority and position passes; its background fallback goes
          through claiming instead, so it never dispatches a chunk a
          background instance is already draining.
        """
        engine_id = instance_id.split("#", 1)[0]
        # A full graphics card stops all dispatch, except what is being
        # listened to when that can go on (ADR 56).
        only_playing = self.engines.books_wait(instance_id)
        if only_playing and (assigned_doc_id is not None or not self.engines.listener_goes_on(instance_id)):
            return None

        if assigned_doc_id is not None:
            return await self.next_job_for_claimed_doc(engine_id, assigned_doc_id, reserved)

        docs = await self.docs_for_engine(engine_id)
        if only_playing:
            docs = [d for d in docs if self._is_playing(d["id"])]
            priority_position_only = True
        if not docs:
            return None

        # A queued doc claimed by other instances is theirs to drain (this
        # path is the reserved instance's; its own background help claims
        # the doc too and comes through `next_job_for_claimed_doc`). What
        # the user is listening to stays, claimed or not: `first_eligible`
        # keeps two instances off the same chunk.
        docs = [d for d in docs if self._is_playing(d["id"]) or not self._claimed_docs.get(d["id"])]
        if not docs:
            return None

        docs = sorted(docs, key=self.doc_rank_key)

        # Only docs[0] needs its reading position.
        pos_index0: int | None = None
        chunks0, _block_kind0 = self.load_doc_data(docs[0]["id"])
        if chunks0:
            pos_index0 = self.position_index(self.effective_position_sentence(docs[0]), chunks0)

        # Stream/save: forward-fill only a buffer ahead of the playhead, and
        # only for a docs[0] that is actually being listened to. Any book while
        # only the CPU may read: preparing the rest waits for the card.
        # Nor does a book that is listened to while another was asked to go
        # first: it keeps its buffer, so playing never runs dry, and the rest
        # of it comes after that book.
        fill_limit: int | None = None
        position_allowed = True
        forced = await self.forced_book()

        def yields(doc: aiosqlite.Row) -> bool:
            return forced is not None and doc["id"] != forced["id"] and self._is_listening(doc["id"])

        buffer_only = self.is_capped(docs[0]) or yields(docs[0])
        if only_playing or buffer_only:
            if pos_index0 is None or not self._is_playing(docs[0]["id"]):
                position_allowed = False
            else:
                fill_limit = await self.lookahead_fill_limit(engine_id, docs[0], pos_index0)
                position_allowed = fill_limit is not None

        # Listening before the point the book is prepared from: that part
        # gets the same buffer ahead as a book that isn't prepared at all.
        before_scope_limit: int | None = None
        if (
            not self.is_capped(docs[0])
            and position_allowed
            and pos_index0 is not None
            and self._is_playing(docs[0]["id"])
            and pos_index0 < self.scope_start(docs[0], chunks0)
        ):
            before_scope_limit = (
                fill_limit
                if only_playing or buffer_only
                else await self.lookahead_fill_limit(engine_id, docs[0], pos_index0)
            )

        def candidates():
            yield from self.priority_candidates(docs)
            # The position pass targets `docs[0]` unconditionally (playing,
            # or merely top of the queue). With `priority_position_only`
            # docs[0] may be a queued, not-playing doc that a background
            # instance could claim at the same time, so the pass is gated
            # on that doc actually playing. A merely-queued docs[0] goes
            # through claiming.
            if position_allowed and (not priority_position_only or self._is_playing(docs[0]["id"])):
                yield from self.position_candidates(docs, fill_limit, pos_index0, before_scope_limit)
            if priority_position_only:
                return
            # Per-document drain: doc 0's backlog and skipped chunks fully,
            # before doc 1's start.
            for rank_doc, doc in enumerate(docs):
                if self.is_capped(doc) or yields(doc):
                    continue  # never drained past the lookahead
                yield from self._drain(doc, position_done=rank_doc == 0)

        return await self.first_eligible(engine_id, reserved, candidates())

    async def misses_ahead(self, doc: aiosqlite.Row) -> bool:
        """Whether something is to be made for who listens to `doc`: what they
        asked for last, or part of the buffer from where they are on."""
        chunks, block_kind = self.load_doc_data(doc["id"])
        if not chunks:
            return False
        pos = self.position_index(self.effective_position_sentence(doc), chunks)
        limit = await self.lookahead_fill_limit(doc["engine_id"], doc, pos)

        def asked_last():
            # The list keeps what was asked for before, elsewhere in the book.
            # What is asked for at once follows on, from the first in the list.
            asked = [chunk for _doc, chunk in self.priority_candidates([doc])]
            ids = {c["id"] for c in asked}
            first = bisect_left(chunks, asked[0]["index"], key=lambda c: c["index"]) if asked else len(chunks)
            for chunk in chunks[first:]:
                if chunk["id"] in ids:
                    yield doc, chunk
                elif not self.is_skipped(chunk, block_kind, doc):
                    return

        def candidates():
            yield from asked_last()
            if limit is not None:
                yield from self.position_candidates([doc], limit, pos, limit)

        return await self.first_eligible(doc["engine_id"], set(), candidates()) is not None

    async def next_job_for_claimed_doc(
        self, engine_id: str, doc_id: str, reserved: set[tuple]
    ) -> dict[str, Any] | None:
        """Drains ONLY `doc_id`, the document an instance has claimed: its
        priority-tagged chunks, then the rest from the reading position on, what
        lies before it, and the skipped chunks.

        The priority list is served here too, on purpose. `priority` is
        only cleared by `invalidate_doc`, not when the playing mark expires,
        so a claimable queued doc can carry a stale non-empty list. The
        backlog/skipped passes skip chunk ids in that list, and the
        whole-queue path never sees a claimed doc, so without this those
        chunks would be invisible to every dispatch path: the claim would
        never release and the doc could never complete.

        Fetches the doc row fresh (one indexed lookup). Returns `None`,
        telling the loop to release the claim, if the document is gone, no
        longer queued, or has nothing left to offer (including when every
        remaining chunk is permanently `failed`, which `first_eligible`
        filters out)."""
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE id = ? AND engine_id = ? AND voice_id IS NOT NULL AND deleted_at IS NULL",
            (doc_id, engine_id),
        )
        doc = await cur.fetchone()
        if doc is None or not doc["background_synthesis"] or self._is_deleted(doc_id):
            return None
        if self.downloads_paused and not self._is_playing(doc_id):
            return None  # releases the claim; resuming re-claims

        def candidates():
            yield from self.priority_candidates([doc])
            yield from self._drain(doc)

        return await self.first_eligible(engine_id, reserved, candidates())

    async def lookahead_fill_limit(self, engine_id: str, doc: aiosqlite.Row, pos_index0: int) -> int | None:
        """A stream/save book's refill threshold for the playing `doc`:
        the chunk index the position pass may fill up to (exclusive), or
        `None` for "the buffer is healthy, synthesize nothing ahead".

        The buffer is the estimated speech length (`ESTIMATED_CHARS_PER_S`)
        of the contiguous run of ready chunks from the reading position,
        divided by the doc's playback speed, so both thresholds are
        wall-clock listening time. Skipped chunks don't count (never
        played) and neither do permanently failed ones (they would hold the
        buffer at zero forever). At or above `LOOKAHEAD_BUFFER_S` the doc
        stops refilling; below `LOOKAHEAD_REFILL_BELOW_S` it starts; in
        between it keeps doing whichever it was doing (`lookahead_refilling`).
        While refilling, the limit is where `LOOKAHEAD_BUFFER_S` of speech
        from the reading position ends, so one burst tops the buffer up
        and the GPU then idles. A seek lands on an empty buffer and starts
        refilling at once; explicit priority is never gated by this."""
        doc_id = doc["id"]
        chunks, block_kind = self.load_doc_data(doc_id)
        voice_id, speed = doc["voice_id"], audio_store.BASE_SPEED
        failed_ids = await self.failed_chunk_ids(doc_id, engine_id, voice_id, speed)
        start = bisect_left(chunks, pos_index0, key=lambda c: c["index"])
        playback_speed = doc["speed"] if doc["speed"] and doc["speed"] > 0 else 1.0

        buffer_s = tunables.LOOKAHEAD_BUFFER_S
        buffered_s = 0.0
        planned_s = 0.0
        limit: int | None = None
        counting = True
        for chunk in chunks[start:]:
            if self.is_skipped(chunk, block_kind, doc):
                continue
            text = chunk.get("normalized_text") or chunk["text"]
            rate = tunables.ESTIMATED_CJK_CHARS_PER_S if is_cjk(text) else tunables.ESTIMATED_CHARS_PER_S
            est_s = len(text) / rate / playback_speed
            if counting and chunk["id"] not in failed_ids:
                key = (doc_id, chunk["id"], engine_id, voice_id, speed)
                if not self.cached_ready(key):
                    if self._status(chunk, doc_id, engine_id, voice_id, speed) == "ready":
                        self.ready_cache.add(key)
                    else:
                        counting = False
                if counting:
                    buffered_s += est_s
            planned_s += est_s
            if limit is None and planned_s >= buffer_s:
                limit = chunk["index"] + 1
            if limit is not None and (not counting or buffered_s >= buffer_s):
                break

        if buffered_s >= buffer_s or (counting and limit is None):
            # Topped up, or ready all the way to the end of the document.
            self.lookahead_refilling.discard(doc_id)
        elif buffered_s < tunables.LOOKAHEAD_REFILL_BELOW_S:
            self.lookahead_refilling.add(doc_id)
        if doc_id not in self.lookahead_refilling:
            return None
        return limit if limit is not None else chunks[-1]["index"] + 1

    def _in_flight(self, key: tuple, reserved: set[tuple]) -> bool:
        return key in reserved or any(key in r for r in self._reserved_by_instance.values())

    async def first_eligible(
        self, engine_id: str, reserved: set[tuple], candidates: Any
    ) -> dict[str, Any] | None:
        """Walks `candidates` (in ascending-priority order) and returns the
        first that is not in flight on ANY instance (`reserved` is the
        calling instance's own set; the others come from
        `reserved_by_instance`, since several instances drain the same
        book), permanently failed, or already ready.

        The in-flight check is repeated after the last `await` before
        returning: the caller adds the key to its `reserved` set with no
        await in between, so two instances can never both be handed the
        same chunk."""
        # `failed_chunk_ids` is a DB query: at most once per doc per call.
        failed_ids_cache: dict[str, set[str]] = {}

        for doc, chunk in candidates:
            doc_id = doc["id"]
            # Always the base speed, never the document's configured one: the
            # player speeds audio up itself and only ever fetches 1.0, so any
            # other variant would be an ffmpeg re-encode nothing plays.
            voice_id, speed = doc["voice_id"], audio_store.BASE_SPEED
            key = (doc_id, chunk["id"], engine_id, voice_id, speed)
            if self._in_flight(key, reserved):
                continue
            if doc_id not in failed_ids_cache:
                failed_ids_cache[doc_id] = await self.failed_chunk_ids(doc_id, engine_id, voice_id, speed)
            if chunk["id"] in failed_ids_cache[doc_id]:
                continue
            if chunk["id"] in self._priority.get(doc_id, ()):
                if self.cached_ready(key):  # explicit requests are re-verified on disk
                    continue
            elif key in self.ready_cache:
                continue
            if self._status(chunk, doc_id, engine_id, voice_id, speed) == "ready":
                self.ready_cache.add(key)
                continue
            if self._in_flight(key, reserved):  # taken by a peer during an await above
                continue
            return {"key": key, "doc": doc, "chunk": chunk, "voice_id": voice_id, "speed": speed}

        return None
