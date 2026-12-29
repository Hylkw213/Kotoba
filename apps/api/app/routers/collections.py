"""Collections (user shelves): `GET/POST /api/collections`,
`PATCH/DELETE /api/collections/{id}`, `PUT /api/collections/order`,
`PUT/DELETE /api/collections/{id}/items/{doc_id}`,
`PUT /api/collections/{id}/order` (the books in it).

Deleting a collection never deletes books. Trashing a book keeps its
`collection_items` rows; every listing filters on `documents.deleted_at`, so
the book is back in its collections on restore. Each document in
`GET /api/docs` carries `collection_ids`.
"""

from __future__ import annotations

import unicodedata
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response

from app.db import Database, Reads
from app.models import Collection, CollectionCreate, CollectionUpdate, IdList
from app.services import library_sync
from app.services.documents import fetch_doc_row
from app.services.events import GLOBAL_TOPIC
from app.services.own_order import reordered
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/collections", tags=["collections"])


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _clean(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise HTTPException(422, "name must not be empty")
    return name[:100]


async def _check_free(tx: Reads, name: str, but: str | None = None) -> None:
    """409 when another collection has this name, no matter the case or how
    an é is stored. In the write's own transaction, so of two at the same
    moment one wins. Collections that shared a name before this keep it."""

    def key(text: str) -> str:
        return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())

    cur = await tx.execute("SELECT id, name FROM collections")
    for c in await cur.fetchall():
        if c["id"] != but and key(c["name"]) == key(name):
            raise HTTPException(409, f"You already have a collection called “{c['name']}”.")


async def _list(db: Reads) -> list[Collection]:
    cur = await db.execute("SELECT * FROM collections ORDER BY sort_order, created_at, id")
    cols = await cur.fetchall()
    cur = await db.execute(
        "SELECT ci.collection_id, ci.document_id FROM collection_items ci "
        "JOIN documents d ON d.id = ci.document_id WHERE d.deleted_at IS NULL "
        "ORDER BY ci.sort_order, ci.added_at, ci.document_id"
    )
    items: dict[str, list[str]] = {}
    for r in await cur.fetchall():
        items.setdefault(r["collection_id"], []).append(r["document_id"])
    return [
        Collection(
            id=c["id"],
            name=c["name"],
            sort_order=c["sort_order"],
            created_at=c["created_at"],
            book_count=len(items.get(c["id"], [])),
            document_ids=items.get(c["id"], []),
        )
        for c in cols
    ]


async def _get(db: Reads, cid: str) -> Collection:
    for c in await _list(db):
        if c.id == cid:
            return c
    raise HTTPException(404, "collection not found")


async def _changed(request: Request) -> None:
    await request.app.state.bus.publish(GLOBAL_TOPIC, "collections.changed", {})
    library_sync.tidy_soon(request.app)  # its books may belong in another folder now


async def _require(db: Reads, cid: str) -> None:
    cur = await db.execute("SELECT 1 FROM collections WHERE id = ?", (cid,))
    if await cur.fetchone() is None:
        raise HTTPException(404, "collection not found")


@router.get("", response_model=list[Collection])
async def list_collections(request: Request) -> list[Collection]:
    return await _list(request.app.state.db)


@router.post("", response_model=Collection, status_code=201)
async def create_collection(body: CollectionCreate, request: Request) -> Collection:
    db: Database = request.app.state.db
    name = _clean(body.name)
    async with db.transaction() as tx:
        await _check_free(tx, name)
        cur = await tx.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM collections")
        order = (await cur.one())[0]
        cid = uuid.uuid4().hex
        await tx.execute(
            "INSERT INTO collections (id, name, sort_order, created_at) VALUES (?, ?, ?, ?)",
            (cid, name, order, _now()),
        )
    await _changed(request)
    return await _get(db, cid)


@router.put("/order", response_model=list[Collection])
async def reorder_collections(body: IdList, request: Request) -> list[Collection]:
    """Ids not listed keep their relative order after the listed ones."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        existing = [c.id for c in await _list(tx)]
        wanted = [i for i in dict.fromkeys(body.ids) if i in set(existing)]
        final = wanted + [i for i in existing if i not in set(wanted)]
        for n, cid in enumerate(final):
            await tx.execute("UPDATE collections SET sort_order = ? WHERE id = ?", (n, cid))
    await _changed(request)
    return await _list(db)


@router.put("/{collection_id}/order", response_model=Collection)
async def reorder_items(collection_id: str, body: IdList, request: Request) -> Collection:
    """The listed books change places among themselves; the others (hidden by
    a filter, in the trash) keep theirs."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await _require(tx, collection_id)
        cur = await tx.execute(
            "SELECT document_id FROM collection_items WHERE collection_id = ? ORDER BY sort_order, added_at, document_id",
            (collection_id,),
        )
        for n, doc_id in enumerate(reordered([r["document_id"] for r in await cur.fetchall()], body.ids)):
            await tx.execute(
                "UPDATE collection_items SET sort_order = ? WHERE collection_id = ? AND document_id = ?",
                (n, collection_id, doc_id),
            )
    # Not `_changed`: the order moves no files.
    await request.app.state.bus.publish(GLOBAL_TOPIC, "collections.changed", {})
    return await _get(db, collection_id)


@router.patch("/{collection_id}", response_model=Collection)
async def rename_collection(collection_id: str, body: CollectionUpdate, request: Request) -> Collection:
    db: Database = request.app.state.db
    name = _clean(body.name)
    async with db.transaction() as tx:
        await _require(tx, collection_id)
        await _check_free(tx, name, but=collection_id)
        await tx.execute("UPDATE collections SET name = ? WHERE id = ?", (name, collection_id))
    await _changed(request)
    return await _get(db, collection_id)


@router.delete("/{collection_id}", status_code=204)
async def delete_collection(collection_id: str, request: Request) -> Response:
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await _require(tx, collection_id)
        await tx.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
    await _changed(request)
    return Response(status_code=204)


@router.put("/{collection_id}/items/{doc_id}", response_model=Collection)
async def add_item(collection_id: str, doc_id: str, request: Request) -> Collection:
    """Idempotent. Appends at the end of the shelf."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await _require(tx, collection_id)
        await fetch_doc_row(tx, doc_id)
        cur = await tx.execute(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM collection_items WHERE collection_id = ?",
            (collection_id,),
        )
        order = (await cur.one())[0]
        await tx.execute(
            "INSERT OR IGNORE INTO collection_items (collection_id, document_id, sort_order, added_at) "
            "VALUES (?, ?, ?, ?)",
            (collection_id, doc_id, order, _now()),
        )
    await _changed(request)
    return await _get(db, collection_id)


@router.delete("/{collection_id}/items/{doc_id}", response_model=Collection)
async def remove_item(collection_id: str, doc_id: str, request: Request) -> Collection:
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await _require(tx, collection_id)
        await tx.execute(
            "DELETE FROM collection_items WHERE collection_id = ? AND document_id = ?",
            (collection_id, doc_id),
        )
    await _changed(request)
    return await _get(db, collection_id)
