"""`EngineManager` — GPU arbitration + health caching + the API's client to
the engine HTTP contract (see plan "Architecture -> GPU arbitration").

One instance lives on `app.state.engines`, created in the lifespan. It:

- Polls every engine's `/health` + `/info` + `/voices` every 10s (also
  on-demand the first time a given engine is asked about, so callers never
  see an empty cache), merges them into one status dict per engine, and
  publishes `engine.status` on the global SSE topic only when something
  about that engine's merged status actually changed.
- Serializes GPU arbitration under one `asyncio.Lock` (`acquire`): unload
  every other loaded, non-coresident engine, then load (if needed) and
  wait for the target to report `warm=true`.
- Wraps `/synthesize` with a small retry policy (503 "still loading" /
  connection errors -> retry with backoff).

This module never imports `engines/**` (that pulls in torch); it only
speaks HTTP, validated against `app/engine_schemas.py`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from app.config import EngineConfig
from app.engine_schemas import HealthResponse, InfoResponse, SynthesizeResponse, Voice
from app.services.events import GLOBAL_TOPIC, EventBus

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 10.0
LOAD_POLL_INTERVAL_S = 1.0
LOAD_TIMEOUT_S = 15 * 60.0  # first-run model downloads can be slow
UNLOAD_TIMEOUT_S = 60.0
SYNTH_RETRIES = 3
SYNTH_BACKOFF_S = 0.5


class EngineManager:
    def __init__(
        self,
        bus: EventBus,
        configs: list[EngineConfig],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """`transport` is exposed purely for tests — `httpx.MockTransport`
        wired to a `FakeEngine` (see `tests/fake_engine.py`) lets scheduler/
        acquire tests run without a real engine container."""
        self.bus = bus
        self.configs: dict[str, EngineConfig] = {c.id: c for c in configs}
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0), transport=transport)
        self._lock = asyncio.Lock()  # arbitration lock (acquire/unload serialized)
        self._cache: dict[str, dict[str, Any]] = {}
        self._cache_lock = asyncio.Lock()  # guards _cache + change-detection
        self._poll_task: asyncio.Task | None = None

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        # The poll loop does its first pass immediately (not after a 10s
        # sleep) but as a background task, not awaited here — `catalog()`/
        # `voices()` already fill the cache on demand for anything asked
        # about before that first pass lands, and *not* blocking app
        # startup on 4 HTTP round-trips (possibly to unreachable hosts)
        # keeps `/api/events` connectable immediately.
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self._poll_once()
            except Exception:
                logger.exception("engine health poll failed")
            await asyncio.sleep(POLL_INTERVAL_S)

    async def stop(self) -> None:
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except (asyncio.CancelledError, Exception):
                pass
        await self._client.aclose()

    async def _poll_once(self) -> None:
        for cfg in self.configs.values():
            await self._refresh(cfg)

    # -- status --------------------------------------------------------

    async def _fetch_status(self, cfg: EngineConfig) -> dict[str, Any]:
        base: dict[str, Any] = dict(
            id=cfg.id,
            display_name=cfg.display_name,
            coresident=cfg.coresident,
            default_voice=cfg.default_voice,
        )
        try:
            health_r, info_r, voices_r = await asyncio.gather(
                self._client.get(f"{cfg.url}/health"),
                self._client.get(f"{cfg.url}/info"),
                self._client.get(f"{cfg.url}/voices"),
            )
            health_r.raise_for_status()
            info_r.raise_for_status()
            voices_r.raise_for_status()
            health = HealthResponse.model_validate(health_r.json())
            info = InfoResponse.model_validate(info_r.json())
            voices = [Voice.model_validate(v) for v in voices_r.json()]
        except (httpx.HTTPError, ValueError) as exc:
            return {
                **base,
                "availability": "unreachable",
                "error": str(exc),
                "loaded": None,
                "warm": None,
                "device": None,
                "progress": None,
                "max_chars": None,
                "supports_speed": None,
                "timing_source": None,
                "voice_kind": None,
                "sample_rate": None,
                "voices": [],
            }
        return {
            **base,
            "availability": health.status,
            "error": health.error,
            "loaded": health.loaded,
            "warm": health.warm,
            "device": health.device,
            "progress": health.progress.model_dump() if health.progress else None,
            "max_chars": info.max_chars,
            "supports_speed": info.supports_speed,
            "timing_source": info.timing_source,
            "voice_kind": info.voice_kind,
            "sample_rate": info.sample_rate,
            "voices": [v.model_dump() for v in voices],
        }

    async def _refresh(self, cfg: EngineConfig) -> dict[str, Any]:
        status = await self._fetch_status(cfg)
        async with self._cache_lock:
            prev = self._cache.get(cfg.id)
            self._cache[cfg.id] = status
            changed = prev != status
        if changed:
            await self.bus.publish(GLOBAL_TOPIC, "engine.status", status)
        return status

    def get_cached(self, engine_id: str) -> dict[str, Any] | None:
        return self._cache.get(engine_id)

    async def catalog(self) -> list[dict[str, Any]]:
        """The merged catalog for `GET /api/engines` — cached values, filled
        on demand for any engine not polled yet."""
        out = []
        for cfg in self.configs.values():
            status = self._cache.get(cfg.id)
            if status is None:
                status = await self._refresh(cfg)
            out.append(status)
        return out

    async def voices(self, engine_id: str) -> list[dict[str, Any]]:
        status = self._cache.get(engine_id)
        if status is None:
            cfg = self.configs.get(engine_id)
            if cfg is None:
                raise KeyError(engine_id)
            status = await self._refresh(cfg)
        return status.get("voices") or []

    # -- arbitration ---------------------------------------------------

    async def acquire(self, engine_id: str) -> None:
        """Ensures `engine_id` is loaded and warm, unloading every other
        loaded non-coresident engine first. Cheap (a status refresh + no
        HTTP `/load`) if the target is already loaded and warm."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")

        async with self._lock:
            status = await self._refresh(cfg)
            if status.get("warm") and status.get("availability") not in ("unreachable", "error"):
                return

            for other_id, other_cfg in self.configs.items():
                if other_id == engine_id or other_cfg.coresident:
                    continue
                other_status = self._cache.get(other_id) or await self._refresh(other_cfg)
                if other_status.get("loaded"):
                    await self._unload_and_wait(other_cfg)

            await self._load_and_wait(cfg)

    async def unload(self, engine_id: str) -> None:
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        async with self._lock:
            await self._unload_and_wait(cfg)

    async def _unload_and_wait(self, cfg: EngineConfig, timeout: float = UNLOAD_TIMEOUT_S) -> None:
        try:
            await self._client.post(f"{cfg.url}/unload")
        except httpx.HTTPError as exc:
            logger.warning("unload request to %s failed: %s", cfg.id, exc)
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = await self._refresh(cfg)
            if not status.get("loaded"):
                return
            await asyncio.sleep(LOAD_POLL_INTERVAL_S)
        logger.warning("timed out waiting for %s to unload", cfg.id)

    async def _load_and_wait(self, cfg: EngineConfig, timeout: float = LOAD_TIMEOUT_S) -> None:
        try:
            await self._client.post(f"{cfg.url}/load")
        except httpx.HTTPError as exc:
            raise RuntimeError(f"could not reach engine {cfg.id!r} to load it: {exc}") from exc

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = await self._refresh(cfg)
            if status.get("warm"):
                return
            if status.get("availability") == "error":
                raise RuntimeError(f"engine {cfg.id!r} failed to load: {status.get('error')}")
            await asyncio.sleep(LOAD_POLL_INTERVAL_S)
        raise TimeoutError(f"engine {cfg.id!r} did not warm up within {timeout}s")

    # -- synthesis -------------------------------------------------------

    async def synthesize(
        self,
        engine_id: str,
        text: str,
        voice: str,
        speed: float = 1.0,
        seed: int | None = None,
    ) -> SynthesizeResponse:
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        payload = {"text": text, "voice": voice, "speed": speed, "seed": seed}
        last_exc: Exception | None = None
        for attempt in range(SYNTH_RETRIES):
            try:
                r = await self._client.post(
                    f"{cfg.url}/synthesize", json=payload, timeout=httpx.Timeout(1800.0)
                )
                if r.status_code == 503:
                    last_exc = RuntimeError(f"engine {engine_id!r} busy/loading: {r.text}")
                else:
                    r.raise_for_status()
                    return SynthesizeResponse.model_validate(r.json())
            except httpx.ConnectError as exc:
                last_exc = exc
            except httpx.HTTPStatusError as exc:
                # 4xx (bad text) won't be fixed by retrying.
                if exc.response is not None and exc.response.status_code < 500:
                    raise
                last_exc = exc
            if attempt < SYNTH_RETRIES - 1:
                await asyncio.sleep(SYNTH_BACKOFF_S * (2**attempt))
        assert last_exc is not None
        raise last_exc
