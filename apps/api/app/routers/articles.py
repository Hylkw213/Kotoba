"""Web articles and feeds (#140, proof of concept).

`POST /api/articles` makes a document from a link.
`GET/POST /api/feeds`, `DELETE /api/feeds/{id}`, `POST /api/feeds/{id}/refresh`,
`GET /api/feeds/{id}/items`, `POST /api/feeds/{id}/items/{item_id}/document`.

The api does the fetching: the desktop's window can't reach the network
(ADR 0030). Nothing is fetched unless the user asks for it.
"""

from __future__ import annotations

import asyncio
import datetime
import re
import uuid
from collections.abc import Awaitable, Callable

import aiosqlite
import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response

from app.config import get_docs_dir
from app.db import Database, Reads
from app.models import ArticleCreate, Document, Feed, FeedItem
from app.routers.documents import _fetch_doc_row, _row_to_document, _start_at_body, create_document_from_source
from app.services import articles, feeds, web_fetch
from app.services.articles import Article, ArticleError
from app.services.extraction import delete_doc_dir
from app.services.feeds import FeedError
from app.services.web_fetch import FetchError

router = APIRouter(prefix="/api/articles", tags=["articles"])
feeds_router = APIRouter(prefix="/api/feeds", tags=["feeds"])

# One import at a time, so a double click can't add an article twice.
_import_lock = asyncio.Lock()


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _filename(title: str) -> str:
    name = " ".join(re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", title).split()).strip(". ")
    return f"{name[:120].strip() or 'Article'}.epub"


async def _find_existing(db: Reads, key: str) -> str | None:
    cur = await db.execute(
        "SELECT w.document_id FROM web_articles w JOIN documents d ON d.id = w.document_id "
        "WHERE (w.url_key = ? OR w.requested_key = ?) AND d.deleted_at IS NULL ORDER BY w.created_at DESC LIMIT 1",
        (key, key),
    )
    row = await cur.fetchone()
    return row["document_id"] if row else None


async def _document(db: Database, doc_id: str) -> Document:
    return _row_to_document(await _fetch_doc_row(db, doc_id), await _start_at_body(db))


async def _import(
    app: FastAPI, response: Response, url: str, load: Callable[[httpx.AsyncClient], Awaitable[Article]]
) -> Document:
    """The document for the article at `url`: the one there already is
    (200), or a new one (201)."""
    db: Database = app.state.db
    requested_key = web_fetch.url_key(url)
    async with _import_lock:
        if (existing := await _find_existing(db, requested_key)) is not None:
            response.status_code = 200
            return await _document(db, existing)
        try:
            async with web_fetch.new_client() as client:
                article = await load(client)
                key = web_fetch.url_key(article.url)
                if (existing := await _find_existing(db, key)) is not None:
                    response.status_code = 200
                    return await _document(db, existing)
                await articles.fetch_images(client, article)
        except (ArticleError, FetchError) as exc:
            raise HTTPException(422, str(exc)) from None

        doc_id = f"doc-{uuid.uuid4().hex[:12]}"
        doc_dir = get_docs_dir() / doc_id
        doc_dir.mkdir(parents=True, exist_ok=True)
        path = doc_dir / "source.epub"
        try:
            await asyncio.to_thread(articles.write_epub, article, path)
        except BaseException:
            delete_doc_dir(doc_dir)
            raise
        await create_document_from_source(
            app, doc_id=doc_id, doc_dir=doc_dir, stored_source_path=path, filename=_filename(article.title)
        )
        async with db.transaction() as tx:
            await tx.execute(
                "INSERT INTO web_articles (document_id, url, url_key, requested_key, created_at) VALUES (?, ?, ?, ?, ?)",
                (doc_id, article.url, key, requested_key, _now()),
            )
        return await _document(db, doc_id)


@router.post("", response_model=Document, status_code=201)
async def create_article(body: ArticleCreate, request: Request, response: Response) -> Document:
    try:
        url = web_fetch.clean_url(body.url)
    except FetchError as exc:
        raise HTTPException(422, str(exc)) from None
    return await _import(request.app, response, url, lambda client: articles.fetch_article(client, url))


_FEED_SQL = "SELECT f.*, (SELECT COUNT(*) FROM feed_items i WHERE i.feed_id = f.id) AS item_count FROM feeds f"


def _row_to_feed(row: aiosqlite.Row) -> Feed:
    return Feed(**{k: row[k] for k in Feed.model_fields})


async def _get_feed(db: Reads, feed_id: str) -> Feed:
    cur = await db.execute(f"{_FEED_SQL} WHERE f.id = ?", (feed_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "feed not found")
    return _row_to_feed(row)


async def _load(url: str) -> feeds.ParsedFeed:
    try:
        async with web_fetch.new_client() as client:
            return await feeds.load_feed(client, url)
    except (FeedError, FetchError) as exc:
        raise HTTPException(422, str(exc)) from None


@feeds_router.get("", response_model=list[Feed])
async def list_feeds(request: Request) -> list[Feed]:
    cur = await request.app.state.db.execute(f"{_FEED_SQL} ORDER BY f.title COLLATE NOCASE, f.id")
    return [_row_to_feed(r) for r in await cur.fetchall()]


@feeds_router.post("", response_model=Feed, status_code=201)
async def add_feed(body: ArticleCreate, request: Request, response: Response) -> Feed:
    db: Database = request.app.state.db
    try:
        url = web_fetch.clean_url(body.url)
    except FetchError as exc:
        raise HTTPException(422, str(exc)) from None
    parsed = await _load(url)
    now = _now()
    feed_id = uuid.uuid4().hex
    async with db.transaction() as tx:
        cur = await tx.execute("SELECT id FROM feeds WHERE url = ?", (parsed.url,))
        existing = await cur.fetchone()
        if existing is None:
            await tx.execute(
                "INSERT INTO feeds (id, url, title, site_url, added_at, refreshed_at) VALUES (?, ?, ?, ?, ?, ?)",
                (feed_id, parsed.url, parsed.title, parsed.site_url, now, now),
            )
            await feeds.store_items(tx, feed_id, parsed, now)
        else:
            feed_id = existing["id"]
            response.status_code = 200
    return await _get_feed(db, feed_id)


@feeds_router.delete("/{feed_id}", status_code=204)
async def delete_feed(feed_id: str, request: Request) -> None:
    """Documents made from its items stay."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await _get_feed(tx, feed_id)
        await tx.execute("DELETE FROM feeds WHERE id = ?", (feed_id,))


@feeds_router.post("/{feed_id}/refresh", response_model=Feed)
async def refresh_feed(feed_id: str, request: Request) -> Feed:
    db: Database = request.app.state.db
    feed = await _get_feed(db, feed_id)
    parsed = await _load(feed.url)
    now = _now()
    async with db.transaction() as tx:
        await _get_feed(tx, feed_id)  # it may have been removed meanwhile
        await tx.execute(
            "UPDATE feeds SET title = ?, site_url = ?, refreshed_at = ? WHERE id = ?",
            (parsed.title, parsed.site_url, now, feed_id),
        )
        await feeds.store_items(tx, feed_id, parsed, now)
    return await _get_feed(db, feed_id)


@feeds_router.get("/{feed_id}/items", response_model=list[FeedItem])
async def list_feed_items(feed_id: str, request: Request) -> list[FeedItem]:
    db: Database = request.app.state.db
    await _get_feed(db, feed_id)
    cur = await db.execute(
        "SELECT i.*, (SELECT w.document_id FROM web_articles w JOIN documents d ON d.id = w.document_id "
        "WHERE i.url_key IS NOT NULL AND (w.url_key = i.url_key OR w.requested_key = i.url_key) "
        "AND d.deleted_at IS NULL LIMIT 1) AS document_id FROM feed_items i WHERE i.feed_id = ? "
        "ORDER BY COALESCE(i.published_at, i.first_seen_at) DESC, i.rowid",
        (feed_id,),
    )
    return [FeedItem(**{k: r[k] for k in FeedItem.model_fields}) for r in await cur.fetchall()]


@feeds_router.post("/{feed_id}/items/{item_id}/document", response_model=Document, status_code=201)
async def create_document_from_item(feed_id: str, item_id: str, request: Request, response: Response) -> Document:
    db: Database = request.app.state.db
    feed = await _get_feed(db, feed_id)
    cur = await db.execute("SELECT * FROM feed_items WHERE feed_id = ? AND id = ?", (feed_id, item_id))
    item = await cur.fetchone()
    if item is None:
        raise HTTPException(404, "this item is no longer in the feed")
    url = item["url"]
    if url is None:
        raise HTTPException(422, "This item has no link to an article.")

    async def load(client: httpx.AsyncClient) -> Article:
        if item["content_html"]:
            return await asyncio.to_thread(
                articles.article_from_html, item["content_html"], url=url, title=item["title"],
                author=item["author"], site=feed.title, date=(item["published_at"] or "")[:10] or None,
            )
        article = await articles.fetch_article(client, url)
        # Without the site's name behind it, as a page's own title often has.
        articles.set_title(article, item["title"])
        return article

    return await _import(request.app, response, url, load)
