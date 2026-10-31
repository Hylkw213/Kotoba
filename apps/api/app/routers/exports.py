"""`POST /api/docs/{id}/exports`, `GET /api/docs/{id}/exports` (list),
`GET /api/jobs/{id}`, `DELETE /api/exports/{id}`, and
`GET /api/exports/{id}/download` — kicks off `services/export.create_export`,
reports job status/progress, lists/deletes past export jobs, and serves the
finished M4B/MP3 file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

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
    #: Deprecated — exports are now always produced at the engine's native
    #: 1.0x speed (cheaper, lossless; every audiobook player has its own
    #: speed control). Kept only so old web clients that still send this
    #: field don't fail validation; the value is never read. See
    #: `start_export` below, which hardcodes `speed = 1.0`.
    speed: float | None = None
    include_skippable: bool = False


class ExportListItem(BaseModel):
    """One row of `GET /api/docs/{doc_id}/exports` — a `jobs` row
    (`kind='export'`) merged with its `params_json` (format/engine/voice/
    speed/include_skippable — see `services/export.create_export`, the only
    writer of that column) and, once `done`, the result file's size/name.

    `status` mirrors the job's `pending|running|done|failed|cancelled`,
    plus a client-only `missing` for a `done` job whose result file has
    since been deleted from disk (e.g. by `scripts/prune.sh` or a manual
    cleanup) -- the download link is meaningless at that point but the job
    history is still worth showing.

    `progress_snapshot` is the job's latest `ProgressTracker.snapshot()`
    (see `services/progress.py`), persisted on the row's `progress_json`
    column -- richer than the plain `progress`/`message` pair (stage,
    done/total unit counts, current rate, ETA). `None` for a job created
    before this column existed, or one that hasn't published a snapshot
    yet. Included here (not just on the `export.progress` SSE event) so a
    freshly-fetched list already has enough to render a progress bar before
    the first SSE tick arrives (e.g. right after reopening the dialog).
    """

    job_id: str
    status: Literal["pending", "running", "done", "failed", "missing", "cancelled"]
    progress: float = 0.0
    message: str | None = None
    format: Literal["m4b", "mp3"] | None = None
    engine_id: str | None = None
    voice_id: str | None = None
    speed: float | None = None
    include_skippable: bool = False
    size_bytes: int | None = None
    filename: str | None = None
    created_at: str
    finished_at: str | None = None
    download_url: str | None = None
    progress_snapshot: dict[str, Any] | None = None


@router.post("/api/docs/{doc_id}/exports", status_code=202)
async def start_export(doc_id: str, body: ExportRequest, request: Request) -> dict:
    db = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
    if row["status"] != "ready":
        raise HTTPException(409, f"document {doc_id!r} is not ready yet (status={row['status']!r})")

    engine_id = body.engine_id or row["engine_id"]
    voice_id = body.voice_id or row["voice_id"]
    # Exports always run at 1.0x, regardless of `body.speed` (deprecated,
    # ignored) or the document's live playback speed (`row["speed"]`) --
    # see `ExportRequest.speed`'s docstring.
    speed = 1.0
    if not engine_id or not voice_id:
        raise HTTPException(
            400,
            "document has no engine/voice selected yet; pass engine_id/voice_id explicitly "
            "or PATCH the document's settings first",
        )

    engines_mgr = request.app.state.engines
    if engine_id not in engines_mgr.configs:
        raise HTTPException(400, f"unknown engine {engine_id!r}")

    # Best-effort: how much of this export is already cached from a prior
    # run at the same (engine, voice, speed) -- e.g. resubmitting the same
    # settings after a cancel. `None` if it can't be determined upfront
    # (missing chunks/text -- `create_export`'s background task reports
    # that as a normal `failed` job, exactly as before this existed).
    resumed_from: dict[str, int] | None = None
    try:
        included, pending, _blocks_by_id, _chapter_titles = export.compute_export_plan(
            doc_id, engine_id, voice_id, speed, body.include_skippable,
            await export.read_skip_credits(db),
        )
        resumed_from = {"done": len(included) - len(pending), "total": len(included)}
    except Exception:  # noqa: BLE001 - purely a response hint, never fatal here
        resumed_from = None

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
    return {"job_id": job_id, "resumed_from": resumed_from}


@router.post("/api/exports/{job_id}/cancel", status_code=202)
async def cancel_export_endpoint(job_id: str, request: Request) -> dict:
    db = request.app.state.db
    cur = await db.execute("SELECT * FROM jobs WHERE id = ? AND kind = 'export'", (job_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, f"export {job_id!r} not found")
    if row["status"] not in ("pending", "running"):
        raise HTTPException(409, f"export {job_id!r} is not running (status={row['status']!r})")

    if not export.cancel_export(job_id):
        raise HTTPException(409, f"export {job_id!r} is not currently running")
    return {"job_id": job_id, "status": "cancelling"}


def _row_to_list_item(row: Any) -> ExportListItem:
    params: dict = {}
    if row["params_json"]:
        try:
            params = json.loads(row["params_json"])
        except (TypeError, ValueError):
            params = {}

    status: str = row["status"]
    size_bytes: int | None = None
    filename: str | None = None
    download_url: str | None = None

    if status == "done" and row["result_path"]:
        path = Path(row["result_path"])
        if path.exists():
            size_bytes = path.stat().st_size
            filename = path.name
            download_url = f"/api/exports/{row['id']}/download"
        else:
            status = "missing"

    progress_snapshot: dict[str, Any] | None = None
    raw_snapshot = row["progress_json"] if "progress_json" in row.keys() else None
    if raw_snapshot:
        try:
            progress_snapshot = json.loads(raw_snapshot)
        except (TypeError, ValueError):
            progress_snapshot = None

    return ExportListItem(
        job_id=row["id"],
        status=status,  # type: ignore[arg-type]
        progress=row["progress"],
        message=row["message"],
        format=params.get("format"),
        engine_id=params.get("engine_id"),
        voice_id=params.get("voice_id"),
        speed=params.get("speed"),
        include_skippable=bool(params.get("include_skippable", False)),
        size_bytes=size_bytes,
        filename=filename,
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        download_url=download_url,
        progress_snapshot=progress_snapshot,
    )


@router.get("/api/docs/{doc_id}/exports", response_model=list[ExportListItem])
async def list_exports(doc_id: str, request: Request) -> list[ExportListItem]:
    db = request.app.state.db
    await _fetch_doc_row(db, doc_id)  # 404 if unknown doc
    cur = await db.execute(
        "SELECT * FROM jobs WHERE doc_id = ? AND kind = 'export' ORDER BY created_at DESC, id DESC",
        (doc_id,),
    )
    rows = await cur.fetchall()
    return [_row_to_list_item(row) for row in rows]


@router.delete("/api/exports/{job_id}", status_code=204)
async def delete_export(job_id: str, request: Request) -> None:
    db = request.app.state.db
    cur = await db.execute("SELECT * FROM jobs WHERE id = ? AND kind = 'export'", (job_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, f"export {job_id!r} not found")

    if row["result_path"]:
        path = Path(row["result_path"])
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass  # best-effort — the job row is still removed below

    await db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    await db.commit()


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


@router.api_route("/api/exports/{job_id}/download", methods=["GET", "HEAD"])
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
