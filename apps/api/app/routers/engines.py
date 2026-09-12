"""`GET /api/engines`, `GET /api/health`.

Merges the static catalog (`app/engines.yaml`) with each engine's live
`/health` + `/info`. An engine that can't be reached (container not up,
still building, network error) is reported with `availability: "unreachable"`
rather than failing the whole request — the plan calls for engines to show
up "greyed-out with the reason" in the UI.
"""

from __future__ import annotations

import asyncio
from typing import Literal

import httpx
from fastapi import APIRouter
from pydantic import BaseModel

from app.config import EngineConfig, load_engine_configs
from app.engine_schemas import HealthResponse, InfoResponse

router = APIRouter()

_TIMEOUT = httpx.Timeout(2.0)

Availability = Literal["ready", "idle", "loading", "error", "unreachable"]


class EngineCatalogEntry(BaseModel):
    id: str
    display_name: str
    url: str
    coresident: bool
    default_voice: str | None
    availability: Availability
    error: str | None = None

    # From /health, when reachable.
    loaded: bool | None = None
    warm: bool | None = None
    device: str | None = None

    # From /info, when reachable.
    version: str | None = None
    license: str | None = None
    max_chars: int | None = None
    supports_speed: bool | None = None
    timing_source: str | None = None
    voice_kind: str | None = None
    sample_rate: int | None = None


async def _fetch_status(client: httpx.AsyncClient, cfg: EngineConfig) -> EngineCatalogEntry:
    base = dict(
        id=cfg.id,
        display_name=cfg.display_name,
        url=cfg.url,
        coresident=cfg.coresident,
        default_voice=cfg.default_voice,
    )
    try:
        health_r, info_r = await asyncio.gather(
            client.get(f"{cfg.url}/health"), client.get(f"{cfg.url}/info")
        )
        health_r.raise_for_status()
        info_r.raise_for_status()
        health = HealthResponse.model_validate(health_r.json())
        info = InfoResponse.model_validate(info_r.json())
    except (httpx.HTTPError, ValueError) as exc:
        return EngineCatalogEntry(**base, availability="unreachable", error=str(exc))

    return EngineCatalogEntry(
        **base,
        availability=health.status,
        error=health.error,
        loaded=health.loaded,
        warm=health.warm,
        device=health.device,
        version=info.version,
        license=info.license,
        max_chars=info.max_chars,
        supports_speed=info.supports_speed,
        timing_source=info.timing_source,
        voice_kind=info.voice_kind,
        sample_rate=info.sample_rate,
    )


async def _catalog() -> list[EngineCatalogEntry]:
    configs = load_engine_configs()
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        return await asyncio.gather(*(_fetch_status(client, cfg) for cfg in configs))


@router.get("/api/engines", response_model=list[EngineCatalogEntry])
async def get_engines() -> list[EngineCatalogEntry]:
    return await _catalog()


@router.get("/api/health")
async def get_health() -> dict:
    entries = await _catalog()
    return {
        "status": "ok",
        "engines": {e.id: e.availability for e in entries},
    }
