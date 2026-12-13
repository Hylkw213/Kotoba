"""Voice models (ADR 0038): `GET /api/models`, `PUT /api/models/{id}`,
`DELETE /api/models/{id}/download`, and `GET /api/engines/processes` for
the desktop app.

The state lives in `app/services/voice_models.py`; changes are published
as `models.changed` on the global SSE stream, with every model's state, so
Settings and the Prepare dialog follow a download without polling.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter()


class ModelUpdate(BaseModel):
    enabled: bool


def _models(request: Request):
    return request.app.state.models


def _check(request: Request, engine_id: str):
    cfg = request.app.state.engines.configs.get(engine_id)
    if cfg is None:
        if any(c.id == engine_id for c, _ in _models(request).unavailable):
            raise HTTPException(409, f"{engine_id!r} can't run on this computer")
        raise HTTPException(404, f"unknown voice model {engine_id!r}")
    return cfg


@router.get("/api/models")
async def list_models(request: Request) -> list[dict]:
    return await _models(request).describe()


@router.put("/api/models/{engine_id}")
async def update_model(engine_id: str, body: ModelUpdate, request: Request) -> list[dict]:
    """Turns a voice model on (the desktop starts its engine, which
    downloads the model the first time) or off (the engine stops; the
    download stays). Kokoro can't be turned off (409)."""
    _check(request, engine_id)
    try:
        await _models(request).set_enabled(engine_id, body.enabled)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return await _models(request).describe()


@router.delete("/api/models/{engine_id}/download")
async def remove_download(engine_id: str, request: Request) -> list[dict]:
    """Turns the model off and deletes its download. Books set to it keep
    their audio; preparing more of them needs it again."""
    _check(request, engine_id)
    try:
        await _models(request).remove_download(engine_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return await _models(request).describe()


@router.get("/api/engines/processes")
async def engine_processes(request: Request) -> dict:
    """For the desktop app: the engines whose processes should run now
    (Kokoro, plus every voice model that is on)."""
    return {"engines": await _models(request).running_ids()}
