"""`/api/recordings`: audiobooks read by a person, as the voice of a book
(`services/recordings`)."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from starlette import formparsers

from app.config import get_data_dir, get_docs_dir
from app.json_body import StrictJSONRoute
from app.models import Document
from app.services.documents import fetch_doc_row, row_to_document, starts_at_body
from app.services.recording_parts import FOLDER
from app.services.recordings import files as audio_files
from app.services.recordings.jobs import UPLOADS, HasOne, NotPossible, Recordings
from app.services.source_files import filename_name

router = APIRouter(route_class=StrictJSONRoute, prefix="/api", tags=["recordings"])

COPY_BYTES = 4 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024**3


def _spooled(max_size: int) -> tempfile.SpooledTemporaryFile[bytes]:
    return tempfile.SpooledTemporaryFile(max_size=max_size, dir=str(get_data_dir()))


# Where what is uploaded waits until all of it is in. Starlette has no setting
# for it and takes the system's folder, which is memory on many Linuxes: too
# small for an audiobook. Nothing is left behind, such a file has no name.
setattr(formparsers, "SpooledTemporaryFile", _spooled)


class RecordingMatch(BaseModel):
    # 0..1: how much of what is read aloud is in the book, and how much of the
    # book is read aloud.
    share_of_speech: float
    share_of_book: float
    # 0..1: how many words of the parts that are read were heard as they are written.
    words_heard: float
    parts: int
    unread: int
    # Long stretches that aren't in the book: [from, to] in seconds.
    extra: list[tuple[float, float]] = []


class Recording(BaseModel):
    document_id: str
    voice_id: str
    narrator: str | None = None
    # waiting | listening | matching | ready | failed
    status: str
    stage: str | None = None
    pct: float | None = None
    error: str | None = None
    duration_s: float
    # How long the files say they are, when much less than that could be read.
    stated_s: float | None = None
    files: int
    # The book's text was made from the recording.
    own_text: bool
    # It was made the book's voice by itself once: from then on that is the user's choice.
    used: bool
    match: RecordingMatch | None = None


class RecordingMove(BaseModel):
    # The book that gets the recording; None = it becomes a book of its own.
    document_id: str | None = None
    # Also when that book has a recording of its own: that one is deleted.
    replace: bool = False


def _jobs(request: Request) -> Recordings:
    return request.app.state.recordings


async def _save(files: list[UploadFile], folder: Path) -> list[tuple[Path, audio_files.AudioFile]]:
    folder.mkdir(parents=True)
    out = []
    for i, file in enumerate(files):
        name = str(filename_name(file.filename or f"{i + 1}"))
        audio_files.check_name(name)
        path = folder / f"{i:04d}{Path(name).suffix.lower()}"
        size = 0
        with path.open("wb") as f:
            while chunk := await file.read(COPY_BYTES):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise HTTPException(413, f"{name} is too large.")
                await asyncio.to_thread(f.write, chunk)
        info = await asyncio.to_thread(audio_files.probe, path, name)
        info.folder = (file.filename or "").replace("\\", "/").rpartition("/")[0]
        out.append((path, info))
    return out


@router.post("/recordings", response_model=Document, status_code=201)
async def add_recording(
    request: Request,
    files: list[UploadFile] = File(...),
    document_id: str | None = Form(None),
    title: str | None = Form(None),
) -> Document:
    """An audiobook, as one file or many. `document_id`: the book it reads;
    without one it becomes a book of its own, whose text is made from what is
    said. The files are put in the order of their track numbers, or names.
    Replaces the recording the book had."""
    db = request.app.state.db
    if document_id:
        await fetch_doc_row(db, document_id)
    folder = get_data_dir() / UPLOADS / uuid.uuid4().hex
    try:
        saved = await _save(files, folder)
        infos = [f for _, f in saved]
        saved = [saved[i] for i in audio_files.in_order(infos, [f.filename or "" for f in files])]
        infos = [f for _, f in saved]
        found_title, author = audio_files.title_of(infos)
        if await request.is_disconnected():
            raise HTTPException(400, "cancelled")  # nobody gets this answer
        doc_id = await _jobs(request).add(saved, document_id, (title or "").strip() or found_title, author)
        doc_dir = get_docs_dir() / doc_id
        if any(f.has_cover for f in infos) and not any(doc_dir.glob("cover.*")):
            at = next(i for i, f in enumerate(infos) if f.has_cover)
            original = doc_dir / FOLDER / "original" / f"{at:04d}{saved[at][0].suffix}"
            await asyncio.to_thread(audio_files.save_cover, original, doc_dir)
    except audio_files.Unusable as exc:
        raise HTTPException(415, str(exc)) from None
    except NotPossible as exc:
        raise HTTPException(409, str(exc)) from None
    finally:
        await asyncio.to_thread(shutil.rmtree, folder, True)
        for file in files:
            await file.close()
    return row_to_document(await fetch_doc_row(db, doc_id), await starts_at_body(db))


@router.get("/recordings")
async def list_recordings(request: Request) -> list[Recording]:
    return [Recording(**s) for s in await _jobs(request).states()]


async def _state(request: Request, doc_id: str) -> Recording:
    state = await _jobs(request).state(doc_id)
    if state is None:
        raise HTTPException(404, "This book has no recording.")
    return Recording(**state)


@router.get("/docs/{doc_id}/recording")
async def get_recording(doc_id: str, request: Request) -> Recording:
    await fetch_doc_row(request.app.state.db, doc_id)
    return await _state(request, doc_id)


@router.delete("/docs/{doc_id}/recording", status_code=204)
async def remove_recording(doc_id: str, request: Request) -> None:
    """Deletes the recording, its audio files too. The book and its text stay."""
    await fetch_doc_row(request.app.state.db, doc_id)
    await _state(request, doc_id)
    await _jobs(request).remove(doc_id)


@router.post("/docs/{doc_id}/recording/retry", status_code=202)
async def retry_recording(doc_id: str, request: Request) -> Recording:
    await fetch_doc_row(request.app.state.db, doc_id)
    await _state(request, doc_id)
    await _jobs(request).again(doc_id)
    return await _state(request, doc_id)


@router.post("/docs/{doc_id}/recording/move", response_model=Document, status_code=202)
async def move_recording(doc_id: str, body: RecordingMove, request: Request) -> Document:
    """Gives the recording to another book (one whose text was made from it
    gets the real one that way), or makes it a book of its own. Returns the
    book that has it now."""
    db = request.app.state.db
    await fetch_doc_row(db, doc_id)
    if body.document_id:
        await fetch_doc_row(db, body.document_id)
    try:
        new = await _jobs(request).move(doc_id, body.document_id, replace=body.replace)
    except HasOne as exc:
        raise HTTPException(409, str(exc)) from None
    except NotPossible as exc:
        raise HTTPException(404, str(exc)) from None
    return row_to_document(await fetch_doc_row(db, new), await starts_at_body(db))
