"""Settings > Backup: back up the library, and restore it (services/backup.py).

One job at a time, followed by polling `GET /api/backup/status`. The routes
that take a file path are called by the desktop's main process only, with a
path from a native file dialog: its proxy refuses them to the window
(`MAIN_ONLY` in apps/desktop/src/scheme.js)."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app import config
from app.services import backup
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/backup", tags=["backup"])
_log = logging.getLogger(__name__)


class BackupEstimate(BaseModel):
    books: int
    voices: int
    base_bytes: int
    audio_bytes: int
    library_bytes: int
    library_files: int


class BackupRequest(BaseModel):
    path: str
    include_audio: bool = False
    include_library: bool = False
    # What the window keeps itself (reading settings, volume); given back by
    # the status once a restore is ready.
    window_settings: dict[str, str] = Field(default_factory=dict, max_length=50)


class BackupFile(BaseModel):
    path: str


class RestoreRequest(BaseModel):
    path: str
    library_folder: str | None = None


class BackupContents(BaseModel):
    created_at: str
    app_version: str
    books: int
    voices: int
    audio: bool
    # Its finished books come back ready; without it every book is read again.
    with_text: bool
    library_files: int
    had_library_folder: bool
    # Where the library folder would go here, and whether that exists.
    library_folder: str | None
    library_folder_exists: bool


class BackupStatus(BaseModel):
    kind: Literal["backup", "restore"] | None = None
    # `ready`: a restore is prepared and takes effect at the next start.
    state: Literal["idle", "running", "done", "ready", "failed", "cancelled"] = "idle"
    done_bytes: int = 0
    total_bytes: int = 0
    error: str | None = None
    window_settings: dict[str, str] | None = None
    # How a restore that this start finished went; None: there was none.
    last_restore: Literal["ok", "failed"] | None = None
    # Books in the library folder that a finished backup left out because they
    # couldn't be read (their path inside the folder).
    library_unreadable: list[str] = Field(default_factory=list)


class BackupJobs:
    """The running or last backup or restore, on `app.state.backup`."""

    def __init__(self, restored: bool | None) -> None:
        self.status = BackupStatus(last_restore=None if restored is None else "ok" if restored else "failed")
        self._cancel = threading.Event()
        self._task: asyncio.Task | None = None

    def start(self, kind: Literal["backup", "restore"], work) -> BackupStatus:
        if self.status.state == "running":
            raise HTTPException(409, "A backup or restore is already running.")
        if self.status.state == "ready":
            raise HTTPException(409, "A restored library is waiting for a restart.")
        self._cancel = threading.Event()
        self.status = BackupStatus(kind=kind, state="running")
        self._task = asyncio.create_task(self._run(self.status, self._cancel, work))
        return self.status

    async def _run(self, status: BackupStatus, cancel: threading.Event, work) -> None:
        def progress(done: int, total: int) -> None:
            status.done_bytes, status.total_bytes = done, total

        try:
            info = await work(cancel, progress)
            if info is not None:
                status.window_settings = info.window_settings
                status.state = "ready"
            else:
                status.state = "done"
        except backup.Cancelled:
            status.state = "cancelled"
        except backup.BackupError as exc:
            status.error, status.state = str(exc), "failed"
        except Exception:
            _log.exception("%s failed", status.kind)
            status.error, status.state = f"The {status.kind} failed. The log has the details.", "failed"

    async def cancel(self) -> BackupStatus:
        if self.status.state == "ready":
            await asyncio.to_thread(backup.discard_pending, config.get_data_dir())
            self.status = BackupStatus(kind="restore", state="cancelled")
        elif self.status.state == "running":
            await self.stop()
        return self.status

    async def stop(self) -> None:
        """Stops a running job and waits until it has cleaned up."""
        self._cancel.set()
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)


def _jobs(request: Request) -> BackupJobs:
    return request.app.state.backup


def _file(raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute() or path.suffix.lower() != ".zip":
        raise HTTPException(400, "Choose a .zip file.")
    return path


@router.get("/estimate")
async def get_estimate() -> BackupEstimate:
    return BackupEstimate(
        **await asyncio.to_thread(backup.estimate, config.get_data_dir(), config.get_host_home_dir())
    )


@router.get("/status")
async def get_status(request: Request) -> BackupStatus:
    return _jobs(request).status


@router.post("/cancel")
async def cancel_backup(request: Request) -> BackupStatus:
    """Also forgets a restore that is ready but not applied yet."""
    return await _jobs(request).cancel()


@router.post("/create", status_code=202)
async def create_backup(body: BackupRequest, request: Request) -> BackupStatus:
    target = _file(body.path)

    jobs = _jobs(request)

    async def work(cancel, progress):
        unreadable = await asyncio.to_thread(
            backup.create_backup,
            data_dir=config.get_data_dir(),
            target=target,
            home=config.get_host_home_dir(),
            app_version=os.environ.get("KOTOBA_APP_VERSION") or "dev",
            include_audio=body.include_audio,
            include_library=body.include_library,
            window_settings=body.window_settings,
            cancel=cancel,
            progress=progress,
        )
        jobs.status.library_unreadable = unreadable

    return jobs.start("backup", work)


@router.post("/inspect")
async def inspect_backup(body: BackupFile) -> BackupContents:
    try:
        info = await asyncio.to_thread(backup.inspect, _file(body.path))
    except backup.BackupError as exc:
        raise HTTPException(400, str(exc)) from exc
    folder = backup.suggested_library_folder(info, config.get_host_home_dir())
    return BackupContents(
        created_at=info.created_at,
        app_version=info.app_version,
        books=info.books,
        voices=info.voices,
        audio=info.audio,
        with_text=info.with_text,
        library_files=len(info.library_files),
        had_library_folder=info.library_folder is not None,
        library_folder=folder,
        library_folder_exists=bool(folder) and os.path.isdir(folder),
    )


@router.post("/restore", status_code=202)
async def restore_backup(body: RestoreRequest, request: Request) -> BackupStatus:
    """Prepares the restore; it takes effect when Kotoba starts again."""
    source = _file(body.path)

    async def work(cancel, progress):
        return await backup.prepare_restore(
            source=source,
            data_dir=config.get_data_dir(),
            home=config.get_host_home_dir(),
            library_folder=body.library_folder,
            cancel=cancel,
            progress=progress,
        )

    return _jobs(request).start("restore", work)
