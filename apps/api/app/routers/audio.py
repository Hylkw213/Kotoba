"""`GET .../audio/{chunk_id}.opus|.json` and the `synthesis/*` control
endpoints, per the pinned M3 API contract.

Readiness for a chunk is decided by `audio_store.status()` (the on-disk
file + text_hash check — ground truth, robust to restarts) for the 200 vs
not-ready branch; the `chunk_audio` DB row supplies the finer-grained
`pending`/`synthesizing`/`failed` distinction for the 404 body and the 410
(gave up) branch.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from app.config import get_docs_dir
from app.routers.documents import _fetch_doc_row
from app.services import audio_store

router = APIRouter(prefix="/api/docs/{doc_id}", tags=["audio"])

_CACHE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}


def _load_chunk(doc_id: str, chunk_id: str) -> dict:
    chunks_path = get_docs_dir() / doc_id / "chunks.json"
    if not chunks_path.exists():
        raise HTTPException(404, f"document {doc_id!r} has no chunks yet")
    chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
    for c in chunks:
        if c["id"] == chunk_id:
            return c
    raise HTTPException(404, f"chunk {chunk_id!r} not found")


async def _not_ready_response(
    request: Request, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
) -> Response:
    db = request.app.state.db
    row = await audio_store.get_chunk_audio(db, doc_id, chunk_id, engine_id, voice_id, speed)
    db_status = row["status"] if row else "pending"
    if db_status == "failed":
        return JSONResponse({"status": "failed", "error": row["error"] if row else None}, status_code=410)
    body_status = db_status if db_status in ("pending", "synthesizing") else "pending"
    return JSONResponse({"status": body_status}, status_code=404, headers={"Retry-After": "2"})


@router.get("/audio/{chunk_id}.opus")
async def get_chunk_opus(
    doc_id: str,
    chunk_id: str,
    request: Request,
    e: str = Query(...),
    v: str = Query(...),
    s: float = Query(...),
) -> Response:
    await _fetch_doc_row(request.app.state.db, doc_id)
    chunk = _load_chunk(doc_id, chunk_id)
    if audio_store.status(chunk, doc_id, e, v, s) == "ready":
        path = audio_store.opus_path(doc_id, e, v, s, chunk_id)
        return FileResponse(path, media_type="audio/ogg", headers=_CACHE_HEADERS)
    return await _not_ready_response(request, doc_id, chunk_id, e, v, s)


@router.get("/audio/{chunk_id}.json")
async def get_chunk_timings(
    doc_id: str,
    chunk_id: str,
    request: Request,
    e: str = Query(...),
    v: str = Query(...),
    s: float = Query(...),
) -> Response:
    await _fetch_doc_row(request.app.state.db, doc_id)
    chunk = _load_chunk(doc_id, chunk_id)
    if audio_store.status(chunk, doc_id, e, v, s) == "ready":
        content = audio_store.json_path(doc_id, e, v, s, chunk_id).read_text(encoding="utf-8")
        return Response(content=content, media_type="application/json", headers=_CACHE_HEADERS)
    return await _not_ready_response(request, doc_id, chunk_id, e, v, s)


class PriorityRequest(BaseModel):
    chunk_ids: list[str]


@router.post("/synthesis/priority", status_code=202)
async def set_priority(doc_id: str, body: PriorityRequest, request: Request) -> dict:
    await _fetch_doc_row(request.app.state.db, doc_id)
    request.app.state.scheduler.priority(doc_id, body.chunk_ids)
    return {"queued": len(body.chunk_ids)}


@router.post("/synthesis/pause")
async def pause_synthesis(doc_id: str, request: Request) -> dict:
    await _fetch_doc_row(request.app.state.db, doc_id)
    request.app.state.scheduler.pause(doc_id)
    return {"paused": True}


@router.post("/synthesis/resume")
async def resume_synthesis(doc_id: str, request: Request) -> dict:
    await _fetch_doc_row(request.app.state.db, doc_id)
    request.app.state.scheduler.resume(doc_id)
    return {"paused": False}
