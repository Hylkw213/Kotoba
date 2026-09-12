"""`/api/docs` — upload, list, fetch, delete, settings/position, text/chunks.

Extraction itself lives in `app/services/extraction.py`; this router just
validates the upload, writes `source.pdf`, inserts the `documents` row, and
kicks off extraction as a background task.
"""

from __future__ import annotations

import datetime
import uuid
from pathlib import Path

import aiosqlite
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response

from app.config import get_docs_dir
from app.models import ChunksResponse, Document, DocumentSettingsUpdate, PositionUpdate
from app.services import audio_store
from app.services.background import track_acquire, track_background
from app.services.extraction import delete_doc_dir, run_extraction

router = APIRouter(prefix="/api/docs", tags=["documents"])

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _row_to_document(row: aiosqlite.Row) -> Document:
    return Document(
        id=row["id"],
        title=row["title"],
        filename=row["filename"],
        page_count=row["page_count"],
        status=row["status"],
        error=row["error"],
        created_at=row["created_at"],
        engine_id=row["engine_id"],
        voice_id=row["voice_id"],
        speed=row["speed"],
        skip_captions=bool(row["skip_captions"]),
        skip_footnotes=bool(row["skip_footnotes"]),
        skip_tables=bool(row["skip_tables"]),
        position_sentence_id=row["position_sentence_id"],
        position_offset_s=row["position_offset_s"],
        total_words=row["total_words"],
    )


async def _fetch_doc_row(db: aiosqlite.Connection, doc_id: str) -> aiosqlite.Row:
    cur = await db.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, f"document {doc_id!r} not found")
    return row


def _track_background(request: Request, coro) -> None:
    track_background(request, coro)


@router.post("", response_model=Document, status_code=201)
async def upload_document(request: Request, file: UploadFile = File(...)) -> Document:
    filename = file.filename or "upload.pdf"
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(400, "only PDF uploads are supported")

    doc_id = f"doc-{uuid.uuid4().hex[:12]}"
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = doc_dir / "source.pdf"

    size = 0
    try:
        with pdf_path.open("wb") as out:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "file too large (max 200 MB)")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "empty file")
        if pdf_path.read_bytes()[:5] != b"%PDF-":
            raise HTTPException(400, "not a valid PDF")
    except HTTPException:
        delete_doc_dir(doc_dir)
        raise
    finally:
        await file.close()

    title = Path(filename).stem or "Untitled"
    now = _now_iso()
    db: aiosqlite.Connection = request.app.state.db
    await db.execute(
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?, ?, ?, 'uploaded', ?)",
        (doc_id, title, filename, now),
    )
    await db.commit()

    _track_background(
        request,
        run_extraction(
            db=db,
            bus=request.app.state.bus,
            doc_id=doc_id,
            doc_dir=doc_dir,
            pdf_path=pdf_path,
            opts_dict={},
        ),
    )

    row = await _fetch_doc_row(db, doc_id)
    return _row_to_document(row)


@router.get("", response_model=list[Document])
async def list_documents(request: Request) -> list[Document]:
    db: aiosqlite.Connection = request.app.state.db
    cur = await db.execute("SELECT * FROM documents ORDER BY created_at DESC")
    rows = await cur.fetchall()
    return [_row_to_document(r) for r in rows]


@router.get("/{doc_id}", response_model=Document)
async def get_document(doc_id: str, request: Request) -> Document:
    db: aiosqlite.Connection = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
    return _row_to_document(row)


@router.delete("/{doc_id}", status_code=204)
async def delete_document(doc_id: str, request: Request) -> Response:
    db: aiosqlite.Connection = request.app.state.db
    await _fetch_doc_row(db, doc_id)  # 404 if missing
    await db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    await db.execute("DELETE FROM jobs WHERE doc_id = ?", (doc_id,))
    await db.execute("DELETE FROM chunk_audio WHERE doc_id = ?", (doc_id,))
    await db.commit()
    delete_doc_dir(get_docs_dir() / doc_id)
    request.app.state.scheduler.invalidate_doc(doc_id)
    return Response(status_code=204)


@router.get("/{doc_id}/text")
async def get_document_text(doc_id: str, request: Request) -> Response:
    db: aiosqlite.Connection = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
    text_path = get_docs_dir() / doc_id / "text.json"
    if not text_path.exists():
        raise HTTPException(409, f"document {doc_id!r} is not ready yet (status={row['status']!r})")
    return Response(content=text_path.read_bytes(), media_type="application/json")


@router.get("/{doc_id}/chunks", response_model=ChunksResponse)
async def get_document_chunks(doc_id: str, request: Request) -> ChunksResponse:
    db: aiosqlite.Connection = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
    chunks_path = get_docs_dir() / doc_id / "chunks.json"
    if not chunks_path.exists():
        raise HTTPException(409, f"document {doc_id!r} is not ready yet (status={row['status']!r})")
    import json

    chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
    readiness = await audio_store.readiness_map(
        db, doc_id, chunks, row["engine_id"], row["voice_id"], row["speed"]
    )
    return ChunksResponse(chunks=chunks, readiness=readiness)


@router.patch("/{doc_id}/settings", response_model=Document)
async def update_document_settings(
    doc_id: str, update: DocumentSettingsUpdate, request: Request
) -> Document:
    db: aiosqlite.Connection = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)

    engines_mgr = request.app.state.engines
    target_engine_id = update.engine_id if update.engine_id is not None else row["engine_id"]

    if update.engine_id is not None and update.engine_id not in engines_mgr.configs:
        raise HTTPException(400, f"unknown engine {update.engine_id!r}")

    if update.voice_id is not None:
        if not target_engine_id:
            raise HTTPException(400, "cannot set voice_id without an engine_id")
        try:
            voices = await engines_mgr.voices(target_engine_id)
        except KeyError:
            raise HTTPException(400, f"unknown engine {target_engine_id!r}")
        if voices and not any(v["id"] == update.voice_id for v in voices):
            raise HTTPException(400, f"unknown voice {update.voice_id!r} for engine {target_engine_id!r}")

    fields: dict[str, object] = {}
    for name in ("engine_id", "voice_id", "skip_captions", "skip_footnotes", "skip_tables"):
        value = getattr(update, name)
        if value is not None:
            fields[name] = int(value) if isinstance(value, bool) else value
    if update.speed is not None:
        # Speed is quantized to 0.1 (0.8-3.0 per the plan); cached audio is
        # keyed by this rendered string (`audio_store.speed_key`), so every
        # write path must agree on the same rounding.
        fields["speed"] = round(max(0.8, min(3.0, update.speed)), 1)

    if fields:
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        await db.execute(
            f"UPDATE documents SET {set_clause} WHERE id = ?", (*fields.values(), doc_id)
        )
        await db.commit()

    row = await _fetch_doc_row(db, doc_id)
    doc = _row_to_document(row)

    if doc.engine_id:
        # Acquiring a (possibly cold) engine can take a while (first-run
        # download, MIOpen warm-up) — don't block the PATCH response on it;
        # the frontend watches `engine.status` for load progress instead.
        track_acquire(request, doc.engine_id)
        scheduler = request.app.state.scheduler
        scheduler.touch(doc_id)
        scheduler.retarget(doc_id)

    return doc


@router.put("/{doc_id}/position", response_model=Document)
async def update_document_position(
    doc_id: str, update: PositionUpdate, request: Request
) -> Document:
    db: aiosqlite.Connection = request.app.state.db
    await _fetch_doc_row(db, doc_id)
    await db.execute(
        "UPDATE documents SET position_sentence_id = ?, position_offset_s = ? WHERE id = ?",
        (update.position_sentence_id, update.position_offset_s, doc_id),
    )
    await db.commit()
    row = await _fetch_doc_row(db, doc_id)
    return _row_to_document(row)
