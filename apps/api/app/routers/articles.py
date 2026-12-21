"""Web articles (#140, proof of concept).

`POST /api/articles` makes a document from a link.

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
from app.models import ArticleCreate, Document
from app.routers.documents import _fetch_doc_row, _row_to_document, _start_at_body, create_document_from_source
from app.services import articles, web_fetch
from app.services.articles import Article, ArticleError
from app.services.extraction import delete_doc_dir
from app.services.web_fetch import FetchError

router = APIRouter(prefix="/api/articles", tags=["articles"])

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
