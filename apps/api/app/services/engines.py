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
- Proxies the user-uploaded reference-voice endpoints (`add_voice`/
  `delete_voice`, M5) to the target engine's `POST /voices` /
  `DELETE /voices/{id}`, then force-refreshes that engine's cached status
  (publishing `engine.status` with the updated `voices` list if it
  changed) so the picker/upload UI don't have to wait for the next 10s
  poll tick.
- Owns `gpu_mode` (`GpuMode` in `app/models.py`; set via `set_gpu_mode`,
  called from `PUT /api/settings`) — "full" (default), "shared" (a
  background `_shared_idle_loop` unloads any engine, coresident included,
  after `SHARED_IDLE_UNLOAD_S` with no `acquire()`/`synthesize()`
  activity; `Scheduler._next_job` also reads this to cap lookahead to the
  actively-playing document only) or "paused" (`unload_all()` fires
  immediately and `Scheduler._next_job` dispatches nothing while it's
  set). This stacks with, rather than replaces, each engine container's
  own `ENGINE_IDLE_UNLOAD_S` watchdog (`engines/common/server.py`).
- Runs the VRAM governor: a background `_vram_governor_loop` ticks every
  `_vram_governor_interval_s` (~3s), reading the WHOLE card's VRAM usage
  from `app/services/vram.py::VramReader` (host sysfs — sees the desktop
  compositor and any other process on the card, not just this app's own
  engines) and comparing it against a budget (`total - vram_reserve_mb`,
  or `vram_budget_override_mb` if set). Two policies, per the plan's "GPU
  arbitration -> VRAM governor" brief:
    * **Admission** (`acquire()`, before a cold `/load`): refuses to load
      an engine that would push `used_total` over budget, first trying to
      free room by unloading idle engines (LRU by last synth activity,
      never one mid-`synthesize()`). If still over, `acquire()` raises
      `EngineVramWaitError` (a subclass of `EngineUnreachableError`, so
      `Scheduler` backs the engine's dispatch queue off exactly like any
      other transient engine-side failure — no chunk ever burns
      `MAX_ATTEMPTS` over a VRAM wait) and the engine's merged status
      carries a human `waiting_for_vram` reason until admission next
      succeeds.
    * **Pressure shedding** (background tick, e.g. a game just started):
      unloads loaded engines LRU-first while `used_total > budget`; if
      even unloading everything isn't enough (`others` alone exceeds the
      budget), sets `vram_pressure = True`, which `Scheduler._next_job`/
      `_run_job` gate on exactly like `gpu_mode == "paused"` (without
      touching the user's actual stored `gpu_mode`). Clears automatically,
      with hysteresis, once `used_total` again leaves headroom for the
      smallest configured engine.
  Every governor-triggered load refusal or unload publishes `engine.status`
  with a human `reason` (`_publish_governor_action`). `GET /api/gpu`
  (`routers/engines.py`) surfaces the governor's live numbers
  (`EngineManager.vram_status()`). If `VramReader.read()` never succeeds
  (no sysfs, permissions, not Linux), the governor no-ops entirely —
  `vram_status()["available"]` is `False` and neither policy ever fires.

This module never imports `engines/**` (that pulls in torch); it only
speaks HTTP, validated against `app/engine_schemas.py`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

import httpx

from app.config import (
    DEFAULT_EXPECTED_VRAM_MB,
    EngineConfig,
    get_gpu_sysfs_card,
    get_gpu_vram_budget_mb_override,
    get_gpu_vram_reserve_mb_default,
)
from app.engine_schemas import HealthResponse, InfoResponse, SynthesizeResponse, Voice
from app.services.events import GLOBAL_TOPIC, EventBus
from app.services.vram import VramReader, VramUsage

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 10.0
LOAD_POLL_INTERVAL_S = 1.0
LOAD_TIMEOUT_S = 15 * 60.0  # first-run model downloads can be slow
UNLOAD_TIMEOUT_S = 60.0
SYNTH_RETRIES = 3
VOICE_UPLOAD_TIMEOUT_S = 60.0
VOICE_DELETE_TIMEOUT_S = 30.0

# `gpu_mode="shared"` idle-unload window (see `set_gpu_mode`/`_shared_idle_
# loop` below) -- deliberately much shorter than `ENGINE_IDLE_UNLOAD_S`
# (900s default; see engines/common/server.py's own per-container
# watchdog, which this layer is independent of and stacks with) and,
# unlike that watchdog, applied to EVERY engine including coresident ones
# (e.g. Kokoro) -- "shared" mode means "actively hand VRAM back the moment
# nothing is being synthesized", not "keep Kokoro warm forever".
SHARED_IDLE_UNLOAD_S = 60.0
SHARED_IDLE_CHECK_INTERVAL_S = 5.0

# VRAM governor tick interval — see the module docstring's "Runs the VRAM
# governor" section. 3s per the plan: quick enough to react to a game
# suddenly grabbing VRAM without polling sysfs so often it's noisy.
VRAM_GOVERNOR_INTERVAL_S = 3.0


class EngineVoiceError(Exception):
    """Raised by `add_voice`/`delete_voice` for a non-2xx response from the
    engine itself (e.g. 400 validation, 404 unknown voice) — the router
    turns this straight into an `HTTPException(status_code, detail)`.
    Connection-level failures raise `RuntimeError` instead (mirrors
    `_load_and_wait`), which the router maps to 503."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _extract_detail(r: httpx.Response) -> str:
    try:
        body = r.json()
        if isinstance(body, dict) and isinstance(body.get("detail"), str):
            return body["detail"]
    except ValueError:
        pass
    return r.text or f"HTTP {r.status_code}"
SYNTH_BACKOFF_S = 0.5

UNREACHABLE_ERROR = "engine not reachable — is the container running?"


class EngineUnreachableError(RuntimeError):
    """Raised when `EngineManager` could not reach `engine_id` at all —
    connection refused/DNS failure trying to `/load` it, it reported
    `error` while trying to warm up, it never warmed up within
    `LOAD_TIMEOUT_S`, or `/synthesize` kept 503ing ("busy/loading") until
    `SYNTH_RETRIES` ran out — as opposed to `EngineVoiceError` (a real
    4xx/5xx HTTP response from a reachable engine) or a plain httpx
    exception for some other problem. `Scheduler` (see `services/
    scheduler.py`) treats this (plus `httpx.ConnectError`/
    `httpx.TimeoutException`) as "the engine is down", never the chunk's
    fault — it backs the engine's whole queue off and retries forever
    instead of burning a chunk's `MAX_ATTEMPTS` into a permanent
    `failed`."""


class EngineVramWaitError(EngineUnreachableError):
    """Raised by `acquire()` when the VRAM governor refuses to load
    `engine_id` — loading it (even after unloading idle engines to try to
    make room) would push the whole card's used VRAM over budget.
    Subclasses `EngineUnreachableError` on purpose: `Scheduler`'s existing
    transient-failure handling (`_is_engine_unreachable_exc` in
    `services/scheduler.py`) already means "never the chunk's fault, keep
    retrying, back the engine's queue off" — exactly the behavior a VRAM
    wait needs (no chunk should ever burn `MAX_ATTEMPTS` just because
    another app is using the GPU), so this reuses that path unchanged
    rather than teaching the scheduler a second transient-failure shape."""


class EngineManager:
    def __init__(
        self,
        bus: EventBus,
        configs: list[EngineConfig],
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        shared_idle_unload_s: float = SHARED_IDLE_UNLOAD_S,
        shared_idle_check_interval_s: float = SHARED_IDLE_CHECK_INTERVAL_S,
        vram_reader: VramReader | None = None,
        vram_reserve_mb: int | None = None,
        vram_budget_override_mb: int | None = None,
        vram_governor_interval_s: float = VRAM_GOVERNOR_INTERVAL_S,
    ) -> None:
        """`transport` is exposed purely for tests — `httpx.MockTransport`
        wired to a `FakeEngine` (see `tests/fake_engine.py`) lets scheduler/
        acquire tests run without a real engine container. `shared_idle_
        unload_s`/`shared_idle_check_interval_s` are overridable for the
        same reason — a test exercising `_shared_idle_loop` shouldn't have
        to sleep 60 real seconds to observe it fire.

        `vram_reader` defaults to a real `VramReader` reading
        `GPU_SYSFS_CARD` (auto-detect if unset) — tests pass a fake object
        exposing a `.read() -> VramUsage | None` instead. `vram_reserve_mb`/
        `vram_budget_override_mb` default to the `GPU_VRAM_RESERVE_MB`/
        `GPU_VRAM_BUDGET_MB` env vars (see `app/config.py`); the former is
        also live-updatable via `set_vram_reserve_mb` (restored from the
        persisted `settings.vram_reserve_mb` row by `Scheduler.start()`,
        same pattern as `gpu_mode`). `vram_governor_interval_s` is
        overridable so a test doesn't have to wait out a real 3s tick."""
        self.bus = bus
        self.configs: dict[str, EngineConfig] = {c.id: c for c in configs}
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0), transport=transport)
        self._lock = asyncio.Lock()  # arbitration lock (acquire/unload serialized)
        self._cache: dict[str, dict[str, Any]] = {}
        self._cache_lock = asyncio.Lock()  # guards _cache + change-detection
        self._poll_task: asyncio.Task | None = None
        # See `add_recovery_listener` — fired when an engine's merged
        # availability transitions from unreachable/error back to
        # reachable (idle/loading/ready).
        self._recovery_listeners: list[Callable[[str], Any]] = []

        # -- "free the GPU" / GPU-sharing mode (see `set_gpu_mode`) --------
        # `gpu_mode` is read directly by `Scheduler._next_job` (capping
        # lookahead / restricting to the active doc in "shared", refusing
        # to dispatch anything in "paused") and by `_shared_idle_loop`
        # below. Plain attribute, not behind a lock -- every reader/writer
        # already runs on the single asyncio event loop thread.
        self.gpu_mode: str = "full"
        self._last_activity: dict[str, float] = {}
        self._shared_idle_unload_s = shared_idle_unload_s
        self._shared_idle_check_interval_s = shared_idle_check_interval_s
        self._shared_idle_task: asyncio.Task | None = None

        # -- VRAM governor (see the module docstring) -----------------------
        self.vram_reader: VramReader = vram_reader if vram_reader is not None else VramReader(
            card=get_gpu_sysfs_card()
        )
        self.vram_reserve_mb: int = (
            vram_reserve_mb if vram_reserve_mb is not None else get_gpu_vram_reserve_mb_default()
        )
        self.vram_budget_override_mb: int | None = (
            vram_budget_override_mb if vram_budget_override_mb is not None else get_gpu_vram_budget_mb_override()
        )
        self._vram_governor_interval_s = vram_governor_interval_s
        self._vram_governor_task: asyncio.Task | None = None
        self._vram_available = False
        self._vram_last_usage: VramUsage | None = None
        # Set by the governor when even unloading every engine can't bring
        # `used_total` back under budget (some OTHER process alone exceeds
        # it) -- read by `Scheduler` to pause dispatch, same shape as
        # `gpu_mode == "paused"` but independent of the user's stored mode.
        self.vram_pressure: bool = False
        # Per-engine "why acquire() last refused to load this" -- cleared
        # the moment admission next succeeds; merged onto that engine's
        # status by `catalog()`/`get_status()` (see `_merge_vram_wait`).
        self._vram_wait_reason: dict[str, str] = {}
        # Best-known "VRAM this engine will use once loaded" -- seeded from
        # `EngineConfig.expected_vram_mb` (itself defaulted from
        # `DEFAULT_EXPECTED_VRAM_MB` in config.py), refined after every
        # successful `/load` from the observed `vram_used_mb` (see
        # `_load_and_wait`).
        self._expected_vram_mb: dict[str, float] = {
            c.id: float(c.expected_vram_mb) for c in configs if c.expected_vram_mb is not None
        }
        # Engines currently inside a `synthesize()` call -- the governor's
        # LRU shedding/admission-freeing must never unload one of these
        # (see `_lru_unloadable_engine`), matching the requirement that a
        # chunk actively being synthesized is never interrupted for VRAM
        # bookkeeping.
        self._inflight_synth: dict[str, int] = {}

    def note_activity(self, engine_id: str) -> None:
        """Resets `engine_id`'s idle clock for `_shared_idle_loop` — called
        on every `acquire()`/`synthesize()` so a freshly-loaded or actively
        synthesizing engine is never unloaded out from under an in-flight
        job just because dispatch happened to land right after the
        previous activity aged out."""
        self._last_activity[engine_id] = time.monotonic()

    def add_recovery_listener(self, callback: Callable[[str], Any]) -> None:
        """Registers `callback(engine_id)` — sync, or returning a coroutine
        that will be scheduled fire-and-forget — to run whenever
        `engine_id`'s merged `availability` transitions from
        `unreachable`/`error` back to a reachable state. Wired by
        `Scheduler.__init__` to `reset_failed_for_engine`, so a chunk that
        gave up with a transient (engine-side) error while the engine was
        down gets re-queued the moment it's confirmed reachable again,
        rather than waiting for a client to notice and re-poll."""
        self._recovery_listeners.append(callback)

    def _fire_recovery_listeners(self, engine_id: str) -> None:
        for cb in self._recovery_listeners:
            try:
                result = cb(engine_id)
            except Exception:
                logger.exception("engine recovery listener failed for %r", engine_id)
                continue
            if asyncio.iscoroutine(result):
                asyncio.ensure_future(result)

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        # The poll loop does its first pass immediately (not after a 10s
        # sleep) but as a background task, not awaited here — `catalog()`/
        # `voices()` already fill the cache on demand for anything asked
        # about before that first pass lands, and *not* blocking app
        # startup on 4 HTTP round-trips (possibly to unreachable hosts)
        # keeps `/api/events` connectable immediately.
        self._poll_task = asyncio.create_task(self._poll_loop())
        self._shared_idle_task = asyncio.create_task(self._shared_idle_loop())
        self._vram_governor_task = asyncio.create_task(self._vram_governor_loop())

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self._poll_once()
            except Exception:
                logger.exception("engine health poll failed")
            await asyncio.sleep(POLL_INTERVAL_S)

    async def _shared_idle_loop(self) -> None:
        """Background watchdog for `gpu_mode="shared"`: every `_shared_
        idle_check_interval_s`, unloads any loaded engine (coresident or
        not — see the `SHARED_IDLE_UNLOAD_S` comment) that's had no
        `acquire()`/`synthesize()` activity for `_shared_idle_unload_s`.
        A no-op outside "shared" mode ("full" leaves engines loaded per the
        container's own `ENGINE_IDLE_UNLOAD_S`; "paused" already unloaded
        everything via `set_gpu_mode` and `Scheduler` never dispatches a
        job that would reload one)."""
        while True:
            try:
                await asyncio.sleep(self._shared_idle_check_interval_s)
                if self.gpu_mode != "shared":
                    continue
                now = time.monotonic()
                for cfg in list(self.configs.values()):
                    status = self._cache.get(cfg.id)
                    if not status or not status.get("loaded"):
                        continue
                    # `setdefault`, not `.get(..., now)`: an engine found
                    # loaded with no recorded activity yet (e.g. it was
                    # already warm from before this process started, or
                    # from a container-level `/load` outside `acquire()`)
                    # gets its idle clock seeded HERE, once — a plain
                    # `.get(..., now)` would instead read as "just active"
                    # on every single check forever, never idle-unloading.
                    last = self._last_activity.setdefault(cfg.id, now)
                    if now - last > self._shared_idle_unload_s:
                        logger.info(
                            "gpu_mode=shared: unloading %r after %.0fs idle", cfg.id, self._shared_idle_unload_s
                        )
                        await self.unload(cfg.id)
                        self._last_activity.pop(cfg.id, None)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("shared-mode idle unload check failed")

    # -- VRAM governor -----------------------------------------------------

    def set_vram_reserve_mb(self, mb: int) -> None:
        """Live-updates the reserve (see `Settings.vram_reserve_mb` in
        `app/models.py`) — the next governor tick (<=`_vram_governor_
        interval_s`) picks up the new budget on its own; nothing else to
        wake, unlike `set_gpu_mode`, since the governor already polls."""
        self.vram_reserve_mb = mb

    def _read_vram(self) -> VramUsage | None:
        usage = self.vram_reader.read()
        self._vram_available = usage is not None
        if usage is not None:
            self._vram_last_usage = usage
        return usage

    def _budget_mb(self) -> float:
        if self.vram_budget_override_mb is not None:
            return float(self.vram_budget_override_mb)
        total = self._vram_last_usage.total_mb if self._vram_last_usage else 0.0
        return max(total - self.vram_reserve_mb, 0.0)

    def _expected_for(self, engine_id: str) -> float:
        if engine_id in self._expected_vram_mb:
            return self._expected_vram_mb[engine_id]
        return float(DEFAULT_EXPECTED_VRAM_MB.get(engine_id, 1000))

    def _merge_vram_wait(self, status: dict[str, Any]) -> dict[str, Any]:
        return {**status, "waiting_for_vram": self._vram_wait_reason.get(status["id"])}

    async def _publish_governor_action(self, engine_id: str, reason: str) -> None:
        """Publishes `engine.status` for a governor-triggered action (a
        load refusal or a pressure-shedding unload) with a human `reason`
        — independent of `_refresh`'s own change-detection publish, since
        the reason text itself isn't part of the cached status dict this
        merges onto."""
        status = self._cache.get(engine_id)
        if status is None:
            return
        payload = {**self._merge_vram_wait(status), "gpu_action_reason": reason}
        await self.bus.publish(GLOBAL_TOPIC, "engine.status", payload)

    def vram_status(self) -> dict[str, Any]:
        """`GET /api/gpu`'s payload — see `routers/engines.py`. `available`
        is `False` (every numeric field `None`) when `VramReader` has never
        produced a reading (no sysfs, permissions, not Linux) — the
        governor no-ops entirely in that case."""
        usage = self._vram_last_usage
        available = self._vram_available and usage is not None
        engines_mb: dict[str, float] = {
            eid: status["vram_used_mb"]
            for eid, status in self._cache.items()
            if status.get("loaded") and status.get("vram_used_mb") is not None
        }
        others_mb = None
        if usage is not None:
            others_mb = max(usage.used_mb - sum(engines_mb.values()), 0.0)
        return {
            "available": available,
            "total_mb": usage.total_mb if usage else None,
            "used_mb": usage.used_mb if usage else None,
            "budget_mb": self._budget_mb() if available else None,
            "reserve_mb": self.vram_reserve_mb,
            "others_mb": others_mb,
            "engines": engines_mb,
            "pressure": self.vram_pressure,
        }

    def _lru_unloadable_engine(self, *, exclude: str | None = None) -> EngineConfig | None:
        """The loaded, not-currently-synthesizing engine with the oldest
        `note_activity` timestamp — the governor's next eviction candidate
        for both admission (`_vram_admit`) and pressure shedding
        (`_shed_for_pressure`). `exclude` keeps admission from ever trying
        to unload the very engine it's trying to load (irrelevant in
        practice — a not-yet-loaded engine is never "loaded" — but cheap
        insurance). Returns `None` when nothing is eligible (nothing
        loaded, or every loaded engine is mid-`synthesize()`)."""
        candidates: list[tuple[float, EngineConfig]] = []
        for cfg in self.configs.values():
            if cfg.id == exclude:
                continue
            status = self._cache.get(cfg.id)
            if not status or not status.get("loaded"):
                continue
            if self._inflight_synth.get(cfg.id, 0) > 0:
                continue
            candidates.append((self._last_activity.get(cfg.id, 0.0), cfg))
        if not candidates:
            return None
        candidates.sort(key=lambda t: t[0])
        return candidates[0][1]

    async def _vram_admit(self, target: EngineConfig) -> bool:
        """Called from `acquire()` right before a cold `/load` of `target`
        — refuses admission (returning `False`) if loading it would push
        the card's used VRAM over budget even after unloading idle engines
        to make room. Must be called with `self._lock` already held (it
        unloads via `_unload_and_wait` directly, not `unload()`, to avoid
        re-entering the lock)."""
        if self.vram_reader is None:
            return True
        usage = self._read_vram()
        if usage is None:
            return True  # governor disabled -- never block a load
        budget = self._budget_mb()
        expected = self._expected_for(target.id)

        victim = self._lru_unloadable_engine(exclude=target.id)
        while usage.used_mb + expected > budget and victim is not None:
            logger.info(
                "VRAM admission for %r needs room (used=%.0f expected=%.0f budget=%.0f) "
                "-- unloading idle %r first",
                target.id, usage.used_mb, expected, budget, victim.id,
            )
            await self._unload_and_wait(victim)
            self._last_activity.pop(victim.id, None)
            await self._publish_governor_action(
                victim.id, f"unloaded to make room for {target.display_name}"
            )
            usage = self._read_vram()
            if usage is None:
                return True
            budget = self._budget_mb()
            victim = self._lru_unloadable_engine(exclude=target.id)

        if usage.used_mb + expected <= budget:
            self._vram_wait_reason.pop(target.id, None)
            return True

        free_mb = max(budget - usage.used_mb, 0.0)
        reason = f"waiting for VRAM (need {expected:.0f} MB, {free_mb:.0f} MB free)"
        self._vram_wait_reason[target.id] = reason
        logger.warning("VRAM admission refused for %r: %s", target.id, reason)
        await self._publish_governor_action(target.id, reason)
        return False

    async def _vram_governor_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._vram_governor_interval_s)
                await self._vram_tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("VRAM governor tick failed")

    async def _vram_tick(self) -> None:
        usage = self._read_vram()
        if usage is None:
            return
        budget = self._budget_mb()
        if usage.used_mb > budget:
            await self._shed_for_pressure(budget)
            return
        if self.vram_pressure:
            # Hysteresis: only clear once there's headroom for the
            # smallest configured engine, not the instant we dip under
            # budget by one MB -- otherwise a single loaded engine could
            # flap admitted/evicted every tick right at the boundary.
            smallest = min(self._expected_vram_mb.values(), default=0.0)
            if usage.used_mb + smallest <= budget:
                logger.info(
                    "VRAM pressure cleared (%.0f MB used, %.0f MB budget)", usage.used_mb, budget
                )
                self.vram_pressure = False

    async def _shed_for_pressure(self, budget: float) -> None:
        """`used_total > budget` right now (e.g. a game just started) --
        unloads loaded engines LRU-first until back under budget or
        nothing eligible is left. If even unloading everything isn't
        enough, some OTHER process alone exceeds the budget: sets
        `vram_pressure = True` (read by `Scheduler` to pause dispatch)
        rather than looping forever."""
        async with self._lock:
            while True:
                usage = self._read_vram()
                if usage is None:
                    return
                if usage.used_mb <= budget:
                    return
                victim = self._lru_unloadable_engine()
                if victim is None:
                    self.vram_pressure = True
                    logger.warning(
                        "VRAM pressure: %.0f MB used > %.0f MB budget with nothing left to unload "
                        "-- pausing synthesis", usage.used_mb, budget,
                    )
                    return
                reason = f"unloaded to keep {self.vram_reserve_mb / 1024:.1f} GB free for other apps"
                logger.warning("VRAM pressure: unloading %r (%s)", victim.id, reason)
                await self._unload_and_wait(victim)
                self._last_activity.pop(victim.id, None)
                await self._publish_governor_action(victim.id, reason)

    async def stop(self) -> None:
        # Bounded waits: cancelling a task blocked in a running getaddrinfo
        # (engine hostnames don't resolve outside compose) only cancels the
        # coroutine, not the executor thread, and aclose() can then wait on
        # it; harmless for one real shutdown, but a per-test EngineManager
        # makes it hang the suite.
        for task in (self._poll_task, self._shared_idle_task, self._vram_governor_task):
            if task is None:
                continue
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        try:
            await asyncio.wait_for(self._client.aclose(), timeout=5.0)
        except (asyncio.TimeoutError, Exception):
            pass

    # -- GPU-sharing mode ------------------------------------------------

    async def set_gpu_mode(self, mode: str) -> None:
        """Applies a new `gpu_mode` immediately (see `GpuMode` in
        `app/models.py`) — called from `PUT /api/settings`. `"paused"`
        unloads every loaded engine right away rather than waiting for the
        scheduler to notice; `Scheduler._next_job` reads `self.gpu_mode`
        fresh on every dispatch tick, so "shared"'s capped lookahead and
        "full"'s return to unbounded prefetch also need no extra wiring
        here — only a wake-up (see `Scheduler.wake_all_engines`, called by
        the same router handler) so it doesn't wait out `IDLE_POLL_S`."""
        self.gpu_mode = mode
        if mode == "paused":
            await self.unload_all()

    async def unload_all(self) -> None:
        """Unloads every currently-loaded engine, coresident included —
        the "paused"/gaming-now switch, and available standalone for any
        future caller that needs a hard "give the GPU back now"."""
        async with self._lock:
            for cfg in self.configs.values():
                status = self._cache.get(cfg.id)
                if status is None:
                    status = await self._refresh(cfg)
                if status.get("loaded"):
                    await self._unload_and_wait(cfg)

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
                # Short, human reason for inline UI (StatusBanner/engine
                # cards); the raw exception (e.g. "[Errno -3] Temporary
                # failure in name resolution") goes in `error_detail` for a
                # tooltip only — see `apps/web/src/components/
                # engineAvailability.ts`.
                "error": UNREACHABLE_ERROR,
                "error_detail": str(exc),
                "loaded": None,
                "warm": None,
                "device": None,
                "vram_used_mb": None,
                "progress": None,
                "max_chars": None,
                "supports_speed": None,
                "timing_source": None,
                "voice_kind": None,
                "sample_rate": None,
                "license": None,
                "languages": [],
                "voices": [],
            }
        return {
            **base,
            "availability": health.status,
            "error": health.error,
            "error_detail": None,
            "loaded": health.loaded,
            "warm": health.warm,
            "device": health.device,
            "vram_used_mb": health.vram_used_mb,
            "progress": health.progress.model_dump() if health.progress else None,
            "max_chars": info.max_chars,
            "supports_speed": info.supports_speed,
            "timing_source": info.timing_source,
            "voice_kind": info.voice_kind,
            "sample_rate": info.sample_rate,
            "license": info.license,
            "languages": info.languages,
            # `Voice.model_dump()` carries every wire field through
            # (including `language`/`language_label`) without this module
            # needing to know their names individually.
            "voices": [v.model_dump() for v in voices],
        }

    async def _refresh(self, cfg: EngineConfig) -> dict[str, Any]:
        status = await self._fetch_status(cfg)
        async with self._cache_lock:
            prev = self._cache.get(cfg.id)
            self._cache[cfg.id] = status
            changed = prev != status
        if changed:
            await self.bus.publish(GLOBAL_TOPIC, "engine.status", self._merge_vram_wait(status))
            prev_availability = prev.get("availability") if prev else None
            new_availability = status.get("availability")
            if prev_availability in ("unreachable", "error") and new_availability not in ("unreachable", "error"):
                self._fire_recovery_listeners(cfg.id)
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
            out.append(self._merge_vram_wait(status))
        return out

    async def voices(self, engine_id: str) -> list[dict[str, Any]]:
        status = self._cache.get(engine_id)
        if status is None:
            cfg = self.configs.get(engine_id)
            if cfg is None:
                raise KeyError(engine_id)
            status = await self._refresh(cfg)
        return status.get("voices") or []

    async def get_status(self, engine_id: str) -> dict[str, Any]:
        """Cached merged status for one engine (fetching it on demand if
        this is the first time it's been asked about) — the `POST/DELETE
        .../voices` routes use this for their pre-flight `voice_kind`/
        reachability checks."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        status = self._cache.get(engine_id)
        if status is None:
            status = await self._refresh(cfg)
        return self._merge_vram_wait(status)

    # -- voice upload/delete (reference-clip engines, M5) -----------------

    async def add_voice(
        self,
        engine_id: str,
        *,
        filename: str,
        content_type: str | None,
        data: bytes,
        name: str,
    ) -> dict[str, Any]:
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        files = {"file": (filename, data, content_type or "application/octet-stream")}
        form = {"name": name}
        try:
            r = await self._client.post(
                f"{cfg.url}/voices",
                files=files,
                data=form,
                timeout=httpx.Timeout(VOICE_UPLOAD_TIMEOUT_S),
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(f"could not reach engine {engine_id!r} to upload a voice: {exc}") from exc
        if r.status_code >= 400:
            raise EngineVoiceError(r.status_code, _extract_detail(r))
        voice = Voice.model_validate(r.json())
        await self._refresh(cfg)  # updates the cache (+ publishes engine.status if voices changed)
        return voice.model_dump()

    async def delete_voice(self, engine_id: str, voice_id: str) -> None:
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        try:
            r = await self._client.delete(
                f"{cfg.url}/voices/{voice_id}", timeout=httpx.Timeout(VOICE_DELETE_TIMEOUT_S)
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(f"could not reach engine {engine_id!r} to delete a voice: {exc}") from exc
        if r.status_code >= 400:
            raise EngineVoiceError(r.status_code, _extract_detail(r))
        await self._refresh(cfg)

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
                self.note_activity(engine_id)
                return

            for other_id, other_cfg in self.configs.items():
                if other_id == engine_id or other_cfg.coresident:
                    continue
                other_status = self._cache.get(other_id) or await self._refresh(other_cfg)
                if other_status.get("loaded"):
                    await self._unload_and_wait(other_cfg)

            if not await self._vram_admit(cfg):
                raise EngineVramWaitError(self._vram_wait_reason.get(engine_id, "waiting for VRAM"))

            await self._load_and_wait(cfg)
            self.note_activity(engine_id)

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
            raise EngineUnreachableError(f"could not reach engine {cfg.id!r} to load it: {exc}") from exc

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = await self._refresh(cfg)
            if status.get("warm"):
                # Refine the admission table's estimate for next time from
                # what this engine actually reported using once loaded --
                # the static `DEFAULT_EXPECTED_VRAM_MB`/engines.yaml value
                # is only ever a starting guess (see the module docstring).
                if status.get("vram_used_mb") is not None:
                    self._expected_vram_mb[cfg.id] = float(status["vram_used_mb"])
                return
            if status.get("availability") == "error":
                raise EngineUnreachableError(f"engine {cfg.id!r} failed to load: {status.get('error')}")
            await asyncio.sleep(LOAD_POLL_INTERVAL_S)
        raise EngineUnreachableError(f"engine {cfg.id!r} did not warm up within {timeout}s")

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
        self.note_activity(engine_id)
        # See the module docstring / `_lru_unloadable_engine` — the VRAM
        # governor must never unload an engine while it's actually
        # generating, so this window is tracked independent of
        # `_last_activity` (which only records the *timestamp* of last
        # activity, not whether one is in flight right now).
        self._inflight_synth[engine_id] = self._inflight_synth.get(engine_id, 0) + 1
        try:
            payload = {"text": text, "voice": voice, "speed": speed, "seed": seed}
            last_exc: Exception | None = None
            for attempt in range(SYNTH_RETRIES):
                try:
                    r = await self._client.post(
                        f"{cfg.url}/synthesize", json=payload, timeout=httpx.Timeout(1800.0)
                    )
                    if r.status_code == 503:
                        last_exc = EngineUnreachableError(f"engine {engine_id!r} busy/loading: {r.text}")
                    else:
                        r.raise_for_status()
                        self.note_activity(engine_id)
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
        finally:
            self._inflight_synth[engine_id] -= 1
