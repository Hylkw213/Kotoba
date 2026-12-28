"""Voice models (ADR 0038): `GET /api/models`, `PUT /api/models/{id}`,
`DELETE /api/models/{id}/download`, and `GET /api/engines/processes` for
the desktop app.

The state lives in `app/services/voice_models.py`; changes are published
as `models.changed` on the global SSE stream, with every model's state, so
Settings and the Prepare dialog follow a download without polling.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute)


class ModelUpdate(BaseModel):
    enabled: bool


class PackagesUpdate(BaseModel):
    """How far the desktop app is with installing the Python packages the
    voice models need besides their weights (a CPU runtime, ADR 43)."""

    download_mb: int = Field(ge=0, le=100_000)  # still to download; 0: all there
    pct: float | None = Field(default=None, ge=0, le=100)  # while installing
    error: str | None = Field(default=None, max_length=500)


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
    """`enabled: true` downloads a voice model (its engine starts and
    fetches it); `false` cancels a download that is running. There is no
    on/off any more (ADR 0038): a downloaded model's engine runs only while
    something needs it."""
    _check(request, engine_id)
    try:
        if body.enabled:
            await _models(request).download(engine_id)
        else:
            await _models(request).cancel_download(engine_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return await _models(request).describe()


@router.delete("/api/models/{engine_id}/download")
async def remove_download(engine_id: str, request: Request) -> list[dict]:
    """Deletes a model's download (409 while it is in use). Books set to it
    keep their audio; preparing more of them needs it again."""
    _check(request, engine_id)
    try:
        await _models(request).remove_download(engine_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return await _models(request).describe()


@router.get("/api/engines/processes")
async def engine_processes(request: Request) -> dict:
    """Which engine processes should run now, for the program that starts and
    stops them (ADR 54: the desktop app; the worktree hub reads `engines`).

    `engines`: the ids (Kokoro, plus each voice model something needs; see
    services/voice_models.py). `counts`: how many processes of each
    (services/engine_scaler.py). `sockets`: the ones the api uses now, first =
    replica 0, for each engine that has unix sockets; the launcher corrects
    them with `PUT /api/engines/{id}/pool`."""
    ids = await _models(request).running_ids()
    scaler = request.app.state.scaler
    return {
        "engines": ids,
        "counts": scaler.counts(ids),
        "sockets": scaler.sockets(ids),
    }


@router.put("/api/engines/packages", status_code=204)
async def update_packages(body: PackagesUpdate, request: Request) -> None:
    """For the desktop app: see `PackagesUpdate`."""
    await _models(request).set_packages(body.download_mb, body.pct, body.error)
