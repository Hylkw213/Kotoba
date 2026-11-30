"""`GET /api/storage/audio` (what synthesized audio / exports sit on this
computer) and `DELETE /api/docs/{doc_id}/audio` (delete a doc's chunk audio
now). See docs/audio-retention-plan.md and `services/audio_retention.py`."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.routers.documents import _fetch_doc_row
from app.services import audio_retention

router = APIRouter(tags=["storage"])


@router.get("/api/storage/audio")
async def get_storage_audio(request: Request) -> dict:
    return await audio_retention.storage_audio(request.app)


@router.delete("/api/docs/{doc_id}/audio", status_code=204)
async def delete_doc_audio(doc_id: str, request: Request) -> None:
    """Same safety skips as the hourly cleanup, except the playing doc is
    allowed once playback has stopped (409 while it is playing). An
    exporting doc is also 409. A queued/downloaded doc is allowed: this is
    the user removing a download, so it is dequeued and its audio mode
    drops to 'save' first (else the scheduler would re-synthesize it at
    once). Exports are untouched."""
    app = request.app
    await _fetch_doc_row(app.state.db, doc_id)
    reason = await audio_retention._busy_reason(app, doc_id, allow_queued=True)
    if reason is not None:
        raise HTTPException(409, f"document {doc_id!r} audio is in use ({reason})")
    await audio_retention.remove_download(app, doc_id)
    await audio_retention.delete_doc_audio(app, doc_id)
    await app.state.db.execute("UPDATE documents SET audio_last_used_at = NULL WHERE id = ?", (doc_id,))
    await app.state.db.commit()
    await audio_retention.notify_storage_changed(app, "delete", doc_id)
