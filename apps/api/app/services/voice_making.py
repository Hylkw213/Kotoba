"""Makes the parts of a book that were chosen to play in another voice
(`mixed_voices`, `pending` in `mix.json`), one by one in the background."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from fastapi import FastAPI

from app.config import card_later_engines, get_docs_dir
from app.services import audio_locations, audio_store, later_packages, mixed_voices, part_synthesis, text_checks
from app.services.engines import EngineManager, EngineTooBigError, EngineUnreachableError, lost_engine
from app.services.mixed_voices import Voice

_log = logging.getLogger(__name__)

AWAY_CHECK_S = 5.0  # how often to see whether the book's drive is back
TRY_AGAIN_AFTER_S = (2.0, 10.0)  # a part is tried once more than this has entries
GIVE_UP_AFTER = 3

_waiting: dict[str, str] = {}  # doc_id -> the engine its parts wait for


def waits_for_room(engines: EngineManager) -> bool:
    """Whether parts in another voice wait for room on the graphics card."""
    return any(engines.books_wait(engine_id) for engine_id in _waiting.values())


async def _book_voice(app: FastAPI, doc_id: str) -> Voice | None:
    row = await (await app.state.db.execute("SELECT engine_id, voice_id FROM documents WHERE id=? AND deleted_at IS NULL", (doc_id,))).fetchone()
    return (row["engine_id"], row["voice_id"]) if row and row["engine_id"] and row["voice_id"] else None


async def _next_to_make(app: FastAPI, doc_id: str, pending: dict[str, Any]) -> str:
    """The first waiting part from where the listener is (the saved position),
    then those before it: a whole book can be waiting."""
    row = await (await app.state.db.execute("SELECT position_sentence_id FROM documents WHERE id=?", (doc_id,))).fetchone()
    chunks = await mixed_voices.chunks_of(doc_id)
    at = mixed_voices.index_of(chunks, None, row["position_sentence_id"]) if row and row["position_sentence_id"] else 0
    waiting = [c for c in chunks if c["id"] in pending]
    if not waiting:
        return next(iter(pending))  # parts the book doesn't have any more
    return next((c for c in waiting if c["index"] >= at), waiting[0])["id"]


async def _make(app: FastAPI, doc_id: str, chunk: dict[str, Any], voice: Voice) -> None:
    key = (doc_id, chunk["id"], *voice, audio_store.BASE_SPEED)
    try:
        await app.state.engines.acquire(voice[0])
        await part_synthesis.make_part(
            db=app.state.db, engines=app.state.engines, doc_id=doc_id, chunk=chunk,
            engine_id=voice[0], voice_id=voice[1],
        )
    finally:
        # The queue may have been making the same part, or the book gone to
        # this voice or away from it: the row says what is there now.
        await mixed_voices.settle_row(
            app.state.db, doc_id, chunk["id"], voice,
            unmark=key not in app.state.scheduler._job_tasks
        )


async def _why(app: FastAPI, exc: Exception, voice: Voice) -> str:
    """Why parts couldn't be made, as a sentence a listener can act on: the
    exception's own text is an httpx or engine message (#216). The log has
    the exception."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
        return "The voice for these parts was deleted."
    try:
        known = {v.get("id") for v in await app.state.engines.voices(voice[0])}
    except Exception:  # noqa: BLE001 -- an engine that is down says nothing here
        known = set()
    if known and voice[1] not in known:
        return "The voice for these parts was deleted."
    if isinstance(exc, EngineTooBigError):
        return f"{exc}."
    if isinstance(exc, (EngineUnreachableError, httpx.TransportError)):
        return "The speech engine isn't running."
    return "The speech engine couldn't make them."


async def make_pending(app: FastAPI, doc_id: str) -> None:
    """Makes the parts waiting for a voice, from the listener's position on,
    one at a time so that the part being listened to never waits long. A part
    that can't be made keeps the voice it had; after `GIVE_UP_AFTER` in a row the rest of that voice is
    left too. Stops for a book in the trash (`start_making` goes on when it
    is back)."""
    try:
        await _make_pending(app, doc_id)
    finally:
        _waiting.pop(doc_id, None)


async def _make_pending(app: FastAPI, doc_id: str) -> None:
    # A part that lands and gets another text after that loses its voice again.
    await text_checks.checked(doc_id)
    await later_packages.wait()
    tries: dict[tuple[str, Voice], int] = {}
    failed_in_a_row = 0
    while True:
        pending = (await asyncio.to_thread(mixed_voices.load_state, doc_id))["pending"]
        # After reading it: without its drive a book has none.
        if await asyncio.to_thread(audio_locations.is_away, get_docs_dir() / doc_id):
            await asyncio.sleep(AWAY_CHECK_S)
            continue
        if not pending or await _book_voice(app, doc_id) is None:
            # The last part a queued book waited for can be one made here.
            await app.state.scheduler.complete_if_finished(doc_id)
            return
        chunk_id = await _next_to_make(app, doc_id, pending)
        voice: Voice = (pending[chunk_id][0], pending[chunk_id][1])
        if voice[0] in card_later_engines():
            return  # the next start has the graphics card
        if app.state.engines.books_wait(voice[0]):
            _waiting[doc_id] = voice[0]
            await asyncio.sleep(5)
            continue
        _waiting.pop(doc_id, None)
        try:
            chunk = next((c for c in await mixed_voices.chunks_of(doc_id) if c["id"] == chunk_id), None)
            if chunk is None:
                await asyncio.to_thread(mixed_voices.give_up_sync, doc_id, voice, chunk_id)
                continue
            await _make(app, doc_id, chunk, voice)
            async with mixed_voices.lock(app):
                current = await _book_voice(app, doc_id)
                if current is None:
                    return
                landed, results = await mixed_voices.to_the_end(
                    mixed_voices.land_sync, doc_id, current, chunk_id, chunk.get("text_hash"), voice
                )
                await mixed_voices.sync_rows(app, doc_id, results)
                if landed:
                    failed_in_a_row = 0
                    continue
            wanted = (await asyncio.to_thread(mixed_voices.load_state, doc_id))["pending"].get(chunk_id)
            if wanted != list(voice):
                continue  # chosen differently meanwhile
            raise RuntimeError("the audio didn't match the part")
        except Exception as exc:  # noqa: BLE001
            n = tries.get((chunk_id, voice), 0)
            tries[chunk_id, voice] = n + 1
            _log.warning("making %s of %r in %r failed (%d)", chunk_id, doc_id, voice, n + 1, exc_info=n == 0)
            if not (get_docs_dir() / doc_id).is_dir():
                return
            if await asyncio.to_thread(audio_locations.is_away, get_docs_dir() / doc_id):
                continue  # waits for it
            engines = app.state.engines
            if lost_engine(exc) and engines.has_answered(voice[0]) and not await engines.wait_until_back(voice[0]):
                # Not started again (ADR 56): none of the others can be made either.
                n, failed_in_a_row = len(TRY_AGAIN_AFTER_S), GIVE_UP_AFTER
            if n < len(TRY_AGAIN_AFTER_S) and failed_in_a_row == 0:
                await asyncio.sleep(TRY_AGAIN_AFTER_S[n])
                continue
            failed_in_a_row += 1
            mixed_voices.errors(app)[doc_id] = await _why(app, exc, voice)
            everything = failed_in_a_row >= GIVE_UP_AFTER
            await asyncio.to_thread(mixed_voices.give_up_sync, doc_id, voice, None if everything else chunk_id)
            if everything:
                failed_in_a_row = 0


def start_making(app: FastAPI, doc_id: str, *, check: bool = False) -> None:
    """Has `make_pending` run, once more if it is already busy with this
    book: it may just have found nothing left to do. `check`: `mixed_voices.settle_doc`
    first."""
    tasks = getattr(app.state, "mixed_voices_tasks", None)
    if tasks is None:
        tasks = app.state.mixed_voices_tasks = {}
    if doc_id in tasks:
        tasks[doc_id][1] = True
        tasks[doc_id][2] |= check
        return

    async def run() -> None:
        try:
            while tasks[doc_id][1]:
                tasks[doc_id][1] = False
                if tasks[doc_id][2]:
                    tasks[doc_id][2] = False
                    await mixed_voices.settle_doc(app.state.db, doc_id)
                await make_pending(app, doc_id)
        except Exception:  # noqa: BLE001
            _log.warning("making parts of %r in another voice stopped", doc_id, exc_info=True)
        finally:
            del tasks[doc_id]

    def ended(_task: Any) -> None:
        if tasks.get(doc_id) is entry:  # cancelled before `run` began: no `finally`
            del tasks[doc_id]

    entry: list[Any] = [None, True, check]
    tasks[doc_id] = entry
    entry[0] = asyncio.create_task(run())
    app.state.background_tasks.add(entry[0])
    entry[0].add_done_callback(app.state.background_tasks.discard)
    entry[0].add_done_callback(ended)


async def resume(app: FastAPI) -> int:
    """At startup: goes on with the books that had parts to make. All books
    with a mix are checked: the app can have been stopped between moving a
    part's audio and writing its row."""
    def waiting() -> list[str]:
        return [p.parent.parent.name for p in get_docs_dir().glob("*/audio/mix.json")]

    docs = await asyncio.to_thread(waiting)
    for doc_id in docs:
        start_making(app, doc_id, check=True)
    return len(docs)
