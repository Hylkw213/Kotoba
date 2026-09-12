"""`POST /api/docs/{id}/exports`, `GET /api/jobs/{id}`, and
`GET /api/exports/{id}/download` — kicks off `services/export.create_export`,
reports job status/progress, and serves the finished M4B/MP3 file.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.models import Job
from app.routers.documents import _fetch_doc_row
from app.services import export

router = APIRouter(tags=["exports"])

_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9 ._-]+")


def _safe_filename(title: str) -> str:
    cleaned = _FILENAME_UNSAFE_RE.sub("_", title).strip(" .")
    return cleaned or "audiobook"


class ExportRequest(BaseModel):
    format: Literal["m4b", "mp3"]
    engine_id: str | None = None
    voice_id: str | None = None
    speed: float | None = None
    include_skippable: bool = False


@router.post("/api/docs/{doc_id}/exports", status_code=202)
async def start_export(doc_id: str, body: ExportRequest, request: Request) -> dict:
    db = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
    if row["status"] != "ready":
        raise HTTPException(409, f"document {doc_id!r} is not ready yet (status={row['status']!r})")

    engine_id = body.engine_id or row["engine_id"]
    voice_id = body.voice_id or row["voice_id"]
    speed = body.speed if body.speed is not None else row["speed"]
    if not engine_id or not voice_id:
        raise HTTPException(
            400,
            "document has no engine/voice selected yet; pass engine_id/voice_id explicitly "
            "or PATCH the document's settings first",
        )

    engines_mgr = request.app.state.engines
    if engine_id not in engines_mgr.configs:
        raise HTTPException(400, f"unknown engine {engine_id!r}")

    job_id = await export.create_export(
        db=db,
        bus=request.app.state.bus,
        engines=engines_mgr,
        background_tasks=request.app.state.background_tasks,
        doc_id=doc_id,
        fmt=body.format,
        engine_id=engine_id,
        voice_id=voice_id,
        speed=speed,
        include_skippable=body.include_skippable,
    )
    return {"job_id": job_id}


@router.get("/api/jobs/{job_id}", response_model=Job)
async def get_job(job_id: str, request: Request) -> Job:
    db = request.app.state.db
    cur = await db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, f"job {job_id!r} not found")
    return Job(
        id=row["id"],
        doc_id=row["doc_id"],
        kind=row["kind"],
        status=row["status"],
        progress=row["progress"],
        message=row["message"],
        result_path=row["result_path"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
    )


@router.get("/api/exports/{job_id}/download")
async def download_export(job_id: str, request: Request) -> FileResponse:
    db = request.app.state.db
    cur = await db.execute("SELECT * FROM jobs WHERE id = ? AND kind = 'export'", (job_id,))
    row = await cur.fetchone()
    if row is None or row["status"] != "done" or not row["result_path"]:
        raise HTTPException(404, "export not ready")
    path = Path(row["result_path"])
    if not path.exists():
        raise HTTPException(404, "export file no longer exists")

    doc_cur = await db.execute("SELECT title FROM documents WHERE id = ?", (row["doc_id"],))
    doc_row = await doc_cur.fetchone()
    title = doc_row["title"] if doc_row else "audiobook"
    ext = path.suffix
    media_type = "audio/mp4" if ext == ".m4b" else "audio/mpeg"
    return FileResponse(path, media_type=media_type, filename=f"{_safe_filename(title)}{ext}")
