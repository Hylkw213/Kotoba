"""Automatic engine pool size ("prepare another book whenever there is VRAM
to spare, give it back when another app needs it").

The api only DECIDES; the desktop launcher (apps/desktop/src/scaler.js)
owns the processes. Every `interval_s` the scaler computes a `desired` pool
size for the Kokoro engine and publishes it (`GET /api/engines/pool`, SSE
`engines.pool`); the desktop polls it, spawns/stops engine processes and
tells the api the resulting socket list (`PUT /api/engines/kokoro/pool`).

Algorithm (`next_desired`, pure, unit-tested):

- Not eligible -> 1. Eligible = a GPU with readable VRAM, `gpu_mode ==
  "full"`, downloads not paused, and the engines not on the CPU.
- `want` = queued books (background synthesis, not playing) + 1 if
  something is playing (replica 0 serves playback), clamped to
  `[1, cap]`; `cap` = the `parallel_prepare` limit (NULL = 24) <= 24.
- Pressure (free VRAM < the reserve, the governor's `vram_pressure`, or an
  extra instance refused admission): scale DOWN one engine per tick.
- Otherwise, `want` below the current size: drop to `want` at once.
- `want` above the current size: +1, but only after free VRAM has stayed
  >= reserve + per_engine_mb for `up_hold_s` (and the previous change has
  been applied, i.e. running == desired); the hold restarts after each step
  so the new engine can load before the next is judged.

`per_engine_mb` is measured (mean `vram_used_mb` of the loaded instances),
falling back to the engine's expected VRAM.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import aiosqlite

from app.services.engines import MAX_POOL_SIZE, EngineManager
from app.services.events import GLOBAL_TOPIC, EventBus

logger = logging.getLogger(__name__)

ENGINE_ID = "kokoro"
DEFAULT_INTERVAL_S = 3.0
DEFAULT_UP_HOLD_S = 20.0


def next_desired(
    *,
    current: int,
    running: int,
    want: int,
    cap: int,
    eligible: bool,
    pressure: bool,
    free_mb: float | None,
    reserve_mb: float,
    per_engine_mb: float,
    now: float,
    up_since: float | None,
    up_hold_s: float = DEFAULT_UP_HOLD_S,
) -> tuple[int, float | None]:
    """One scaling step; returns `(desired, up_since)`. See the module
    docstring."""
    cap = max(1, min(cap, MAX_POOL_SIZE))
    want = max(1, min(want, cap))
    if not eligible:
        return 1, None
    if pressure:
        if current > running:  # growth not applied yet: just cancel it
            return max(1, min(running, want)), None
        return max(1, min(current - 1, want)), None
    current = max(1, min(current, cap))
    if want < current:
        return want, None
    if want > current:
        spare = free_mb is not None and free_mb - reserve_mb >= per_engine_mb
        if not spare or running != current:
            return current, None
        if up_since is None:
            return current, now
        if now - up_since >= up_hold_s:
            return current + 1, now
        return current, up_since
    return current, None


class EngineScaler:
    def __init__(
        self,
        engines: EngineManager,
        scheduler: Any,
        db: aiosqlite.Connection,
        bus: EventBus,
        *,
        engine_id: str = ENGINE_ID,
        interval_s: float = DEFAULT_INTERVAL_S,
        up_hold_s: float = DEFAULT_UP_HOLD_S,
        clock=time.monotonic,
    ) -> None:
        self.engines = engines
        self.scheduler = scheduler
        self.db = db
        self.bus = bus
        self.engine_id = engine_id
        self.interval_s = interval_s
        self.up_hold_s = up_hold_s
        self._clock = clock
        self.desired: int | None = None  # None until the first tick: starts at `running`
        self._up_since: float | None = None
        self._limit_setting: int | None = None
        self._reason = "available"
        self._want = 1
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._last_published: tuple | None = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def wake(self) -> None:
        """Re-evaluate now (a setting changed)."""
        self._wake.set()

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("engine scaler tick failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.interval_s)
            except asyncio.TimeoutError:
                pass

    # -- state -------------------------------------------------------------

    def _pool(self):
        return self.engines._pool(self.engines.configs[self.engine_id])

    def _per_engine_mb(self) -> float | None:
        loaded = [
            i.cache["vram_used_mb"]
            for i in self._pool()
            if i.cache and i.cache.get("loaded") and i.cache.get("vram_used_mb")
        ]
        if loaded:
            return float(sum(loaded)) / len(loaded)
        pool = self._pool()
        return float(self.engines._expected_for(pool[0].instance_id)) if pool else None

    def _eligibility(self) -> tuple[bool, str]:
        eng = self.engines
        if eng._all_cpu():
            return False, "cpu"
        if eng.gpu_mode != "full":
            return False, "gpu_mode"
        if getattr(self.scheduler, "downloads_paused", False):
            return False, "downloads_paused"
        if not eng._vram_available or eng._vram_last_usage is None:
            return False, "no_vram_info"
        return True, "available"

    async def _read_limit(self) -> int | None:
        cur = await self.db.execute("SELECT parallel_prepare FROM settings WHERE id = 1")
        row = await cur.fetchone()
        return row["parallel_prepare"] if row is not None else None

    async def _count_want(self) -> int:
        sched = self.scheduler
        docs = await sched._queue.docs_for_engine(self.engine_id)
        queued = sum(1 for d in docs if d["background_synthesis"] and not sched.is_playing(d["id"]))
        playing = sched.playing_doc_id() is not None
        return queued + (1 if playing else 0)

    async def tick(self) -> None:
        eng = self.engines
        eng._read_vram()  # refresh the free-VRAM reading
        pool = self._pool()
        running = len(pool)
        if self.desired is None:
            self.desired = running
        self._limit_setting = await self._read_limit()
        cap = min(self._limit_setting or MAX_POOL_SIZE, MAX_POOL_SIZE)
        eligible, reason = self._eligibility()
        self._want = max(1, await self._count_want()) if eligible else 1
        usage = eng._vram_last_usage
        free = (usage.total_mb - usage.used_mb) if usage else None
        per_engine = self._per_engine_mb() or 0.0
        waiting = any(eng._vram_wait_reason.get(i.instance_id) for i in pool[1:])
        pressure = eligible and (
            eng.vram_pressure or waiting or (free is not None and free < eng.vram_reserve_mb)
        )
        new, self._up_since = next_desired(
            current=self.desired, running=running, want=self._want, cap=cap,
            eligible=eligible, pressure=bool(pressure), free_mb=free,
            reserve_mb=float(eng.vram_reserve_mb), per_engine_mb=per_engine,
            now=self._clock(), up_since=self._up_since, up_hold_s=self.up_hold_s,
        )
        if eligible and reason == "available" and pressure and new <= 1:
            reason = "low_vram"
        elif eligible and cap == 1 and self._limit_setting == 1:
            reason = "limit"
        self._reason = reason
        if new != self.desired:
            logger.info("engine pool: desired %d -> %d (running %d, free %s MB)", self.desired, new, running, free)
        self.desired = new
        await self.publish()

    def snapshot(self) -> dict[str, Any]:
        eng = self.engines
        pool = self._pool()
        usage = eng._vram_last_usage
        eligible, _ = self._eligibility()
        per = self._per_engine_mb()
        return {
            "desired": self.desired if self.desired is not None else len(pool),
            "running": len(pool),
            "limit": min(self._limit_setting or MAX_POOL_SIZE, MAX_POOL_SIZE),
            "limit_setting": self._limit_setting,
            "per_engine_mb": round(per) if per else None,
            "vram_free_mb": round(usage.total_mb - usage.used_mb) if usage else None,
            "reserve_mb": eng.vram_reserve_mb,
            "auto_available": eligible,
            "reason": self._reason,
            "sockets": [i.uds for i in pool if i.uds],
        }

    async def publish(self, force: bool = False) -> None:
        snap = self.snapshot()
        key = (snap["desired"], snap["running"], snap["limit"], snap["auto_available"], snap["reason"],
               round((snap["per_engine_mb"] or 0) / 100))
        if not force and key == self._last_published:
            return
        self._last_published = key
        await self.bus.publish(GLOBAL_TOPIC, "engines.pool", snap)
