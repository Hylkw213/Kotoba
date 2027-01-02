"""`GET /api/storage/audio` (what synthesized audio / exports sit on this
computer) and `DELETE /api/docs/{doc_id}/audio` (delete a doc's chunk audio
now), and `/api/storage/locations`: the drives audio is kept on, and moving
it between them (`services/audio_locations.py`, `services/audio_moves.py`).
See docs/archive/audio-retention-plan.md and `services/audio_retention.py`."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.config import get_data_dir, get_docs_dir
from app.models import StorageLocation, StorageDrive, StorageLocationAdd, StorageLocations, StorageMove, StorageMoveRequest

from app.services.documents import fetch_doc_row
from app.services import audio_locations, audio_retention, audio_store, drives, generation
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, tags=["storage"])


@router.get("/api/storage/audio")
async def get_storage_audio(request: Request) -> dict:
    return await audio_retention.storage_audio(request.app)


@router.delete("/api/docs/{doc_id}/audio", status_code=204)
async def delete_doc_audio(doc_id: str, request: Request) -> None:
    """409 while the doc is playing; allowed once playback has stopped. An
    exporting doc is also 409. A queued/downloaded doc is allowed: this is
    the user removing a download, so it is dequeued and its audio mode
    drops to 'save' first (else the scheduler would re-synthesize it at
    once). Exports are untouched."""
    app = request.app
    await fetch_doc_row(app.state.db, doc_id)
    audio_locations.check_not_away(doc_id)
    reason = await audio_retention._busy_reason(app, doc_id, allow_queued=True)
    if reason is not None:
        raise HTTPException(409, f"document {doc_id!r} audio is in use ({reason})")
    await generation.remove_download(app, doc_id)
    await audio_retention.delete_doc_audio(app, doc_id)
    await audio_retention.notify_storage_changed(app, "delete", doc_id)


@router.delete("/api/docs/{doc_id}/audio/unused", status_code=204)
async def delete_unused_audio(doc_id: str, request: Request) -> None:
    """Deletes the audio the book doesn't play (other voices it was heard in
    before). Fine while it plays; 409 while it is exported or parts are being
    made in another voice."""
    await fetch_doc_row(request.app.state.db, doc_id)
    audio_locations.check_not_away(doc_id)
    reason = await audio_retention.delete_unused_audio(request.app, doc_id)
    if reason is not None:
        raise HTTPException(409, f"document {doc_id!r} audio is in use ({reason})")


@router.get("/api/storage/locations")
async def get_storage_locations(request: Request) -> StorageLocations:
    app = request.app
    rows = await app.state.db.execute_fetchall("SELECT id, title FROM documents")
    titles = {r["id"]: r["title"] for r in rows}
    state, moves = audio_locations.state(), app.state.audio_moves

    def read() -> list[StorageLocation]:
        there = audio_locations.look()
        docs = get_docs_dir()
        books: dict[str, int] = {}
        for doc_id in titles:
            if audio_locations.links_in(docs / doc_id):
                at = audio_locations.location_of(docs / doc_id)
                books[at] = books.get(at, 0) + 1
        out: list[StorageLocation] = []
        seen: dict[str, str] = {}
        mounts = drives.mounts()
        own = audio_locations.Location(audio_locations.INTERNAL, str(get_data_dir()), "Kotoba's own folder")
        for x in [own, *state.locations]:
            available = there.get(x.id, True)
            free, total = audio_locations.space(x.path) if available else (None, None)
            drive = drives.drive_of(x.path, mounts) if available else None
            out.append(StorageLocation(
                id=x.id, name=x.name, path=x.path, is_default=x.id == state.default, available=available,
                same_drive_as=seen.get(drive) if drive is not None else None,
                free_bytes=free, total_bytes=total, books=books.get(x.id, 0),
            ))
            if drive is not None:
                seen.setdefault(drive, x.id)
        return out

    locations = await asyncio.to_thread(read)
    active = moves.active
    moving = next((m for m in state.moves if active and m.get("id") == active.get("id")), None)
    return StorageLocations(
        locations=locations,
        moves=[
            StorageMove(
                doc_id=m["doc_id"], title=titles[m["doc_id"]], to=m["to"], error=m["error"],
                state="failed" if m["error"] else "moving" if m is moving else "waiting",
                **({"done_bytes": moves.done_bytes, "total_bytes": moves.total_bytes}
                   if m is moving else {}),
            )
            for m in state.moves if m["doc_id"] in titles
        ],
    )


@router.get("/api/storage/drives")
async def get_drives() -> list[StorageDrive]:
    """To add: the mounted drives that no audio location is on yet. Another
    folder on a drive that has one gives no space, so those aren't offered."""
    def read() -> list[StorageDrive]:
        audio_locations.look()
        mounts = drives.mounts()
        paths = [str(get_data_dir()), *(x.path for x in audio_locations.state().locations)]
        used = {drives.drive_of(p, mounts) for p in paths if os.path.isdir(p)}
        return [StorageDrive(**vars(d)) for d in drives.drives() if drives.drive_of(d.path, mounts) not in used]

    return await asyncio.to_thread(read)


@router.post("/api/storage/locations", status_code=201)
async def add_storage_location(body: StorageLocationAdd, request: Request) -> StorageLocations:
    """A folder, or a whole drive (then Kotoba makes its own folder on it)."""
    rows = await request.app.state.db.execute_fetchall("SELECT library_folder_path FROM settings WHERE id = 1")
    library = [Path(r[0]) for r in rows if r[0]]
    try:
        await asyncio.to_thread(audio_locations.add, body.path, library)
    except audio_locations.LocationError as exc:
        raise HTTPException(400, str(exc)) from exc
    await audio_retention.notify_storage_changed(request.app, "locations")
    return await get_storage_locations(request)


def _location(location_id: str) -> None:
    if location_id != audio_locations.INTERNAL and audio_locations.find(location_id) is None:
        raise HTTPException(404, "That storage location isn't there any more.")


@router.put("/api/storage/locations/{location_id}/default")
async def set_default_location(location_id: str, request: Request) -> StorageLocations:
    """For books that have no audio yet; the others stay where they are."""
    _location(location_id)
    with audio_locations.changing() as s:
        s.default = location_id
    await audio_retention.notify_storage_changed(request.app, "locations")
    return await get_storage_locations(request)


@router.delete("/api/storage/locations/{location_id}")
async def remove_storage_location(location_id: str, request: Request, forget: bool = False) -> StorageLocations:
    """409 while there are books on it. `forget`: a drive that won't come back;
    its books lose their audio, which can be made again."""
    app = request.app
    _location(location_id)
    if location_id == audio_locations.INTERNAL:
        raise HTTPException(409, "Kotoba's own folder can't be removed.")
    there = (await asyncio.to_thread(audio_locations.look)).get(location_id, False)
    if app.state.audio_moves.moving_to(location_id):
        raise HTTPException(409, "A book is being moved to it. Try again in a moment.")

    def stop_using() -> list[str]:
        with audio_store.AUDIO_DELETE_LOCK:
            return audio_locations.stop_using(location_id, forget=forget and not there)

    try:
        books = await asyncio.to_thread(stop_using)
    except audio_locations.LocationError as exc:
        raise HTTPException(409, str(exc)) from exc
    for doc_id in books:
        await audio_retention.forget_audio_and_exports(app, doc_id)
    await asyncio.to_thread(audio_locations.drop, location_id)
    await audio_retention.notify_storage_changed(app, "locations")
    return await get_storage_locations(request)


@router.post("/api/storage/moves")
async def move_audio(body: StorageMoveRequest, request: Request) -> StorageLocations:
    """Goes on in the background, one book at a time, also after a restart."""
    _location(body.to)
    rows = await request.app.state.db.execute_fetchall("SELECT id FROM documents")
    known = {r["id"] for r in rows}
    ids = dict.fromkeys(body.doc_ids)
    if body.all_from is not None:
        ids |= dict.fromkeys(await asyncio.to_thread(lambda at: list(audio_locations.books_at(at)), body.all_from))
    await request.app.state.audio_moves.start([d for d in ids if d in known], body.to)
    return await get_storage_locations(request)


@router.delete("/api/storage/moves/{doc_id}", status_code=204)
async def cancel_move(doc_id: str, request: Request) -> None:
    """The book stays where it is. Also puts away the error of a failed one."""
    await request.app.state.audio_moves.cancel(doc_id)
