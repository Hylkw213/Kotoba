"""`GET /api/storage/audio` (what synthesized audio / exports sit on this
computer) and `DELETE /api/docs/{doc_id}/audio` (delete a doc's chunk audio
now). See docs/archive/audio-retention-plan.md and `services/audio_retention.py`."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.services.documents import fetch_doc_row
from app.services import audio_retention, generation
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
    reason = await audio_retention.delete_unused_audio(request.app, doc_id)
    if reason is not None:
        raise HTTPException(409, f"document {doc_id!r} audio is in use ({reason})")
