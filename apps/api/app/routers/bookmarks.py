"""Bookmarks and notes: `GET/POST /api/docs/{id}/bookmarks`,
`PATCH/DELETE /api/bookmarks/{id}`, and `GET /api/bookmarks` (every book,
for the phone's sync). See `services/bookmarks.py` for the anchoring rules.

Sync model (phone, offline-first): ids are client uuids; POST of an existing
id is an upsert and PATCH/POST are last-write-wins on `updated_at` (a stale
client write is ignored and the stored row returned); DELETE is soft and
idempotent. `?updated_since=<iso>` lists everything WRITTEN since (server-clock
`synced_at >= iso`, inclusive: re-delivery is harmless), deleted rows included
(they carry `deleted_at`); without it only live rows come back. Clients keep
the max `synced_at` they have seen as their cursor; `updated_at` is only for
last-write-wins and may come from a skewed client clock.
"""

from __future__ import annotations

import uuid
from typing import Any

import aiosqlite
from fastapi import APIRouter, HTTPException, Request, Response

from app.config import get_docs_dir
from app.db import Database, Reads, Transaction
from app.models import Bookmark, BookmarkCreate, BookmarkUpdate
from app.services.documents import fetch_doc_row
from app.services import bookmarks as svc
from app.routers.phone import REMOTE_TOPIC
from app.services.events import GLOBAL_TOPIC
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, tags=["bookmarks"])


def _row(row: aiosqlite.Row) -> Bookmark:
    return Bookmark(
        id=row["id"],
        document_id=row["document_id"],
        sentence_id=row["sentence_id"],
        offset_s=row["offset_s"],
        end_sentence_id=row["end_sentence_id"],
        quote=row["quote"],
        chapter_title=row["chapter_title"],
        note=row["note"],
        lost=bool(row["lost"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        deleted_at=row["deleted_at"],
        synced_at=row["synced_at"],
    )


async def _list(db: Reads, doc_id: str | None, updated_since: str | None) -> list[Bookmark]:
    where, params = [], []
    if doc_id is not None:
        where.append("b.document_id = ?")
        params.append(doc_id)
    else:
        where.append("d.deleted_at IS NULL")
    if updated_since:
        since = svc.normalize_ts(updated_since)
        if since is None:
            raise HTTPException(422, "updated_since must be an ISO timestamp")
        where.append("b.synced_at >= ?")
        params.append(since)
    else:
        where.append("b.deleted_at IS NULL")
    cur = await db.execute(
        "SELECT b.* FROM bookmarks b JOIN documents d ON d.id = b.document_id WHERE "
        + " AND ".join(where)
        + " ORDER BY b.created_at, b.id",
        params,
    )
    return [_row(r) for r in await cur.fetchall()]


def _range_end(sentences: list[svc.Sent], start_id: str, end_id: str | None) -> str | None:
    """`end_id` if it is a valid range end after `start_id`, else None (a point)."""
    if not end_id or end_id == start_id:
        return None
    idx = svc._index(sentences)
    i, j = idx.get(start_id), idx.get(end_id)
    if i is None or j is None or j <= i or j - i >= svc.MAX_RANGE_SENTENCES:
        return None
    return end_id


def _ts_or_now(value: str | None, name: str, now: str) -> str:
    """Absent -> `now`; present but unparseable -> 422 (never silently "now",
    which would win last-write-wins)."""
    if value is None:
        return now
    ts = svc.normalize_ts(value)
    if ts is None:
        raise HTTPException(422, f"{name} must be an ISO timestamp")
    return ts


async def _changed(request: Request, bm: Bookmark) -> None:
    payload = {"doc_id": bm.document_id, "id": bm.id}
    bus = request.app.state.bus
    await bus.publish(GLOBAL_TOPIC, "bookmarks.changed", payload)
    # Also live to the phone's open `GET /api/phone/remote` stream (via the
    # desktop proxy): it re-pulls `GET /api/bookmarks?updated_since=<cursor>`.
    await bus.publish(REMOTE_TOPIC, "bookmarks.changed", payload)


@router.get("/api/bookmarks", response_model=list[Bookmark])
async def list_all_bookmarks(request: Request, updated_since: str | None = None) -> list[Bookmark]:
    return await _list(request.app.state.db, None, updated_since)


@router.get("/api/docs/{doc_id}/bookmarks", response_model=list[Bookmark])
async def list_bookmarks(doc_id: str, request: Request, updated_since: str | None = None) -> list[Bookmark]:
    db: Database = request.app.state.db
    await fetch_doc_row(db, doc_id)
    return await _list(db, doc_id, updated_since)


async def _get_one(tx: Transaction, bookmark_id: str) -> aiosqlite.Row:
    """A bookmark this transaction has just written."""
    return await (await tx.execute("SELECT * FROM bookmarks WHERE id = ?", (bookmark_id,))).one()


async def _get(db: Reads, bookmark_id: str) -> aiosqlite.Row | None:
    cur = await db.execute("SELECT * FROM bookmarks WHERE id = ?", (bookmark_id,))
    return await cur.fetchone()


@router.post("/api/docs/{doc_id}/bookmarks", response_model=Bookmark, status_code=201)
async def create_bookmark(doc_id: str, body: BookmarkCreate, request: Request, response: Response) -> Bookmark:
    db: Database = request.app.state.db
    await fetch_doc_row(db, doc_id)
    sentences = svc.load_sentences(get_docs_dir() / doc_id)
    desc = svc.describe(sentences, body.sentence_id, body.end_sentence_id) if sentences else None
    now = svc.now_iso()
    created = _ts_or_now(body.created_at, "created_at", now)
    updated = _ts_or_now(body.updated_at, "updated_at", now)
    note = (body.note or "").strip() or None
    bid = body.id or uuid.uuid4().hex

    async with db.transaction() as tx:
        existing = await _get(tx, bid)
        if existing is not None and existing["document_id"] != doc_id:
            raise HTTPException(409, "bookmark id belongs to another book")
        if existing is not None and updated <= existing["updated_at"]:
            response.status_code = 200
            return _row(existing)

        lost = 0
        if sentences and desc is not None:
            quote, ctx, chapter = desc
            end_id = _range_end(sentences, body.sentence_id, body.end_sentence_id)
        elif sentences:  # text is readable but the id isn't in it
            if existing is None:
                raise HTTPException(422, f"sentence {body.sentence_id!r} not found in this book")
            # Upsert of a stale anchor (e.g. an offline phone): keep the row, flag it lost.
            lost = 1
            quote = svc._norm(body.quote or "") or existing["quote"]
            ctx, chapter = svc.context_hash(quote, None), body.chapter_title or existing["chapter_title"]
            end_id = body.end_sentence_id
        else:
            quote = svc._norm(body.quote or "")
            if not quote:
                raise HTTPException(409, "book text is not available and no quote was given")
            ctx, chapter, end_id = svc.context_hash(quote, None), body.chapter_title, body.end_sentence_id

        # Atomic: a concurrent duplicate first-post loses the INSERT and falls
        # through to the guarded UPDATE instead of raising IntegrityError.
        cur = await tx.execute(
            "INSERT INTO bookmarks (id, document_id, sentence_id, offset_s, end_sentence_id, quote, "
            "context_hash, chapter_title, note, lost, created_at, updated_at, synced_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO NOTHING",
            (bid, doc_id, body.sentence_id, body.offset_s, end_id, quote, ctx, chapter, note, lost, created, updated, svc.now_iso()),
        )
        if cur.rowcount != 1:
            response.status_code = 200
            cur = await tx.execute(
                "UPDATE bookmarks SET sentence_id = ?, end_sentence_id = ?, offset_s = ?, quote = ?, "
                "context_hash = ?, chapter_title = ?, note = ?, lost = ?, updated_at = ?, synced_at = ?, deleted_at = NULL "
                "WHERE id = ? AND document_id = ? AND updated_at < ?",
                (body.sentence_id, end_id, body.offset_s, quote, ctx, chapter, note, lost, updated, svc.now_iso(),
                 bid, doc_id, updated),
            )
            if cur.rowcount != 1:  # lost a race to a newer write
                current = await _get(tx, bid)
                if current is None or current["document_id"] != doc_id:
                    raise HTTPException(409, "bookmark id belongs to another book")
                return _row(current)
        bm = _row(await _get_one(tx, bid))
    await _changed(request, bm)
    return bm


@router.patch("/api/bookmarks/{bookmark_id}", response_model=Bookmark)
async def update_bookmark(bookmark_id: str, body: BookmarkUpdate, request: Request) -> Bookmark:
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        row = await _get(tx, bookmark_id)
        if row is None:
            raise HTTPException(404, f"bookmark {bookmark_id!r} not found")
        updated = _ts_or_now(body.updated_at, "updated_at", svc.now_iso())
        if updated <= row["updated_at"]:
            return _row(row)  # stale write: last write wins
        sets = ["updated_at = ?", "synced_at = ?"]
        params: list[Any] = [updated, svc.now_iso()]
        fields = body.model_fields_set
        if "note" in fields:
            sets.append("note = ?")
            params.append((body.note or "").strip() or None)
        if body.offset_s is not None:
            sets.append("offset_s = ?")
            params.append(body.offset_s)
        if row["deleted_at"] is not None:
            sets.append("deleted_at = NULL")  # an edit newer than the delete revives it
        await tx.execute(f"UPDATE bookmarks SET {', '.join(sets)} WHERE id = ?", (*params, bookmark_id))
        bm = _row(await _get_one(tx, bookmark_id))
    await _changed(request, bm)
    return bm


@router.delete("/api/bookmarks/{bookmark_id}", status_code=204)
async def delete_bookmark(bookmark_id: str, request: Request, deleted_at: str | None = None) -> Response:
    db: Database = request.app.state.db
    now = _ts_or_now(deleted_at, "deleted_at", svc.now_iso())
    async with db.transaction() as tx:
        row = await _get(tx, bookmark_id)
        if row is None or row["deleted_at"] is not None:
            return Response(status_code=204)  # idempotent: a retried sync delete
        if now <= row["updated_at"]:
            return Response(status_code=204)  # edited after the delete: keep it
        await tx.execute("UPDATE bookmarks SET deleted_at = ?, updated_at = ?, synced_at = ? WHERE id = ?",
            (now, now, svc.now_iso(), bookmark_id),)
        bm = _row(await _get_one(tx, bookmark_id))
    await _changed(request, bm)
    return Response(status_code=204)
