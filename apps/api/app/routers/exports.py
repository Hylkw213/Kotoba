"""`POST /api/docs/{id}/exports`, `GET /api/docs/{id}/exports` (list),
`GET /api/jobs/{id}`, `DELETE /api/exports/{id}`, and
`GET /api/exports/{id}/download` — kicks off `services/export.create_export`,
reports job status/progress, lists/deletes past export jobs, and serves the
finished M4B/MP3 file.

Delivery rule (docs/archive/audio-retention-plan.md): `POST /api/exports/{id}/delivered`
(204) is called by the phone once it has the file + timeline saved. It stamps
`jobs.delivered_at` and deletes the export file and its `.timeline.json` sidecar. 404 unknown job,
409 if the export isn't `done`. Idempotent.

Export-status choice: the `status` enum (`pending|running|done|failed|
missing|cancelled`) is UNCHANGED. A delivered export keeps `status: "done"`
(never "missing" -- the file was removed on purpose) and the list item gains
`delivered_at` (ISO|null) and `file_present` (bool). A delivered export whose
file was removed has `file_present: false`, `download_url: null`, and
`GET .../download` (and `/timeline`) answer 410 Gone.

Partial exports (selected chapters, `chapter_ids`) are left out of both lists
unless the caller asks with `?partial=true`. Phone apps that don't know about
them take the newest finished export for the whole book.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.config import unknown_engine
from app.models import ExportStarted, ExportTimeline, Job, VoiceId
from app.services.documents import fetch_doc_row
from app.services import audio_locations, audio_retention, chunk_store, export, mixed_voices
from app.services.recording_parts import ENGINE_ID as RECORDING
from app.json_body import StrictJSONRoute

logger = logging.getLogger(__name__)

router = APIRouter(route_class=StrictJSONRoute, tags=["exports"])

# What a file name can't contain on Windows (the strictest of the
# platforms the file lands on): control characters and <>:"/\|?*. Every
# other character -- Łódź, 山田, हिन्दी -- is kept: the download header uses
# RFC 5987 `filename*=utf-8''...`, so non-ASCII names arrive intact.
_FILENAME_UNSAFE_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_MAX_FILENAME_CHARS = 150
# Linux counts bytes, at most 255, and a Japanese character takes three. With
# room for an extension and what a browser adds while it downloads.
_MAX_FILENAME_BYTES = 200


def _safe_filename(title: str, chapters_label: str | None = None) -> str:
    # A long title is shortened, never the chapters after it.
    suffix = f" - {chapters_label}" if chapters_label else ""
    cleaned = " ".join(_FILENAME_UNSAFE_RE.sub("_", title).split())[: _MAX_FILENAME_CHARS - len(suffix)]
    cleaned = cleaned.encode()[: _MAX_FILENAME_BYTES - len(suffix.encode())].decode(errors="ignore").strip(" .")
    if not cleaned:
        return f"audiobook{suffix}"
    # `CON.m4b` is the console device on Windows, whatever the extension.
    if cleaned.split(".")[0].upper() in _WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"
    return f"{cleaned}{suffix}"


class ExportRequest(BaseModel):
    format: Literal["m4b", "mp3"]
    engine_id: str | None = None
    voice_id: VoiceId | None = None
    #: Deprecated — exports are now always produced at the engine's native
    #: 1.0x speed (cheaper, lossless; every audiobook player has its own
    #: speed control). Kept only so old web clients that still send this
    #: field don't fail validation; the value is never read. See
    #: `start_export` below, which hardcodes `speed = 1.0`.
    speed: float | None = None
    include_skippable: bool = False
    #: Only these chapters (ids from `text.json`). None = the whole book.
    chapter_ids: Annotated[list[str], Field(min_length=1)] | None = None
    #: The whole book in the one voice, also the parts that keep another
    #: (`services/mixed_voices.py`). Off: the book as it plays.
    one_voice: bool = False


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
    #: The selected chapters and their name ("Chapters 3-4"); None = whole book.
    chapter_ids: list[str] | None = None
    chapters_label: str | None = None
    #: Which part played in which voice when it was exported
    #: (`MixedVoicesResponse.mix_id`); None = all in one voice.
    mix_id: str | None = None
    #: The book reads something else by now (its text, title, language,
    #: voice, or what is skipped), so this is not the file a new export would make.
    outdated: bool = False
    size_bytes: int | None = None
    filename: str | None = None
    created_at: str
    finished_at: str | None = None
    download_url: str | None = None
    #: When the phone confirmed it saved the file (see module docstring).
    delivered_at: str | None = None
    #: Whether the export file is still on this computer (only meaningful
    #: for `done` jobs; false once delivered-and-removed or `missing`).
    file_present: bool = False
    #: With `missing`: the file is on a drive that isn't connected.
    away: bool = False
    progress_snapshot: dict[str, Any] | None = None


@router.post(
    "/api/docs/{doc_id}/exports", status_code=202, response_model=ExportStarted, response_model_exclude_unset=True
)
async def start_export(doc_id: str, body: ExportRequest, request: Request) -> ExportStarted:
    db = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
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
    if engine_id == RECORDING:
        recording = await request.app.state.recordings.state(doc_id)
        if recording is None or recording["voice_id"] != voice_id:
            raise HTTPException(400, "this book has no such recording")
        if recording["error"]:
            raise HTTPException(409, "This recording couldn't be used for all of the book, so no file can be made of it.")
        if recording["status"] != "ready":
            raise HTTPException(409, "Kotoba is still listening to this recording. Make the file when that is done.")
    elif engine_id not in engines_mgr.configs:
        raise HTTPException(400, unknown_engine(engine_id))

    chapter_ids: list[str] | None = None
    chapters_label: str | None = None
    if body.chapter_ids is not None:
        try:
            whole_book, _pending, _blocks, known = export.compute_export_plan(
                doc_id, engine_id, voice_id, speed, body.include_skippable,
                await export.read_skip_credits(db),
                *await export.read_start(db, doc_id),
                skip_references=await export.read_skip_references(db, doc_id),
            )
            chapter_ids, chapters_label = export.resolve_chapters(body.chapter_ids, known, whole_book)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    mix_id = None if body.one_voice else await _mix_id(doc_id, engine_id, voice_id)

    async with _starting(request.app):
        reads = await export.reads_now(db, doc_id, row["title"], engine_id, body.include_skippable, chapter_ids)
        # Idempotent while an identical export is still pending/running: return
        # that job instead of starting a duplicate (a second tap, a second
        # client, a resumed-after-restart job...).
        cur = await db.execute(
            "SELECT id, params_json FROM jobs WHERE doc_id = ? AND kind = 'export' "
            "AND status IN ('pending', 'running') ORDER BY created_at, id",
            (doc_id,),
        )
        for existing in await cur.fetchall():
            try:
                ep = json.loads(existing["params_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if (
                ep.get("format") == body.format
                and ep.get("engine_id") == engine_id
                and ep.get("voice_id") == voice_id
                and bool(ep.get("include_skippable", False)) == body.include_skippable
                and ep.get("chapter_ids") == chapter_ids
                and ep.get("mix_id") == mix_id
                and ep.get("reads", reads) == reads
            ):
                return ExportStarted(job_id=existing["id"], resumed_from=None, already_running=True)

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
                *await export.read_start(db, doc_id),
                skip_references=await export.read_skip_references(db, doc_id),
                chapter_ids=chapter_ids,
                one_voice=body.one_voice,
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
            chapter_ids=chapter_ids,
            chapters_label=chapters_label,
            one_voice=body.one_voice,
            mix_id=mix_id,
            reads=reads,
            on_part_made=request.app.state.scheduler.complete_if_finished,
        )
        return ExportStarted(job_id=job_id, resumed_from=resumed_from)


def _starting(app: FastAPI) -> asyncio.Lock:
    """Held from looking for an identical export to starting one: two
    requests at once (a double tap, the phone and the computer) both found
    none and made the same file twice."""
    loop = asyncio.get_running_loop()
    held = getattr(app.state, "export_start_lock", None)
    if held is None or held[0] is not loop:
        held = app.state.export_start_lock = (loop, asyncio.Lock())
    return held[1]


async def _mix_id(doc_id: str, engine_id: str, voice_id: str) -> str | None:
    def read() -> str | None:
        try:
            return mixed_voices.current_mix(doc_id, (engine_id, voice_id), chunk_store.load_chunks_sync(doc_id))[0]
        except (OSError, ValueError):
            return None  # the export itself says what is wrong

    return await asyncio.to_thread(read)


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
        if await export.cancel_waiting(db, request.app.state.bus, row["doc_id"], job_id):
            return {"job_id": job_id, "status": "cancelling"}
        raise HTTPException(409, f"export {job_id!r} is not currently running")
    return {"job_id": job_id, "status": "cancelling"}


def _params(row: Any) -> dict[str, Any]:
    try:
        return json.loads(row["params_json"] or "{}")
    except (TypeError, ValueError):
        return {}


def _row_to_list_item(row: Any) -> ExportListItem:
    params = _params(row)

    status: str = row["status"]
    size_bytes: int | None = None
    filename: str | None = None
    download_url: str | None = None
    delivered_at = row["delivered_at"] if "delivered_at" in row.keys() else None
    file_present = away = False

    if status == "done" and row["result_path"]:
        path = Path(row["result_path"])
        if path.exists():
            size_bytes = path.stat().st_size
            filename = path.name
            download_url = f"/api/exports/{row['id']}/download"
            file_present = True
        elif not delivered_at:
            status = "missing"
            away = audio_locations.away(row["doc_id"])

    progress_snapshot: dict[str, Any] | None = None
    raw_snapshot = row["progress_json"] if "progress_json" in row.keys() else None
    if raw_snapshot:
        try:
            progress_snapshot = json.loads(raw_snapshot)
        except (TypeError, ValueError):
            progress_snapshot = None

    return ExportListItem(
        job_id=row["id"],
        status=status,  # pyright: ignore[reportArgumentType] -- from the database; pydantic checks it
        progress=row["progress"],
        message=row["message"],
        format=params.get("format"),
        engine_id=params.get("engine_id"),
        voice_id=params.get("voice_id"),
        speed=params.get("speed"),
        include_skippable=bool(params.get("include_skippable", False)),
        chapter_ids=params.get("chapter_ids"),
        chapters_label=params.get("chapters_label"),
        mix_id=params.get("mix_id"),
        size_bytes=size_bytes,
        filename=filename,
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        download_url=download_url,
        delivered_at=delivered_at,
        file_present=file_present,
        away=away,
        progress_snapshot=progress_snapshot,
    )


class ActiveExportItem(BaseModel):
    """One row of `GET /api/exports` (export jobs across all documents)."""

    job_id: str
    doc_id: str
    title: str | None = None
    format: Literal["m4b", "mp3"] | None = None
    status: str
    progress: float = 0.0
    message: str | None = None
    chapter_ids: list[str] | None = None
    chapters_label: str | None = None
    progress_snapshot: dict[str, Any] | None = None


@router.get("/api/exports", response_model=list[ActiveExportItem])
async def list_active_exports(
    request: Request, status: str = "pending,running", partial: bool = False
) -> list[ActiveExportItem]:
    """Export jobs of every document filtered by `status` (comma separated,
    default `pending,running`). The desktop's phone service polls this to
    learn about exports started from the web UI or resumed after a restart.
    `partial=true` also lists exports of selected chapters."""
    wanted = [s.strip() for s in status.split(",") if s.strip()]
    allowed = {"pending", "running", "done", "failed", "cancelled"}
    if not wanted or any(s not in allowed for s in wanted):
        raise HTTPException(422, f"status must be a comma list of {sorted(allowed)}")
    marks = ",".join("?" for _ in wanted)
    cur = await request.app.state.db.execute(
        f"SELECT j.*, d.title AS doc_title FROM jobs j LEFT JOIN documents d ON d.id = j.doc_id "
        f"WHERE j.kind = 'export' AND j.status IN ({marks}) ORDER BY j.created_at, j.id",
        wanted,
    )
    out: list[ActiveExportItem] = []
    for row in await cur.fetchall():
        item = _row_to_list_item(row)
        if item.chapter_ids is not None and not partial:
            continue
        out.append(
            ActiveExportItem(
                job_id=row["id"],
                doc_id=row["doc_id"],
                title=row["doc_title"],
                format=item.format,
                status=row["status"],
                progress=row["progress"],
                message=row["message"],
                chapter_ids=item.chapter_ids,
                chapters_label=item.chapters_label,
                progress_snapshot=item.progress_snapshot,
            )
        )
    return out


@router.get("/api/docs/{doc_id}/exports", response_model=list[ExportListItem])
async def list_exports(doc_id: str, request: Request, partial: bool = False) -> list[ExportListItem]:
    """`partial=true` also lists exports of selected chapters (see the module
    docstring for why they are left out otherwise)."""
    db = request.app.state.db
    doc = await fetch_doc_row(db, doc_id)  # 404 if unknown doc
    cur = await db.execute(
        "SELECT * FROM jobs WHERE doc_id = ? AND kind = 'export' ORDER BY created_at DESC, id DESC",
        (doc_id,),
    )
    rows = await cur.fetchall()
    now: dict[str, str | None] = {}  # of each kind of export in the list
    items: list[ExportListItem] = []
    for row in rows:
        item = _row_to_list_item(row)
        if item.chapter_ids is not None and not partial:
            continue
        item.outdated = (item.engine_id, item.voice_id) != (doc["engine_id"], doc["voice_id"])
        # Exports from before this was kept don't say what they read.
        reads = _params(row).get("reads")
        if reads is not None and not item.outdated:
            kind = json.dumps([item.include_skippable, item.chapter_ids])
            if kind not in now:
                now[kind] = await export.reads_now(
                    db, doc_id, doc["title"], doc["engine_id"], item.include_skippable, item.chapter_ids
                )
            item.outdated = reads != now[kind]
        items.append(item)
    return items


@router.delete("/api/exports/{job_id}", status_code=204)
async def delete_export(job_id: str, request: Request) -> None:
    db = request.app.state.db
    cur = await db.execute("SELECT * FROM jobs WHERE id = ? AND kind = 'export'", (job_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, f"export {job_id!r} not found")

    # Still being made: nobody would get to see it.
    export.cancel_export(job_id)
    # The row first: a file left behind by a crash is swept at startup
    # (`export.sweep_orphan_exports`), a row without its file would stay.
    async with db.transaction() as tx:
        await tx.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    if row["result_path"]:
        path = Path(row["result_path"])
        try:
            path.unlink(missing_ok=True)
            export.timeline_path_for(path).unlink(missing_ok=True)
        except OSError as exc:
            # best-effort — the job row is gone already
            logger.warning("could not delete export file %s: %s", path, exc)

    await export.leave_place(db, row["doc_id"])
    await audio_retention.notify_storage_changed(request.app, "export-deleted", row["doc_id"])


@router.post("/api/exports/{job_id}/delivered", status_code=204)
async def export_delivered(job_id: str, request: Request) -> None:
    """The phone has the file + timeline saved locally (see module docstring)."""
    db = request.app.state.db
    cur = await db.execute("SELECT * FROM jobs WHERE id = ? AND kind = 'export'", (job_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, f"export {job_id!r} not found")
    if row["status"] != "done":
        raise HTTPException(409, f"export {job_id!r} is not finished (status={row['status']!r})")

    if not row["delivered_at"]:
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE jobs SET delivered_at = ? WHERE id = ?", (export._now_iso(), job_id)
            )

    if row["result_path"]:
        path = Path(row["result_path"])
        try:
            path.unlink(missing_ok=True)
            export.timeline_path_for(path).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("could not delete delivered export file %s: %s", path, exc)
    await export.leave_place(db, row["doc_id"])
    await audio_retention.notify_storage_changed(request.app, "delivered", row["doc_id"])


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
    if row is None:
        # Deleted (or never was): it will never be ready, so a phone with it
        # in its inbox stops asking (#241). 410, like a delivered one.
        raise HTTPException(410, "export deleted")
    if row["status"] != "done" or not row["result_path"]:
        raise HTTPException(404, "export not ready")
    path = Path(row["result_path"])
    if not path.exists():
        if row["delivered_at"]:
            raise HTTPException(410, "export was delivered to the phone and removed from this computer")
        audio_locations.check_not_away(row["doc_id"])
        raise HTTPException(404, "export file no longer exists")

    doc_cur = await db.execute("SELECT title FROM documents WHERE id = ?", (row["doc_id"],))
    doc_row = await doc_cur.fetchone()
    title = doc_row["title"] if doc_row else "audiobook"
    label = _row_to_list_item(row).chapters_label
    ext = path.suffix
    media_type = "audio/mp4" if ext == ".m4b" else "audio/mpeg"
    return FileResponse(path, media_type=media_type, filename=f"{_safe_filename(title, label)}{ext}")


# HEAD as its own route: one route with both methods gave the two the same
# OpenAPI operation id.
router.add_api_route(
    "/api/exports/{job_id}/download", download_export, methods=["HEAD"], operation_id="download_export_head"
)


@router.get("/api/exports/{job_id}/timeline", response_model=ExportTimeline)
async def export_timeline(job_id: str, request: Request) -> Response:
    """The `<export>.timeline.json` sidecar, as-is. 404 for unknown/unfinished
    jobs and for exports made before the sidecar existed."""
    db = request.app.state.db
    cur = await db.execute("SELECT * FROM jobs WHERE id = ? AND kind = 'export'", (job_id,))
    row = await cur.fetchone()
    if row is None or row["status"] != "done" or not row["result_path"]:
        raise HTTPException(404, "export not ready")
    path = export.timeline_path_for(Path(row["result_path"]))
    try:
        body = path.read_bytes()
    except OSError:
        if row["delivered_at"] and not Path(row["result_path"]).exists():
            raise HTTPException(410, "export was delivered to the phone and removed from this computer") from None
        audio_locations.check_not_away(row["doc_id"])
        raise HTTPException(404, "no timeline for this export") from None
    return Response(content=body, media_type="application/json")
