"""The "Read next" list (`services/next_books.py`): `GET /api/read-next`,
`PUT /api/read-next/order`, `PUT/DELETE /api/read-next/items/{doc_id}`.
Every answer is the whole list."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.db import Database
from app.json_body import StrictJSONRoute
from app.models import IdList, ReadNext
from app.services import next_books as svc
from app.services.documents import fetch_doc_row
from app.services.events import GLOBAL_TOPIC

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/read-next", tags=["read-next"])


async def _changed(request: Request) -> ReadNext:
    await request.app.state.bus.publish(GLOBAL_TOPIC, "read_next.changed", {})
    return ReadNext(document_ids=await svc.listed(request.app.state.db))


@router.get("", response_model=ReadNext)
async def get_read_next(request: Request) -> ReadNext:
    return ReadNext(document_ids=await svc.listed(request.app.state.db))


@router.put("/order", response_model=ReadNext)
async def reorder_read_next(body: IdList, request: Request) -> ReadNext:
    """Books that aren't listed keep their place."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await svc.reorder_tx(tx, body.ids)
    return await _changed(request)


@router.put("/items/{doc_id}", response_model=ReadNext)
async def put_read_next(
    doc_id: str, request: Request, position: Annotated[int | None, Query(ge=0)] = None
) -> ReadNext:
    """Adds the book at `position` (0 = first; at the end without one), or
    moves it there."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await fetch_doc_row(tx, doc_id)
        await svc.put_tx(tx, doc_id, position)
    return await _changed(request)


@router.delete("/items/{doc_id}", response_model=ReadNext)
async def remove_read_next(doc_id: str, request: Request) -> ReadNext:
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await svc.remove_tx(tx, doc_id)
    return await _changed(request)
