"""`/api/generation` -- the explicit generation queue's HTTP surface (spec
section A4): a thin wrapper around `app/services/generation.py`, which
owns every read/write and the `GenerationState` assembly. Every mutation
here returns the full fresh `GenerationState` (never a bare ack), so the
client never needs a follow-up `GET`, and publishes `generation.queue` on
the global SSE topic the same way `engine.status` already does -- see
`services/generation.py::refresh_and_publish`. A queued document finishing
generation on its own publishes the same event through a different path
(`Scheduler.add_completion_listener` -> `services/generation.py::
handle_doc_complete`, wired in `app/startup.py`'s lifespan), not through this
router at all.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.models import GenerationState
from app.services.documents import fetch_doc_row
from app.services import generation
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/generation", tags=["generation"])


class EnqueueRequest(BaseModel):
    doc_id: str
    # None (the default) appends to the end ("Download audiobook");
    # 0 is "Generate next". See `services/generation.py::enqueue`.
    position: int | None = None
    # True prepares only from the reading position on, False the whole book.
    # None: the whole book, or as it was for one already in the queue.
    from_position: bool | None = None


class EnqueueBatchRequest(BaseModel):
    doc_ids: list[str]
    # None appends the not-yet-queued ids in order; 0 puts them first.
    # See `services/generation.py::enqueue_many`.
    position: int | None = None
    # As in `EnqueueRequest`, each book from its own position.
    from_position: bool | None = None


class PausedRequest(BaseModel):
    paused: bool


class ReorderRequest(BaseModel):
    doc_ids: list[str]


@router.get("", response_model=GenerationState)
async def get_generation(request: Request) -> GenerationState:
    return await generation.queue_state(request.app)


@router.post("/queue", response_model=GenerationState)
async def enqueue_generation(body: EnqueueRequest, request: Request) -> GenerationState:
    # 404 on an unknown/soft-deleted doc, same as `routers/audio.py`'s
    # endpoints -- reused rather than duplicated (see that router).
    await fetch_doc_row(request.app.state.db, body.doc_id)
    await generation.enqueue(request.app, body.doc_id, body.position, from_position=body.from_position)
    return await generation.refresh_and_publish(request.app)


@router.post("/queue/batch", response_model=GenerationState)
async def enqueue_generation_batch(body: EnqueueBatchRequest, request: Request) -> GenerationState:
    # No 404 for unknown/trashed/not-ready ids, deliberately: a batch from a
    # stale multi-select skips them (see `enqueue_many`).
    await generation.enqueue_many(request.app, body.doc_ids, body.position, from_position=body.from_position)
    return await generation.refresh_and_publish(request.app)


@router.post("/now/{doc_id}", response_model=GenerationState)
async def prepare_generation_now(doc_id: str, request: Request) -> GenerationState:
    """The Queue page's "Prepare now": first in the queue, also before the
    book being listened to, which keeps its buffer."""
    await fetch_doc_row(request.app.state.db, doc_id)
    await generation.prepare_now(request.app, doc_id)
    return await generation.refresh_and_publish(request.app)


@router.put("/paused", response_model=GenerationState)
async def set_generation_paused(body: PausedRequest, request: Request) -> GenerationState:
    """"Pause all downloads" / resume. Persisted as `settings.downloads_
    paused`; live playback synthesis is unaffected."""
    await generation.set_paused(request.app, body.paused)
    return await generation.refresh_and_publish(request.app)


@router.delete("/queue/{doc_id}", response_model=GenerationState)
async def dequeue_generation(doc_id: str, request: Request) -> GenerationState:
    await fetch_doc_row(request.app.state.db, doc_id)
    await generation.dequeue(request.app, doc_id)
    return await generation.refresh_and_publish(request.app)


@router.post("/retry/{doc_id}", response_model=GenerationState)
async def retry_generation(doc_id: str, request: Request) -> GenerationState:
    """Re-arms the book's failed chunks (the Queue page's "Retry")."""
    await fetch_doc_row(request.app.state.db, doc_id)
    await generation.retry_failed(request.app, doc_id)
    return await generation.refresh_and_publish(request.app)


@router.post("/order", response_model=GenerationState)
async def reorder_generation(body: ReorderRequest, request: Request) -> GenerationState:
    # No per-id 404 here, deliberately: `services/generation.py::reorder`
    # already treats an unknown/not-currently-queued id as "ignore it"
    # (see its docstring) rather than an error -- a client reordering a
    # slightly-stale snapshot of the queue shouldn't get a 404 for a book
    # that was removed from the queue a moment ago.
    await generation.reorder(request.app, body.doc_ids)
    return await generation.refresh_and_publish(request.app)
