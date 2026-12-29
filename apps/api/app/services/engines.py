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
- Hands VRAM back when there's nothing to do: a background
  `_idle_unload_loop` unloads any engine replica, coresident included,
  after `IDLE_UNLOAD_S` with no `acquire()`/`synthesize()` activity. This
  stacks with, rather than replaces, each engine container's own
  `ENGINE_IDLE_UNLOAD_S` watchdog (`engines/common/server.py`). (There used
  to be a global `gpu_mode` -- full/balanced/paused -- here; ADR 35 removed
  it: per-book audio modes, the pool scaler and this idle unload cover it.)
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
      `_run_job` gate on to stop dispatching. Clears automatically,
      with hysteresis, once `used_total` again leaves headroom for the
      smallest configured engine.
  Every governor-triggered load refusal or unload publishes `engine.status`
  with a human `reason` (`_publish_governor_action`). `GET /api/gpu`
  (`routers/engines.py`) surfaces the governor's live numbers
  (`EngineManager.vram_status()`). If `VramReader.read()` never succeeds
  (no sysfs, permissions, not Linux), the governor no-ops entirely —
  `vram_status()["available"]` is `False` and neither policy ever fires.

Replica pools (M12)
--------------------
An engine id can back onto more than one running container — today only
Kokoro does (`engines.yaml`'s `replica_urls`), because a single Kokoro
process's own `_prepare_lock`/`_synth_lock` (`engines/common/server.py`)
cap real GPU concurrency at ~2 in-flight chunks no matter how many HTTP
requests `Scheduler` fires at the one URL; several independent Kokoro
*processes*, each with its own pair of locks, is the actual fix (see the
M12 spec). Internally, every `EngineConfig` resolves to a *pool* —
`self._pool(cfg)`, a `list[EngineInstance]`, index 0 always being `cfg.url`
— and a non-replicated engine (everything except Kokoro today) simply has
a pool of size 1.

Phase 1 made `EngineManager` pool-AWARE (VRAM admission/eviction reasons
per instance, not per engine — see `_lru_unloadable_instance`/`_vram_
admit_instance`) without anything yet DISPATCHING across a pool -- every
caller still only used the single-instance-shaped API (`acquire(engine_
id)`, `synthesize(engine_id, ...)`, `unload(engine_id)`), which always
resolves to replica 0 (`EngineInstance.instance_id == engine_id` for
index 0 by construction; see that class). Phase 2 (`Scheduler`, see
`services/scheduler/__init__.py`'s docstring) is the actual dispatcher: one
instance ("the reserved instance", always replica 0) handles priority/
position work, every other instance works on the one queued book being
prepared, all of them together (ADR 36), through the pool-aware surface
below.

Pool-aware surface (built in Phase 1, driven by `Scheduler` since Phase 2):
  - `list_instances(engine_id)` — one status dict per replica (this
    replica's OWN loaded/warm/availability, not the merged view).
  - `acquire_instance(instance_id)` / `unload_instance(instance_id)` —
    load or unload one named replica; `acquire(engine_id)` is exactly `acquire_instance(engine_id)`
    (bare engine id == replica 0's instance id).
  - `synthesize_instance(instance_id, ...)` — `synthesize(engine_id, ...)`
    restricted to one named replica.

Same-engine replicas are mutually coresident with each other BY
CONSTRUCTION, independent of the `coresident` flag in `engines.yaml`
(which is only ever about competition between DIFFERENT engines): loading
a second Kokoro replica never evicts the first (see `_acquire_instance`'s
eviction loop, which skips `other_id == cfg.id` entirely — it only ever
evicts OTHER engines' instances). Loading a different, non-coresident
engine (a hypothetical heavy one) still evicts EVERY instance of Kokoro and every
other non-coresident engine, same cross-engine rule as before pools
existed, just now applied per instance instead of assuming one URL each.

`catalog()`/`get_status()`/`voices()` still return exactly one merged
entry per engine id — the wire shape `GET /api/engines` produces has not
changed and must not (the frontend has zero notion of replicas). See
`_merge_instances` for the merge rules across a pool, and note a pool of
size 1 merges to byte-for-byte the same dict as before pools existed (the
whole point — see that method's docstring).

This module never imports `engines/**` (that pulls in torch); it only
speaks HTTP, validated against `app/engine_schemas.py`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from app.config import (
    get_engine_device,
    get_engine_token,
    get_engine_uds,
    DEFAULT_EXPECTED_VRAM_MB,
    EngineConfig,
    get_gpu_vram_budget_mb_override,
    get_gpu_vram_reserve_mb_default,
)
from app.engine_schemas import HealthResponse, InfoResponse, SynthesizeResponse, Voice
from app.atomic_write import write_atomic
from app.services.events import GLOBAL_TOPIC, EventBus
from app.services import synth_split
from app.services.background import start_task
from app.services.engine_speed import EngineSpeed
from app.services.vram import NoVram, VramReader, VramUsage, default_vram_reader

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 10.0
LOAD_POLL_INTERVAL_S = 1.0
LOAD_TIMEOUT_S = 15 * 60.0  # first-run model downloads can be slow
UNLOAD_TIMEOUT_S = 60.0
SYNTH_RETRIES = 3

# Idle-unload window (see `_idle_unload_loop` below) -- deliberately much
# shorter than `ENGINE_IDLE_UNLOAD_S` (900s default; see engines/common/
# server.py's own per-container watchdog, which this layer is independent of
# and stacks with) and, unlike that watchdog, applied to EVERY engine
# including coresident ones (e.g. Kokoro): hand VRAM back the moment nothing
# is being synthesized, rather than keep Kokoro warm forever. A stream/save
# book's lookahead refills in bursts (scheduler `LOOKAHEAD_*`) with room for
# this window in between.
IDLE_UNLOAD_S = 60.0
IDLE_CHECK_INTERVAL_S = 5.0

# VRAM governor tick interval — see the module docstring's "Runs the VRAM
# governor" section. 3s per the plan: quick enough to react to a game
# suddenly grabbing VRAM without polling sysfs so often it's noisy.
VRAM_GOVERNOR_INTERVAL_S = 3.0


SYNTH_BACKOFF_S = 0.5

UNREACHABLE_ERROR = "engine not reachable — is it running?"
# The desktop app opens its window first and starts the voice after it (ADR
# 56): this long an engine that never answered yet reads "loading", not "is it
# running?".
STARTING_GRACE_S = 60.0
STARTING_POLL_S = 0.2
# After the graphics card had no room for a voice that speaks on the CPU, this
# long until it is asked again.
GPU_RETRY_S = 30.0
# The same after its process died on the way there: a broken driver would do that
# every time, and the CPU works.
GPU_CRASH_RETRY_S = 1800.0


class EngineUnreachableError(RuntimeError):
    """Raised when `EngineManager` could not reach `engine_id` at all —
    connection refused/DNS failure trying to `/load` it, it reported
    `error` while trying to warm up, it never warmed up within
    `LOAD_TIMEOUT_S`, or `/synthesize` kept 503ing ("busy/loading") until
    `SYNTH_RETRIES` ran out — as opposed to a real 4xx/5xx HTTP response
    from a reachable engine, or a plain httpx
    exception for some other problem. `Scheduler` (see `services/
    scheduler/job_runner.py`) treats this (plus `httpx.ConnectError`/
    `httpx.TimeoutException`) as "the engine is down", never the chunk's
    fault — it backs the engine's whole queue off and retries forever
    instead of burning a chunk's `MAX_ATTEMPTS` into a permanent
    `failed`."""


class EngineBadResponseError(RuntimeError):
    """The engine answered `/synthesize` with something unusable: a body
    that isn't valid JSON or doesn't match `SynthesizeResponse`, audio that
    can't be decoded, or no audio at all for speakable text. That's the
    engine's fault (a model glitch, a half-written answer from a process
    that was dying), not the part's, so the scheduler tags it
    `[transient]` and backs the engine off (`_is_engine_side_exc` in
    `services/scheduler/job_runner.py`) instead of failing the part for
    good."""


class EngineVramWaitError(EngineUnreachableError):
    """Raised by `acquire()` when the VRAM governor refuses to load
    `engine_id` — loading it (even after unloading idle engines to try to
    make room) would push the whole card's used VRAM over budget.
    Subclasses `EngineUnreachableError` on purpose: `Scheduler`'s existing
    transient-failure handling (`_is_engine_unreachable_exc` in
    `services/scheduler/`) already means "never the chunk's fault, keep
    retrying, back the engine's queue off" — exactly the behavior a VRAM
    wait needs (no chunk should ever burn `MAX_ATTEMPTS` just because
    another app is using the GPU), so this reuses that path unchanged
    rather than teaching the scheduler a second transient-failure shape."""


# Hard cap on a replica pool's size (engine scaling, services/engine_scaler.py).
MAX_POOL_SIZE = 24


@dataclass
class EngineInstance:
    """One replica in a logical engine's pool (see the module docstring's
    "Replica pools" section) — its own URL, independently loadable/
    unloadable, with its own cached `/health` + `/info` + `/voices` result
    (`cache`, kept fresh by `EngineManager._refresh_instance`). A
    non-replicated engine (everything except Kokoro today) has exactly one
    of these, `index=0`.

    `instance_id` is what every pool-aware method (`list_instances`,
    `acquire_instance`, `synthesize_instance`, `unload_instance`) takes or
    returns. It's the bare engine id for `index == 0` — DELIBERATELY, not
    just for readability: it's what makes `EngineManager`'s internal
    per-instance dicts (`_last_activity`, `_inflight_synth`, `_vram_wait_
    reason`, `_expected_vram_mb`) collapse to exactly the bare-engine-id-
    keyed dicts every caller and test predating pools already assumes,
    for any engine whose pool has only ever had one instance. Replica 1+
    gets `f"{engine_id}#{index}"`."""

    engine_id: str
    index: int
    url: str
    # The last `_fetch_instance_status` result for THIS replica specifically
    # (as opposed to `EngineManager._cache`, the MERGED per-engine view) —
    # `None` until the first refresh, same "fill on demand" convention as
    # the rest of this module.
    cache: dict[str, Any] | None = None
    # This replica's own unix socket (`ENGINE_UDS_<ID>`), or None to use
    # the manager's shared client.
    uds: str | None = None

    @property
    def instance_id(self) -> str:
        return self.engine_id if self.index == 0 else f"{self.engine_id}#{self.index}"


# Ranks `EngineInstance.cache["availability"]` for `_merge_instances` —
# lower is "more useful to report for the pool as a whole". `ready` and
# `loading` are self-explanatory positives; `idle` (reachable, nothing
# loaded) beats `error` (reachable, but something actually went wrong)
# which beats `unreachable` (the container isn't even answering) — an idle
# replica is a perfectly fine one to route work to, an errored one needs
# attention, and an unreachable one is the least actionable of all. Only
# matters when a pool's replicas disagree, which in steady state (same
# image, same model, started together) should be rare/transient.
# What a parked engine (`EngineManager.parked`) keeps showing from when it
# last ran.
_KNOWN_FIELDS = (
    "voices", "languages", "license", "sample_rate", "timing_source", "max_chars", "supports_speed",
    "supports_voice_management", "supports_blends", "voice_design_languages", "voice_clone_languages",
    "voice_pace_languages",
)

_AVAILABILITY_RANK = {"ready": 0, "loading": 1, "idle": 2, "error": 3, "unreachable": 4}


def _merge_tristate(values: list[bool | None]) -> bool | None:
    """Merges one tri-state field (`loaded`/`warm`, each `True`/`False`/
    `None`-if-unreachable) across a pool's instances: `True` if ANY
    instance reports `True`; `None` only if EVERY instance is unreachable
    (mirrors a single unreachable instance's own `None` for that field);
    otherwise `False` (at least one instance is reachable and answered,
    none said `True`). For a pool of size 1 this is just that instance's
    own value, unchanged — the identity `_merge_instances` depends on."""
    if any(v is True for v in values):
        return True
    if all(v is None for v in values):
        return None
    return False


class EngineManager:
    def __init__(
        self,
        bus: EventBus,
        configs: list[EngineConfig],
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        idle_unload_s: float = IDLE_UNLOAD_S,
        idle_check_interval_s: float = IDLE_CHECK_INTERVAL_S,
        vram_reader: VramReader | None = None,
        vram_reserve_mb: int | None = None,
        vram_budget_override_mb: int | None = None,
        vram_governor_interval_s: float = VRAM_GOVERNOR_INTERVAL_S,
    ) -> None:
        """`transport` is exposed purely for tests — `httpx.MockTransport`
        wired to a `FakeEngine` (see `tests/fake_engine.py`) lets scheduler/
        acquire tests run without a real engine container. `idle_
        unload_s`/`idle_check_interval_s` are overridable for the
        same reason — a test exercising `_idle_unload_loop` shouldn't have
        to sleep 60 real seconds to observe it fire.

        `vram_reader` defaults to a real `VramReader` reading
        `GPU_SYSFS_CARD` (auto-detect if unset) — tests pass a fake object
        exposing a `.read() -> VramUsage | None` instead. `vram_reserve_mb`/
        `vram_budget_override_mb` default to the `GPU_VRAM_RESERVE_MB`/
        `GPU_VRAM_BUDGET_MB` env vars (see `app/config.py`); the former is
        also live-updatable via `set_vram_reserve_mb` (restored from the
        persisted `settings.vram_reserve_mb` row by `Scheduler.start()`,
        on startup). `vram_governor_interval_s` is
        overridable so a test doesn't have to wait out a real 3s tick."""
        self.bus = bus
        self.configs: dict[str, EngineConfig] = {c.id: c for c in configs}
        engine_token = get_engine_token()
        engine_uds = get_engine_uds()
        self._shared_transport = transport  # only ever a test-injected one
        if transport is None and engine_uds:
            # Desktop app (ADR 0030): the engine listens on a unix socket,
            # not a TCP port. The URL's host is ignored by the transport
            # and only becomes the Host header (desktop uses http://kotoba).
            transport = httpx.AsyncHTTPTransport(uds=engine_uds)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            transport=transport,
            headers={"Authorization": f"Bearer {engine_token}"} if engine_token else None,
        )
        # Injected (test) transports serve every instance; otherwise an
        # instance with its own `uds` gets a lazily-built client (`_http`).
        self._uds_clients: dict[str, httpx.AsyncClient] = {}
        self._engine_token = engine_token
        # How fast each engine makes audio here (services/engine_speed.py);
        # set by the app's lifespan, None in tests that don't care.
        self.speed: EngineSpeed | None = None
        self._lock = asyncio.Lock()  # arbitration lock (acquire/unload serialized)
        # Best-known "VRAM this REPLICA will use once loaded" -- seeded (by
        # `_pool()`, called just below) from its engine's `EngineConfig.
        # expected_vram_mb` where one was set explicitly; otherwise left
        # unseeded so `_expected_for`'s `DEFAULT_EXPECTED_VRAM_MB` fallback
        # stays live rather than frozen in here at construction time (see
        # `_pool`'s own comment on this). Refined after every successful
        # `/load` from that replica's own observed `vram_used_mb` (see
        # `_load_instance_and_wait`). Declared before `self._instances`
        # below because building the very first pool already seeds this.
        self._expected_vram_mb: dict[str, float] = {}
        # engine_id -> its replica pool (see `EngineInstance` and the module
        # docstring's "Replica pools" section). Built lazily/self-healingly
        # by `_pool()`, not just once here, because several existing tests
        # replace `self.configs` wholesale *after* construction with fresh
        # `EngineConfig`s for different engine ids entirely (e.g.
        # `tests/test_engines_router.py::_swap_engine`) — `_pool()`
        # reconciles that on next use instead of this dict going stale.
        # Still populated up front for every engine passed in here so the
        # common (non-test-swap) case never pays a rebuild on first use.
        self._instances: dict[str, list[EngineInstance]] = {}
        for cfg in configs:
            self._pool(cfg)
        self._cache: dict[str, dict[str, Any]] = {}
        # Voice models whose engine process is stopped on purpose (ADR 0038:
        # it runs only while something needs it; `voice_models.py` keeps
        # this set). Such an engine reads as "idle", not unreachable, with
        # the voices it had when it last ran (`_known`), so pickers still
        # list them and nothing reports it as broken.
        self.parked: set[str] = set()
        self._known: dict[str, dict[str, Any]] = {}
        self._known_path: Path | None = None  # `keep_known_in`
        # Called when an engine turns out to speak a language it didn't before.
        self.on_voices_known: Callable[[], None] | None = None
        # Called before an engine is loaded (`_acquire_instance`): waits for
        # a parked voice model's process to start. Set by VoiceModels.
        self.on_demand: Callable[[str], Awaitable[None]] | None = None
        self._cache_lock = asyncio.Lock()  # guards _cache + change-detection
        self._poll_task: asyncio.Task | None = None
        # See `add_recovery_listener` — fired when an engine's merged
        # availability transitions from unreachable/error back to
        # reachable (idle/loading/ready).
        self._recovery_listeners: list[Callable[[str], Any]] = []

        # -- idle unload (see `_idle_unload_loop`) -------------------------
        # Keyed by INSTANCE id (see `EngineInstance.instance_id`) -- for any
        # engine that has never had more than one replica, instance id ==
        # bare engine id, so this (and every other dict below keyed the
        # same way) is unchanged from before pools existed.
        self._last_activity: dict[str, float] = {}
        self._idle_unload_s = idle_unload_s
        self._idle_check_interval_s = idle_check_interval_s
        self._idle_unload_task: asyncio.Task | None = None

        # -- VRAM governor (see the module docstring) -----------------------
        self.vram_reader: VramReader | NoVram = vram_reader if vram_reader is not None else default_vram_reader()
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
        # it) -- read by `Scheduler` to pause dispatch.
        self.vram_pressure: bool = False
        # Until when an engine that hasn't answered is still starting.
        self._starting_until = (
            time.monotonic() + STARTING_GRACE_S if os.environ.get("KOTOBA_ENGINE_STARTS_LATER") == "1" else 0.0
        )
        self._answered: set[str] = set()  # engine ids
        # When an instance was last to go from the CPU to the graphics card (ADR 56).
        self._gpu_tried: dict[str, float] = {}
        self._to_gpu: set[str] = set()  # asked to, and not there yet
        # Engine ids loading before anyone asked for them (`warm_on_cpu`).
        self._ahead: set[str] = set()
        # Awaited whenever `vram_pressure` flips, so the Queue banner
        # ("waiting for another app...") updates at once. Wired in startup.py to
        # `generation.refresh_and_publish`; None in tests that don't care.
        self.on_pressure_change: Callable[[], Awaitable[object]] | None = None
        # Per-INSTANCE "why acquire() last refused to load this replica" --
        # cleared the moment admission next succeeds for it; merged onto
        # the owning engine's status by `catalog()`/`get_status()` (see
        # `_merge_vram_wait`, which also checks every OTHER replica's
        # reason if the bare engine id itself has none).
        self._vram_wait_reason: dict[str, str] = {}
        # (`_expected_vram_mb` itself is declared earlier, right before
        # `self._instances` -- building the pools below already seeds it.)
        # Instances currently inside a `synthesize()` call -- the governor's
        # LRU shedding/admission-freeing must never unload one of these
        # (see `_lru_unloadable_instance`), matching the requirement that a
        # chunk actively being synthesized is never interrupted for VRAM
        # bookkeeping. Keyed by instance_id, same convention as above.
        self._inflight_synth: dict[str, int] = {}

    def _http(self, instance: EngineInstance | None) -> httpx.AsyncClient:
        """The client for `instance`: its own unix-socket client when it has
        a `uds` (and no test transport is injected), else the shared one."""
        if instance is None or not instance.uds or self._shared_transport is not None:
            return self._client
        client = self._uds_clients.get(instance.uds)
        if client is None:
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(10.0),
                transport=httpx.AsyncHTTPTransport(uds=instance.uds),
                headers={"Authorization": f"Bearer {self._engine_token}"} if self._engine_token else None,
            )
            self._uds_clients[instance.uds] = client
        return client

    # -- replica pools (see the module docstring) ---------------------------

    def _pool(self, cfg: EngineConfig) -> list[EngineInstance]:
        """Returns `cfg.id`'s replica pool — `[cfg.url, *cfg.replica_urls]`,
        one `EngineInstance` per URL, index 0 first. Builds it on first use
        and REBUILDS it (discarding any per-instance cache) whenever `cfg`'s
        own URLs have since changed out from under a previously-built pool.

        That rebuild-on-mismatch is deliberate, not defensive dead code:
        several existing tests reach in and replace `EngineManager.configs`
        wholesale, post-construction, with brand new `EngineConfig`s — for
        an entirely different engine id (`tests/test_engines_router.py::
        _swap_engine`) or the same id with a different URL pointed at a
        `FakeEngine` (`tests/test_export.py`). Before pools existed there
        was nothing to go stale; now there's `self._instances`, so this
        method treats `self.configs` as the source of truth on every call
        instead of assuming it's fixed for the manager's lifetime — the
        same "reconcile, don't assume" spirit as `get_cached`/`catalog`
        filling the status cache on demand rather than requiring `start()`
        to have run first."""
        urls = [cfg.url, *cfg.replica_urls]
        udss = [cfg.uds_paths[i] if i < len(cfg.uds_paths) else None for i in range(len(urls))]
        pool = self._instances.get(cfg.id)
        if pool is None or [(inst.url, inst.uds) for inst in pool] != list(zip(urls, udss)):
            pool = [EngineInstance(engine_id=cfg.id, index=i, url=u, uds=udss[i]) for i, u in enumerate(urls)]
            self._instances[cfg.id] = pool
            # Only seed an explicit `expected_vram_mb` (mirrors the
            # pre-pools `__init__`'s `{c.id: ... for c in configs if
            # c.expected_vram_mb is not None}` comprehension exactly, just
            # per instance) -- leaving it unseeded for a config that never
            # set one is what lets `_expected_for`'s `DEFAULT_EXPECTED_
            # VRAM_MB` fallback stay LIVE (read fresh on every call) rather
            # than frozen into this dict at pool-build time, which matters
            # for `_vram_tick`'s hysteresis `min(self._expected_vram_mb.
            # values())` -- an engine with no explicit estimate anywhere
            # must stay absent from that dict, not silently appear with a
            # guessed number that was never asked for.
            if cfg.expected_vram_mb is not None:
                for inst in pool:
                    self._expected_vram_mb.setdefault(inst.instance_id, float(cfg.expected_vram_mb))
        return pool

    async def set_pool_sockets(
        self, engine_id: str, sockets: list[str]
    ) -> tuple[list[EngineInstance], list[EngineInstance]]:
        """Replaces `engine_id`'s pool membership at runtime (desktop
        engine scaling: `PUT /api/engines/{id}/pool`). `sockets` is the
        full ordered list of unix sockets; the first MUST be replica 0's
        (never removed). Instances are matched by socket, so a survivor keeps
        its instance id (and so its dispatch loop, backoff and claim); a new
        socket gets the lowest unused index >= 1. Returns `(added, removed)`.
        Removed instances' per-instance bookkeeping is dropped and their
        socket client closed; the caller (`Scheduler.sync_pool`) cancels
        their loops."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        pool = self._pool(cfg)
        if not pool[0].uds:
            raise ValueError(f"engine {engine_id!r} is not served over unix sockets")
        if not sockets or sockets[0] != pool[0].uds:
            raise ValueError(f"the first socket must be replica 0's ({pool[0].uds})")
        if len(set(sockets)) != len(sockets) or len(sockets) > MAX_POOL_SIZE:
            raise ValueError(f"sockets must be unique and at most {MAX_POOL_SIZE}")
        by_uds = {i.uds: i for i in pool}
        used = {by_uds[s].index for s in sockets if s in by_uds}
        added: list[EngineInstance] = []
        new_pool: list[EngineInstance] = []
        for sock in sockets:
            inst = by_uds.get(sock)
            if inst is None:
                idx = next(i for i in range(1, MAX_POOL_SIZE + 1) if i not in used)
                used.add(idx)
                inst = EngineInstance(engine_id=engine_id, index=idx, url=cfg.url, uds=sock)
                if cfg.expected_vram_mb is not None:
                    self._expected_vram_mb.setdefault(inst.instance_id, float(cfg.expected_vram_mb))
                added.append(inst)
            new_pool.append(inst)
        removed = [i for i in pool if i.uds not in set(sockets)]
        pool[:] = new_pool  # in place: `_pool()` hands out this same list
        cfg.uds_paths = list(sockets)
        cfg.replica_urls = [cfg.url] * (len(sockets) - 1)
        for inst in removed:
            iid = inst.instance_id
            for d in (self._last_activity, self._inflight_synth, self._vram_wait_reason, self._expected_vram_mb, self._gpu_tried):
                d.pop(iid, None)
            client = self._uds_clients.pop(inst.uds, None) if inst.uds else None
            if client is not None:
                try:
                    await asyncio.wait_for(client.aclose(), timeout=5.0)
                except (asyncio.TimeoutError, Exception):
                    pass
        return added, removed

    def _primary(self, cfg: EngineConfig) -> EngineInstance:
        """Replica 0 — what every single-instance-shaped method (`acquire`,
        `synthesize`) resolves a bare engine id to. See the
        module docstring: this is what makes Kokoro's extra replicas
        entirely invisible to `Scheduler` and everything else in Phase 1."""
        return self._pool(cfg)[0]

    def _resolve_instance(self, instance_id: str) -> tuple[EngineConfig, EngineInstance]:
        """Parses a pool-aware `instance_id` (`"kokoro"` -> replica 0,
        `"kokoro#2"` -> replica 2) back into its `(EngineConfig,
        EngineInstance)` pair, for `acquire_instance`/`synthesize_instance`/
        `unload_instance`. Raises `KeyError` for an unknown engine id or an
        out-of-range/malformed instance id — same failure shape as every
        other bare-`engine_id` lookup in this class."""
        engine_id = instance_id.split("#", 1)[0]
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r} (from instance id {instance_id!r})")
        for inst in self._pool(cfg):
            if inst.instance_id == instance_id:
                return cfg, inst
        raise KeyError(f"unknown instance {instance_id!r} for engine {engine_id!r}")

    def keep_known_in(self, path: Path) -> None:
        """Where what each engine said about itself (voices, languages, ...)
        is kept between runs, so a voice model whose engine isn't running
        still lists its voices after a restart. Best effort."""
        self._known_path = path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._known = {k: v for k, v in data.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass

    def _save_known(self) -> None:
        if self._known_path is None:
            return
        try:
            write_atomic(self._known_path, json.dumps(self._known))
        except OSError:
            logger.warning("couldn't save %s", self._known_path, exc_info=True)

    def note_activity(self, engine_id: str) -> None:
        """Resets `engine_id`'s idle clock for `_idle_unload_loop` — called
        on every `acquire()`/`synthesize()` so a freshly-loaded or actively
        synthesizing engine is never unloaded out from under an in-flight
        job just because dispatch happened to land right after the
        previous activity aged out. Despite the parameter name, this is
        really "instance id" (see `EngineInstance.instance_id`) — named
        `engine_id` because every caller before pools existed passed one,
        and for replica 0 the two are the same string."""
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
                start_task(result)

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        # The poll loop does its first pass immediately (not after a 10s
        # sleep) but as a background task, not awaited here — `catalog()`/
        # `voices()` already fill the cache on demand for anything asked
        # about before that first pass lands, and *not* blocking app
        # startup on 4 HTTP round-trips (possibly to unreachable hosts)
        # keeps `/api/events` connectable immediately.
        self._poll_task = asyncio.create_task(self._poll_loop())
        self._idle_unload_task = asyncio.create_task(self._idle_unload_loop())
        self._vram_governor_task = asyncio.create_task(self._vram_governor_loop())

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self._poll_once()
            except Exception:
                logger.exception("engine health poll failed")
            await asyncio.sleep(POLL_INTERVAL_S)

    async def _idle_unload_loop(self) -> None:
        """Background watchdog: every `_idle_check_interval_s`, unloads any
        loaded REPLICA (coresident or not — see the `IDLE_UNLOAD_S` comment)
        that's had no `acquire()`/`synthesize()` activity for
        `_idle_unload_s`. Iterates every instance in `self._pool(cfg)`, so a
        background replica left loaded after its book finished is reclaimed
        too. Keyed by INSTANCE id throughout (`_last_activity`/`unload_
        instance`), same convention as everywhere else in this module."""
        while True:
            try:
                await asyncio.sleep(self._idle_check_interval_s)
                now = time.monotonic()
                for cfg in list(self.configs.values()):
                    if cfg.id in self.parked:
                        continue  # its process is stopped (or stopping)
                    for instance in self._pool(cfg):
                        status = instance.cache
                        if not status or not status.get("loaded"):
                            continue
                        # `setdefault`, not `.get(..., now)`: an instance
                        # found loaded with no recorded activity yet (e.g.
                        # it was already warm from before this process
                        # started, or from a container-level `/load`
                        # outside `acquire()`) gets its idle clock seeded
                        # HERE, once — a plain `.get(..., now)` would
                        # instead read as "just active" on every single
                        # check forever, never idle-unloading.
                        last = self._last_activity.setdefault(instance.instance_id, now)
                        if now - last > self._idle_unload_s:
                            logger.info(
                                "unloading %r after %.0fs idle",
                                instance.instance_id, self._idle_unload_s,
                            )
                            await self.unload_instance(instance.instance_id)
                            self._last_activity.pop(instance.instance_id, None)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("idle unload check failed")

    # -- VRAM governor -----------------------------------------------------

    def set_vram_reserve_mb(self, mb: int) -> None:
        """Live-updates the reserve (see `Settings.vram_reserve_mb` in
        `app/models.py`) — the next governor tick (<=`_vram_governor_
        interval_s`) picks up the new budget on its own; nothing else to
        wake, since the governor already polls."""
        self.vram_reserve_mb = mb

    def _read_vram(self) -> VramUsage | None:
        usage = self.vram_reader.read()
        self._vram_available = usage is not None
        if usage is not None:
            self._vram_last_usage = usage
        return usage

    @staticmethod
    def _is_cpu_instance(instance: EngineInstance) -> bool:
        """True when the engine reports (via /health `device`) that it runs
        on the CPU -- it uses no VRAM, so the governor never gates it."""
        device = (instance.cache or {}).get("device")
        return isinstance(device, str) and device.lower().startswith("cpu")

    def _all_cpu(self) -> bool:
        insts = [i for cfg in self.configs.values() for i in self._pool(cfg)]
        return bool(insts) and all(self._is_cpu_instance(i) for i in insts)

    def _budget_mb(self) -> float:
        if self.vram_budget_override_mb is not None:
            return float(self.vram_budget_override_mb)
        total = self._vram_last_usage.total_mb if self._vram_last_usage else 0.0
        return max(total - self.vram_reserve_mb, 0.0)

    def _expected_for(self, instance_id: str) -> float:
        """Best current VRAM estimate for `instance_id` (a bare engine id
        for replica 0, or `"{engine_id}#N"`) — the seeded/refined value if
        this replica has one yet, else `DEFAULT_EXPECTED_VRAM_MB`'s
        per-ENGINE fallback (that table only ever knows about engine ids,
        never replica indices — every replica of the same engine starts
        from the same table entry)."""
        if instance_id in self._expected_vram_mb:
            return self._expected_vram_mb[instance_id]
        engine_id = instance_id.split("#", 1)[0]
        return float(DEFAULT_EXPECTED_VRAM_MB.get(engine_id, 1000))

    def _merge_vram_wait(self, status: dict[str, Any]) -> dict[str, Any]:
        """Adds `waiting_for_vram` to a merged per-engine status dict —
        `status["id"]`'s own reason if it has one (true for replica 0,
        which is what a bare engine id's admission failure is keyed under),
        else the first reason found among its OTHER replicas, so a
        pool-aware admission refusal (`acquire_instance` on a
        non-primary replica) still surfaces on the bare-engine-id view
        `catalog()`/`get_status()` return — "is ANYTHING in this engine's
        pool VRAM-blocked" is the only thing that view can express. For a
        pool of size 1 there is only ever one possible key (== `status["id"]`
        itself), so this is exactly the pre-pools one-line lookup."""
        engine_id = status["id"]
        reason = self._vram_wait_reason.get(engine_id)
        if reason is None:
            for inst_id, r in self._vram_wait_reason.items():
                if inst_id.startswith(f"{engine_id}#"):
                    reason = r
                    break
        return {**status, "waiting_for_vram": reason}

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
        governor no-ops entirely in that case.

        `engines` stays keyed by bare engine id (unchanged wire shape,
        `GET /api/gpu` consumers have no notion of replicas) but its VALUE
        is now summed across that engine's LOADED instances specifically —
        the logical engine's total current footprint, which is what this
        payload and the budget math it feeds are actually for, rather than
        per-instance detail (`list_instances()` is where Phase 2 gets that
        instead). Sourced from each instance's OWN cache, not the merged
        `catalog()` view, since the merged view's `vram_used_mb` (see
        `_merge_instances`) sums every REACHABLE replica, loaded or not —
        deliberately different roundings for deliberately different
        questions ("what does this pool currently hold in VRAM" here vs.
        "what does `GET /api/engines` report for this engine" there)."""
        usage = self._vram_last_usage
        available = self._vram_available and usage is not None
        engines_mb: dict[str, float] = {}
        for cfg in self.configs.values():
            loaded_mb = [
                inst.cache["vram_used_mb"]
                for inst in self._pool(cfg)
                if inst.cache and inst.cache.get("loaded") and inst.cache.get("vram_used_mb") is not None
            ]
            if loaded_mb:
                engines_mb[cfg.id] = sum(loaded_mb)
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

    def _lru_unloadable_instance(
        self, *, exclude_instance_id: str | None = None, exclude_engine_id: str | None = None
    ) -> tuple[EngineConfig, EngineInstance] | None:
        """Instance-level counterpart of the pre-pools `_lru_unloadable_
        engine`: the loaded, not-currently-synthesizing REPLICA with the
        oldest `note_activity` timestamp, across every instance of every
        engine — the governor's next eviction candidate for both admission
        (`_vram_admit_instance`) and pressure shedding (`_shed_for_
        pressure`). A pool of size 1 contributes exactly one candidate per
        engine, same as before pools existed; a 6-replica Kokoro pool
        contributes up to 6, so pressure shedding can free a SINGLE
        replica's VRAM instead of only ever thinking in whole-engine terms.

        `exclude_instance_id` keeps admission from ever trying to free room
        by unloading the very replica it's trying to load (irrelevant in
        practice — a not-yet-loaded instance is never "loaded" — but cheap
        insurance, same as the pre-pools `exclude` parameter it replaces).

        `exclude_engine_id` is the one that actually matters for pools:
        `_vram_admit_instance` passes the TARGET's own engine id here, not
        just its instance id, so admitting one Kokoro replica can NEVER
        free room by unloading a SIBLING Kokoro replica — same-engine
        replicas are mutually coresident with each other by construction
        (see the module docstring), and that has to hold for the VRAM
        governor's own internal LRU-freeing, not just for the separate
        cross-engine eviction step in `_acquire_instance`. Pressure
        shedding (`_shed_for_pressure`) passes neither — it isn't admitting
        anything, it's freeing VRAM for some OTHER process, and any loaded
        instance of any engine is fair game.

        Returns `None` when nothing is eligible (nothing loaded anywhere,
        or every loaded instance is mid-`synthesize()`)."""
        candidates: list[tuple[float, EngineConfig, EngineInstance]] = []
        for cfg in self.configs.values():
            if cfg.id == exclude_engine_id:
                continue
            for inst in self._pool(cfg):
                if inst.instance_id == exclude_instance_id:
                    continue
                status = inst.cache
                if not status or not status.get("loaded"):
                    continue
                if self._inflight_synth.get(inst.instance_id, 0) > 0:
                    continue
                if self._is_cpu_instance(inst):
                    continue  # frees no VRAM
                candidates.append((self._last_activity.get(inst.instance_id, 0.0), cfg, inst))
        if not candidates:
            return None
        candidates.sort(key=lambda t: t[0])
        _, cfg, inst = candidates[0]
        return cfg, inst

    async def _vram_admit_instance(self, cfg: EngineConfig, instance: EngineInstance) -> bool:
        """Called from `_acquire_instance` right before a cold `/load` of
        `instance` — refuses admission (returning `False`) if loading it
        would push the card's used VRAM over budget even after unloading
        idle instances of OTHER engines (per `_lru_unloadable_instance`,
        `exclude_engine_id=cfg.id` — see that method's docstring for why a
        sibling replica of `cfg` itself is never a valid eviction target
        here) to make room. Must be called with `self._lock` already held
        (it unloads via `_unload_instance_and_wait` directly, not
        `unload_instance()`, to avoid re-entering the lock) — same
        contract as the pre-pools `_vram_admit` this replaces."""
        if self.vram_reader is None or self._is_cpu_instance(instance):
            return True
        return await self._make_room(cfg, instance)

    async def _make_room(self, cfg: EngineConfig, instance: EngineInstance, *, optional: bool = False) -> bool:
        """The rest of `_vram_admit_instance`. `optional`: it goes on without
        the graphics card, so nobody is told it waits for memory."""
        usage = self._read_vram()
        if usage is None:
            return True  # governor disabled -- never block a load
        budget = self._budget_mb()
        expected = self._expected_for(instance.instance_id)

        victim = self._lru_unloadable_instance(exclude_instance_id=instance.instance_id, exclude_engine_id=cfg.id)
        while usage.used_mb + expected > budget and victim is not None:
            victim_cfg, victim_inst = victim
            logger.info(
                "VRAM admission for %r needs room (used=%.0f expected=%.0f budget=%.0f) "
                "-- unloading idle %r first",
                instance.instance_id, usage.used_mb, expected, budget, victim_inst.instance_id,
            )
            await self._unload_instance_and_wait(victim_inst, victim_cfg)
            self._last_activity.pop(victim_inst.instance_id, None)
            await self._publish_governor_action(
                victim_cfg.id, f"unloaded to make room for {cfg.display_name}"
            )
            usage = self._read_vram()
            if usage is None:
                return True
            budget = self._budget_mb()
            victim = self._lru_unloadable_instance(exclude_instance_id=instance.instance_id, exclude_engine_id=cfg.id)

        if usage.used_mb + expected <= budget:
            self._vram_wait_reason.pop(instance.instance_id, None)
            return True

        if optional:
            return False
        free_mb = max(budget - usage.used_mb, 0.0)
        reason = f"waiting for VRAM (need {expected:.0f} MB, {free_mb:.0f} MB free)"
        self._vram_wait_reason[instance.instance_id] = reason
        logger.warning("VRAM admission refused for %r: %s", instance.instance_id, reason)
        await self._publish_governor_action(cfg.id, reason)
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
        if self._all_cpu():
            # Every engine runs on CPU: card usage is none of our business.
            await self._set_pressure(False)
            return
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
                await self._set_pressure(False)

    async def _set_pressure(self, value: bool) -> None:
        """Sets `vram_pressure`; on a flip, tells `on_pressure_change` (the
        generation queue's `paused` field derives from it)."""
        if self.vram_pressure == value:
            return
        self.vram_pressure = value
        if self.on_pressure_change is not None:
            try:
                await self.on_pressure_change()
            except Exception:
                logger.exception("vram pressure change notification failed")

    async def _shed_for_pressure(self, budget: float) -> None:
        """`used_total > budget` right now (e.g. a game just started) --
        unloads loaded INSTANCES (any engine's, any replica) LRU-first
        until back under budget or nothing eligible is left -- freeing a
        single Kokoro replica's ~1.2GB is a real, useful partial step now,
        not just an all-or-nothing per-engine unload. If even unloading
        everything isn't enough, some OTHER process alone exceeds the
        budget: sets `vram_pressure = True` (read by `Scheduler` to pause
        dispatch) rather than looping forever."""
        async with self._lock:
            while True:
                usage = self._read_vram()
                if usage is None:
                    return
                if usage.used_mb <= budget:
                    return
                victim = self._lru_unloadable_instance()
                if victim is None:
                    logger.warning(
                        "VRAM pressure: %.0f MB used > %.0f MB budget with nothing left to unload "
                        "-- pausing synthesis", usage.used_mb, budget,
                    )
                    await self._set_pressure(True)
                    return
                victim_cfg, victim_inst = victim
                reason = f"unloaded to keep {self.vram_reserve_mb / 1024:.1f} GB free for other apps"
                logger.warning("VRAM pressure: unloading %r (%s)", victim_inst.instance_id, reason)
                await self._unload_instance_and_wait(victim_inst, victim_cfg)
                self._last_activity.pop(victim_inst.instance_id, None)
                await self._publish_governor_action(victim_cfg.id, reason)

    async def stop(self) -> None:
        # Bounded waits: cancelling a task blocked in a running getaddrinfo
        # (engine hostnames don't resolve outside compose) only cancels the
        # coroutine, not the executor thread, and aclose() can then wait on
        # it; harmless for one real shutdown, but a per-test EngineManager
        # makes it hang the suite.
        for task in (self._poll_task, self._idle_unload_task, self._vram_governor_task):
            if task is None:
                continue
            task.cancel()
            # gather(return_exceptions=True) absorbs the task's own
            # CancelledError but still propagates cancellation of this
            # coroutine; wait_for bounds the wait.
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)
            except asyncio.TimeoutError:
                pass
        try:
            await asyncio.wait_for(self._client.aclose(), timeout=5.0)
        except (asyncio.TimeoutError, Exception):
            pass
        for client in self._uds_clients.values():
            try:
                await asyncio.wait_for(client.aclose(), timeout=5.0)
            except (asyncio.TimeoutError, Exception):
                pass

    async def _poll_once(self) -> None:
        for cfg in self.configs.values():
            await self._refresh(cfg)

    # -- status --------------------------------------------------------

    async def _fetch_instance_status(self, instance: EngineInstance, cfg: EngineConfig) -> dict[str, Any]:
        """One replica's own `/health` + `/info` + `/voices`, merged into a
        single dict — byte-for-byte the pre-pools `_fetch_status`, just
        against `instance.url` instead of assuming `cfg.url` is the only
        URL an engine id could mean. `id` in the returned dict is still the
        bare ENGINE id (`cfg.id`), not `instance.instance_id` — this dict
        is what `_merge_instances` folds into the per-engine merged cache
        (`EngineManager._cache`), which has always been keyed and tagged by
        engine id for `GET /api/engines`'s consumers."""
        base: dict[str, Any] = dict(
            id=cfg.id,
            display_name=cfg.display_name,
            coresident=cfg.coresident,
            default_voice=cfg.default_voice,
        )
        try:
            http = self._http(instance)
            health_r, info_r, voices_r = await asyncio.gather(
                http.get(f"{instance.url}/health"),
                http.get(f"{instance.url}/info"),
                http.get(f"{instance.url}/voices"),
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
                "ram_private_mb": None,
                "progress": None,
                "max_chars": None,
                "supports_speed": None,
                "supports_voice_management": False,
                "supports_blends": False,
                "voice_design_languages": [],
                "voice_clone_languages": [],
                "voice_pace_languages": [],
                "timing_source": None,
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
            "ram_private_mb": getattr(health, "ram_private_mb", None),
            "cpu_first": health.cpu_first,
            "progress": health.progress.model_dump() if health.progress else None,
            "max_chars": info.max_chars,
            "supports_speed": info.supports_speed,
            # New contract fields (defaulted False on old engines); getattr
            # so this works whether or not the schema mirror has them yet.
            "supports_voice_management": bool(getattr(info, "supports_voice_management", False)),
            "supports_blends": bool(getattr(info, "supports_blends", False)),
            "voice_design_languages": info.voice_design_languages,
            "voice_clone_languages": info.voice_clone_languages,
            "voice_pace_languages": info.voice_pace_languages,
            "timing_source": info.timing_source,
            "sample_rate": info.sample_rate,
            "license": info.license,
            "languages": info.languages,
            # `Voice.model_dump()` carries every wire field through
            # (including `language`/`language_label`) without this module
            # needing to know their names individually.
            "voices": [v.model_dump() for v in voices],
        }

    async def _refresh_instance(self, instance: EngineInstance, cfg: EngineConfig) -> dict[str, Any]:
        """Fetches and caches ONE replica's own status (`instance.cache`),
        with no effect on the per-engine merged cache — callers that need
        the merged view refreshed too (i.e. almost everyone) want `_refresh`
        or `_refresh_instance_and_remerge` instead. Split out so `_refresh`
        can fan the HTTP round-trips for a whole pool out concurrently
        (`asyncio.gather`) rather than serially."""
        was_on_cpu = self._is_cpu_instance(instance)
        instance.cache = status = await self._fetch_instance_status(instance, cfg)
        if was_on_cpu and status["warm"] and status["vram_used_mb"] and not self._is_cpu_instance(instance):
            # It moved to the graphics card: what it uses there is known now.
            self._expected_vram_mb[instance.instance_id] = float(status["vram_used_mb"])
        self._watch_move(instance, status)
        return status

    def _watch_move(self, instance: EngineInstance, status: dict[str, Any]) -> None:
        iid = instance.instance_id
        if iid not in self._to_gpu:
            return
        gone = status["availability"] == "unreachable" or (status.get("cpu_first") and not status["loaded"])
        if gone:
            logger.warning("%r died while it moved to the graphics card: it stays on the CPU for a while", iid)
            self._gpu_tried[iid] = time.monotonic() + GPU_CRASH_RETRY_S - GPU_RETRY_S
        if gone or (status["loaded"] and not self._is_cpu_instance(instance)):
            self._to_gpu.discard(iid)

    async def _refresh_instance_and_remerge(self, instance: EngineInstance, cfg: EngineConfig) -> dict[str, Any]:
        """`_refresh_instance` + `_recompute_merged` — used by the
        acquire/load/unload paths that only need ONE specific replica's
        status updated (they already know which one they care about) but
        must still keep the bare-engine-id merged cache (`catalog()`/`GET
        /api/engines`) truthful and publishing change events, exactly as
        every acquire/load/unload round-trip did before pools existed.
        Returns the ONE instance's own status (not the merged dict) since
        callers here are checking things like "is THIS replica warm yet",
        not "is the engine as a whole usable"."""
        status = await self._refresh_instance(instance, cfg)
        await self._recompute_merged(cfg)
        return status

    async def _recompute_merged(self, cfg: EngineConfig) -> dict[str, Any]:
        """Recomputes `cfg.id`'s merged status from its instances' CURRENT
        `.cache` values (no HTTP calls) and republishes `engine.status` if
        it changed — the change-detection/recovery-listener logic that used
        to live directly in `_refresh` before there was a merge step to
        separate out. Called after any per-instance state change (a load,
        an unload, a targeted refresh) so the merged view never lags behind
        by more than that one instance's own update."""
        status = self._merge_instances(cfg, self._pool(cfg))
        async with self._cache_lock:
            prev = self._cache.get(cfg.id)
            self._cache[cfg.id] = status
            changed = prev != status
        if changed:
            await self.bus.publish(GLOBAL_TOPIC, "engine.status", self._merge_vram_wait(status))
            # A parked engine reads "idle" and one that starts "loading", but
            # neither is back: no recovery.
            def reached(s: dict[str, Any]) -> Any:
                return "unreachable" if s.get("parked") or s.get("starting") else s.get("availability")

            prev_availability = reached(prev) if prev else None
            new_availability = reached(status)
            if prev_availability in ("unreachable", "error") and new_availability not in ("unreachable", "error"):
                self._fire_recovery_listeners(cfg.id)
        return status

    def _merge_instances(self, cfg: EngineConfig, instances: list[EngineInstance]) -> dict[str, Any]:
        """Folds a pool's per-instance status dicts (`inst.cache` for each,
        as produced by `_fetch_instance_status`) into the ONE merged dict
        `GET /api/engines`/`catalog()`/`get_status()` have always returned
        per engine id. For a pool of size 1 this reproduces that single
        instance's dict EXACTLY (see the per-field reasoning below) — the
        whole point of Phase 1 being behavior-preserving for every engine
        that isn't Kokoro (and for Kokoro's own replica 0 against anything
        that only ever looks at the merged view).

        Field-by-field:
          - Everything not listed below (`availability`, `error`,
            `error_detail`, `device`, `progress`, `max_chars`,
            `supports_speed`, `timing_source`,
            `sample_rate`, `license`, `languages`, `voices`) comes from the
            single "best" instance — the one with the lowest `_AVAILABILITY_
            RANK` (ties broken by lowest index, since `min()` over a
            list is stable) — on the theory that a caller asking "is this
            engine usable" only needs ONE working replica's answer, and
            reporting one replica's real voices/capabilities beats trying
            to reconcile N sets that are the same model anyway.
          - `loaded`/`warm`: `True` if ANY instance is (see
            `_merge_tristate`) — the engine as a whole is "doing something"
            the moment one replica is.
          - `vram_used_mb`: summed across every REACHABLE instance's own
            reading (unreachable ones contribute nothing, matching how a
            single unreachable instance reports `None` rather than 0) --
            this is the pool's total footprint, which is what `vram_
            status()`'s budget math and `GET /api/gpu` want (see that
            method's own docstring for why it recomputes this from
            per-instance data directly rather than reusing this field)."""
        statuses = [inst.cache for inst in instances if inst.cache is not None]
        if not statuses:
            # Nothing has ever been fetched for any instance in this pool
            # yet -- shouldn't happen via `_refresh`/`_refresh_instance_and_
            # remerge` (both fetch before merging) but keeps this total.
            statuses = [
                {
                    "id": cfg.id, "display_name": cfg.display_name, "coresident": cfg.coresident,
                    "default_voice": cfg.default_voice, "availability": "unreachable",
                    "error": UNREACHABLE_ERROR, "error_detail": None, "loaded": None, "warm": None,
                    "device": None, "vram_used_mb": None, "progress": None, "max_chars": None,
                    "supports_speed": None, "timing_source": None,
                    "supports_voice_management": False, "supports_blends": False,
                    "voice_design_languages": [], "voice_clone_languages": [], "voice_pace_languages": [],
                    "sample_rate": None, "license": None, "languages": [], "voices": [],
                }
            ]
        best = min(statuses, key=lambda s: _AVAILABILITY_RANK.get(s["availability"], 99))
        merged = dict(best)
        merged["loaded"] = _merge_tristate([s.get("loaded") for s in statuses])
        merged["warm"] = _merge_tristate([s.get("warm") for s in statuses])
        reachable_vrams = [s.get("vram_used_mb") for s in statuses if s.get("availability") != "unreachable"]
        merged["vram_used_mb"] = sum(v or 0.0 for v in reachable_vrams) if reachable_vrams else None
        if merged["availability"] != "unreachable":
            self._answered.add(cfg.id)
            if merged.get("voices"):
                known = {k: merged.get(k) for k in _KNOWN_FIELDS}
                if self._known.get(cfg.id) != known:
                    spoken = [
                        {v.get("language") for v in k.get("voices") or []} for k in (self._known.get(cfg.id, {}), known)
                    ]
                    self._known[cfg.id] = known
                    self._save_known()
                    if spoken[1] - spoken[0] and self.on_voices_known:
                        self.on_voices_known()
        elif cfg.id in self.parked:
            # Stopped on purpose: idle, with what it said when it last ran.
            merged.update(self._known.get(cfg.id, {}))
            merged.update(availability="idle", error=None, error_detail=None, loaded=False, warm=False, parked=True)
        elif not cfg.optional and cfg.id not in self._answered and time.monotonic() < self._starting_until:
            # With the voices it had, so a book can already be given one.
            merged.update(self._known.get(cfg.id, {}))
            merged.update(availability="loading", error=None, error_detail=None, loaded=False, warm=False, starting=True)
        # Nobody waits for it, so the window doesn't mention it.
        if merged["availability"] == "loading" and (merged.get("starting") or cfg.id in self._ahead):
            merged["ahead"] = True
        return merged

    async def _refresh(self, cfg: EngineConfig) -> dict[str, Any]:
        """Refreshes EVERY instance in `cfg.id`'s pool concurrently and
        recomputes/republishes the merged status. For a pool of size 1 this
        is exactly the pre-pools `_refresh`: one fetch, one merge (which is
        just that fetch's own dict — see `_merge_instances`), one publish
        if it changed."""
        await asyncio.gather(*(self._refresh_instance(inst, cfg) for inst in self._pool(cfg)))
        return await self._recompute_merged(cfg)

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

    async def manage_voices(
        self, engine_id: str, method: str, path: str, json: dict[str, Any] | None = None, timeout_s: float = 120.0
    ) -> httpx.Response:
        """Voice-management call (`/voices/...install|delete|blends|designs`) against
        the engine's replica 0 (replicas share one voices dir in practice),
        then force-refreshes the whole pool so `GET /api/engines` reflects
        the change immediately and `engine.status` is published if the
        merged status changed. Returns the engine's raw response (the
        router passes error statuses through); raises `httpx.HTTPError`
        only if the engine is unreachable."""
        cfg = self.configs[engine_id]
        primary = self._primary(cfg)
        url = primary.url
        r = await self._http(primary).request(
            method, f"{url}{path}", json=json, timeout=httpx.Timeout(timeout_s)
        )
        await self._refresh(cfg)
        return r

    async def fresh_status(self, engine_id: str) -> dict[str, Any]:
        """Like `get_status`, but asks the engine now instead of using the
        cache (which can still describe a process that has just stopped)."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        return self._merge_vram_wait(await self._refresh(cfg))

    async def get_status(self, engine_id: str) -> dict[str, Any]:
        """Cached merged status for one engine (fetching it on demand if
        this is the first time it's been asked about)."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        status = self._cache.get(engine_id)
        if status is None:
            status = await self._refresh(cfg)
        return self._merge_vram_wait(status)

    # -- arbitration ---------------------------------------------------

    def has_room_for(self, engine_id: str) -> bool:
        """Whether loading `engine_id` now would leave every other engine
        loaded: for loading one ahead of time, which must never push out the
        one that is reading a book."""
        cfg = self.configs[engine_id]
        for other in self.configs.values():
            if other.id != engine_id and not other.coresident and any(
                (i.cache or {}).get("loaded") for i in self._pool(other)
            ):
                return False
        instance = self._primary(cfg)
        usage = None if self.vram_reader is None or self._is_cpu_instance(instance) else self._read_vram()
        return usage is None or usage.used_mb + self._expected_for(instance.instance_id) <= self._budget_mb()

    async def acquire(self, engine_id: str) -> None:
        """Ensures `engine_id`'s REPLICA 0 is loaded and warm, unloading
        every other loaded non-coresident engine's ENTIRE pool first. Cheap
        (a status refresh + no HTTP `/load`) if replica 0 is already loaded
        and warm. This is exactly `acquire_instance(engine_id)` — a bare
        engine id always names replica 0 (`EngineInstance.instance_id` for
        index 0) — kept as its own method because it's what `Scheduler`
        and every other pre-M12 caller already calls and must keep
        compiling/behaving identically against; see the module docstring's
        "Replica pools" section for why Kokoro's other 5 replicas are
        entirely invisible through this call."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        self._ahead.discard(engine_id)  # someone does wait for it now
        await self._acquire_instance(cfg, self._primary(cfg))

    async def acquire_instance(self, instance_id: str) -> None:
        """Pool-aware counterpart of `acquire()` — ensures the SPECIFIC
        replica `instance_id` (as named by `list_instances()`/`acquire_
        any()`) is loaded and warm. Same cross-engine eviction rule as
        `acquire()` (every OTHER non-coresident engine's whole pool gets
        unloaded first) but — unlike those — this replica's OWN siblings in
        the same engine's pool are never touched: they're mutually
        coresident with each other by construction (same model, same
        image), regardless of what `coresident` says in `engines.yaml`
        (which is only ever about competition between DIFFERENT engines).
        `Scheduler._run_job` (M12 Phase 2) is the first real caller — one
        call per dispatched chunk, against whichever instance_id that
        chunk's job was built for (`_next_job`'s `key`)."""
        cfg, instance = self._resolve_instance(instance_id)
        self._ahead.discard(cfg.id)
        await self._acquire_instance(cfg, instance)

    async def _acquire_instance(self, cfg: EngineConfig, instance: EngineInstance) -> None:
        """Shared implementation behind `acquire()`/`acquire_instance()`
        — the only place that performs the cross-engine
        eviction step, so every entry point gets the identical rule: unload
        every OTHER non-coresident engine's whole pool (never THIS engine's
        own other replicas — see `acquire_instance`'s docstring), then run
        VRAM admission, then `/load` if admitted."""
        if self.on_demand is not None and cfg.optional:
            await self.on_demand(cfg.id)
        # Asked for while it still starts, after the window (ADR 56): a second
        # or so, instead of an error.
        while (self._cache.get(cfg.id) or {}).get("starting"):
            await self._refresh_instance_and_remerge(instance, cfg)
            await asyncio.sleep(STARTING_POLL_S if self._cache[cfg.id].get("starting") else 0)
        async with self._lock:
            status = await self._refresh_instance_and_remerge(instance, cfg)
            if status.get("warm") and status.get("availability") not in ("unreachable", "error"):
                self.note_activity(instance.instance_id)
                return

            for other_id, other_cfg in self.configs.items():
                if other_id == cfg.id or other_cfg.coresident:
                    continue
                for other_inst in self._pool(other_cfg):
                    other_status = other_inst.cache
                    if other_status is None:
                        other_status = await self._refresh_instance(other_inst, other_cfg)
                    if other_status.get("loaded"):
                        await self._unload_instance_and_wait(other_inst, other_cfg)
                await self._recompute_merged(other_cfg)

            if not await self._vram_admit_instance(cfg, instance):
                raise EngineVramWaitError(self._vram_wait_reason.get(instance.instance_id, "waiting for VRAM"))

            await self._load_instance_and_wait(instance, cfg)
            self.note_activity(instance.instance_id)

    async def warm_on_cpu(self, engine_id: str) -> bool:
        """Loads an engine ahead of time, when that is on the CPU only (ADR
        56): whoever just reads keeps the graphics card's memory."""
        cfg = self.configs[engine_id]
        instance = self._primary(cfg)
        status = await self._refresh_instance_and_remerge(instance, cfg)
        if status.get("availability") != "idle":
            return False  # not there, or loading or loaded already
        if get_engine_device() != "cpu" and not status.get("cpu_first"):
            return False
        self._ahead.add(engine_id)
        try:
            await self._acquire_instance(cfg, instance)
        finally:
            self._ahead.discard(engine_id)
        return True

    def _on_to_gpu(self, cfg: EngineConfig, instance: EngineInstance) -> None:
        """After it read something: on to the graphics card, if it is still on
        the CPU. Not before, so that loading doesn't slow the first words."""
        now = time.monotonic()
        last = self._gpu_tried.get(instance.instance_id)
        if (instance.cache or {}).get("cpu_first") and (last is None or now - last >= GPU_RETRY_S):
            self._gpu_tried[instance.instance_id] = now
            start_task(self._move_to_gpu(cfg, instance))

    async def _move_to_gpu(self, cfg: EngineConfig, instance: EngineInstance) -> None:
        iid = instance.instance_id
        async with self._lock:
            status = await self._refresh_instance_and_remerge(instance, cfg)
            if not status.get("cpu_first") or not status.get("warm"):
                return
            if self.vram_reader is not None and not await self._make_room(cfg, instance, optional=True):
                logger.info("no room on the graphics card for %r: it stays on the CPU for now", iid)
                return
            try:
                r = await self._http(instance).post(f"{instance.url}/gpu")
                r.raise_for_status()
                self._to_gpu.add(iid)
            except httpx.HTTPError as exc:
                logger.warning("couldn't ask %s to use the graphics card: %s", iid, exc)

    async def unload_instance(self, instance_id: str) -> None:
        """Unloads exactly the named replica, leaving every sibling in its pool untouched."""
        cfg, instance = self._resolve_instance(instance_id)
        async with self._lock:
            await self._unload_instance_and_wait(instance, cfg)

    async def _unload_instance_and_wait(
        self, instance: EngineInstance, cfg: EngineConfig, timeout: float = UNLOAD_TIMEOUT_S
    ) -> None:
        self._to_gpu.discard(instance.instance_id)
        try:
            await self._http(instance).post(f"{instance.url}/unload")
        except httpx.HTTPError as exc:
            logger.warning("unload request to %s failed: %s", instance.instance_id, exc)
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = await self._refresh_instance_and_remerge(instance, cfg)
            if not status.get("loaded"):
                return
            await asyncio.sleep(LOAD_POLL_INTERVAL_S)
        logger.warning("timed out waiting for %s to unload", instance.instance_id)

    async def _load_instance_and_wait(
        self, instance: EngineInstance, cfg: EngineConfig, timeout: float = LOAD_TIMEOUT_S
    ) -> None:
        try:
            await self._http(instance).post(f"{instance.url}/load")
        except httpx.HTTPError as exc:
            raise EngineUnreachableError(
                f"could not reach engine {cfg.id!r} ({instance.instance_id}) to load it: {exc}"
            ) from exc

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = await self._refresh_instance_and_remerge(instance, cfg)
            if status.get("warm"):
                # Refine the admission table's estimate for next time from
                # what THIS REPLICA actually reported using once loaded --
                # the static `DEFAULT_EXPECTED_VRAM_MB`/engines.yaml value
                # is only ever a starting guess (see the module docstring).
                # Not from one that is still on the CPU: `_refresh_instance`.
                if status.get("vram_used_mb") is not None and not status.get("cpu_first"):
                    self._expected_vram_mb[instance.instance_id] = float(status["vram_used_mb"])
                return
            if status.get("availability") == "error":
                raise EngineUnreachableError(f"engine {cfg.id!r} failed to load: {status.get('error')}")
            await asyncio.sleep(LOAD_POLL_INTERVAL_S)
        raise EngineUnreachableError(f"engine {cfg.id!r} did not warm up within {timeout}s")

    # -- discovery (Phase 2 dispatch surface) -----------------------------

    async def list_instances(self, engine_id: str) -> list[dict[str, Any]]:
        """One entry per replica in `engine_id`'s pool (a non-replicated
        engine returns a single-element list) — cached values, filled on
        demand for any instance not polled yet, same convention as
        `catalog()`/`get_status()`. Unlike those, each entry here is that
        ONE replica's OWN `availability`/`loaded`/`warm`/`vram_used_mb`,
        not a merged view — exactly what a Phase 2 dispatcher needs to
        decide "is this specific one free right now", which the merged
        per-engine view can't express once a pool has more than one
        instance. `instance_id` here is what `acquire_instance`/
        `synthesize_instance`/`unload_instance` take."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        out = []
        for inst in self._pool(cfg):
            status = inst.cache
            if status is None:
                status = await self._refresh_instance(inst, cfg)
            out.append(
                {
                    "instance_id": inst.instance_id,
                    "url": inst.url,
                    "availability": status.get("availability"),
                    "loaded": status.get("loaded"),
                    "warm": status.get("warm"),
                    "vram_used_mb": status.get("vram_used_mb"),
                }
            )
        return out

    # -- synthesis -------------------------------------------------------

    async def synthesize(
        self,
        engine_id: str,
        text: str,
        voice: str,
        speed: float = 1.0,
        seed: int | None = None,
    ) -> SynthesizeResponse:
        """Synthesizes against `engine_id`'s replica 0 — see `acquire()`'s
        docstring for why a bare engine id always means that instance.
        Exactly `synthesize_instance(engine_id, ...)`."""
        cfg = self.configs.get(engine_id)
        if cfg is None:
            raise KeyError(f"unknown engine {engine_id!r}")
        return await self._synthesize_at(self._primary(cfg), engine_id, text, voice, speed, seed)

    async def synthesize_instance(
        self,
        instance_id: str,
        text: str,
        voice: str,
        speed: float = 1.0,
        seed: int | None = None,
    ) -> SynthesizeResponse:
        """Pool-aware counterpart of `synthesize()` — POSTs `/synthesize`
        to the SPECIFIC replica `instance_id` names (from `list_instances()`
        /`acquire_instance()`), rather than resolving a bare
        engine id to replica 0. `Scheduler._run_job` (M12 Phase 2) is the
        first real caller."""
        _cfg, instance = self._resolve_instance(instance_id)
        return await self._synthesize_at(instance, instance_id, text, voice, speed, seed)

    async def _synthesize_at(
        self, instance: EngineInstance, instance_id: str, text: str, voice: str, speed: float, seed: int | None
    ) -> SynthesizeResponse:
        """`_synthesize_one`, except that text longer than the engine's
        `max_chars` (see `synth_split`'s docstring for how a stored chunk
        gets there) is synthesized in pieces and joined. The limit comes
        from the instance's cached `/info`; when that isn't known yet, the
        engine's own "text exceeds max_chars" 400 names it and the call is
        redone split."""
        limit = (instance.cache or {}).get("max_chars")
        if isinstance(limit, int) and limit > 0 and len(text) > limit:
            return await self._synthesize_split(instance, instance_id, text, voice, speed, seed, limit)
        try:
            return await self._synthesize_one(instance, instance_id, text, voice, speed, seed)
        except httpx.HTTPStatusError as exc:
            limit = (
                synth_split.max_chars_from_error(exc.response.text)
                if exc.response is not None and exc.response.status_code == 400
                else None
            )
            if limit is None or limit <= 0 or len(text) <= limit:
                raise
            return await self._synthesize_split(instance, instance_id, text, voice, speed, seed, limit)

    async def _synthesize_split(
        self,
        instance: EngineInstance,
        instance_id: str,
        text: str,
        voice: str,
        speed: float,
        seed: int | None,
        limit: int,
    ) -> SynthesizeResponse:
        ranges = synth_split.split_for_engine(text, limit)
        logger.info(
            "text of %d chars exceeds %s's max_chars %d; synthesizing in %d pieces",
            len(text), instance_id, limit, len(ranges),
        )
        pieces = []
        for start, end in ranges:
            pieces.append(
                (start, await self._synthesize_one(instance, instance_id, text[start:end], voice, speed, seed))
            )
        return synth_split.join_synths(pieces, seed)

    def reads_without_gpu(self, instance_id: str) -> bool:
        """Whether this replica can speak without the graphics card's memory:
        it is on the CPU, or starts there when it is loaded (ADR 56)."""
        try:
            _cfg, instance = self._resolve_instance(instance_id)
        except KeyError:
            return False
        status = instance.cache or {}
        # Loaded there without `cpu_first`: on its way to the graphics card, or
        # it couldn't get there.
        return bool(status.get("cpu_first") or (status.get("loaded") and self._is_cpu_instance(instance)))

    def instance_on_cpu(self, instance_id: str) -> bool:
        """Whether this replica runs on the CPU. An engine only knows its
        device once loaded (`/health` says "cpu" before that), so until then
        it's what this installation is set up for."""
        try:
            _cfg, instance = self._resolve_instance(instance_id)
        except KeyError:
            return False
        if (instance.cache or {}).get("loaded"):
            return self._is_cpu_instance(instance)
        return get_engine_device() == "cpu"

    def synth_speed_x(self, engine_id: str) -> float | None:
        """Seconds of audio `engine_id` makes per second here (see
        `engine_speed.py`), None until it has made some."""
        if self.speed is None or engine_id not in self.configs:
            return None
        kind = "cpu" if self.instance_on_cpu(engine_id) else "gpu"
        return self.speed.latest(f"{engine_id}:{kind}")

    def _record_speed(self, instance: EngineInstance, audio_s: float, wall_s: float) -> None:
        if self.speed is None:
            return
        device = (instance.cache or {}).get("device") or ""
        kind = "cpu" if not device or device == "cpu" else "gpu"
        cfg = self.configs.get(instance.engine_id)
        parallel = sum(self._inflight_synth.get(i.instance_id, 0) for i in self._pool(cfg)) if cfg else 1
        try:
            self.speed.record(f"{instance.engine_id}:{kind}", audio_s, wall_s, parallel)
        except Exception:  # noqa: BLE001 -- never fail a synthesis over a statistic
            logger.debug("couldn't record engine speed", exc_info=True)

    async def _synthesize_one(
        self, instance: EngineInstance, instance_id: str, text: str, voice: str, speed: float, seed: int | None
    ) -> SynthesizeResponse:
        """Shared retry/in-flight-tracking body behind `synthesize()`/
        `synthesize_instance()` — byte-for-byte the pre-pools `synthesize`,
        parameterized over which URL to POST to and which instance_id's
        bookkeeping (`_last_activity`/`_inflight_synth`) to update, so the
        VRAM governor's "never unload something mid-synthesize" rule (see
        `_lru_unloadable_instance`) applies to the right replica specifically,
        not just the engine as a whole."""
        self.note_activity(instance_id)
        # See the module docstring / `_lru_unloadable_instance` — the VRAM
        # governor must never unload an instance while it's actually
        # generating, so this window is tracked independent of
        # `_last_activity` (which only records the *timestamp* of last
        # activity, not whether one is in flight right now).
        self._inflight_synth[instance_id] = self._inflight_synth.get(instance_id, 0) + 1
        try:
            payload = {"text": text, "voice": voice, "speed": speed, "seed": seed}
            last_exc: Exception | None = None
            for attempt in range(SYNTH_RETRIES):
                try:
                    t0 = time.monotonic()
                    r = await self._http(instance).post(
                        f"{instance.url}/synthesize", json=payload, timeout=httpx.Timeout(1800.0)
                    )
                    if r.status_code == 503:
                        last_exc = EngineUnreachableError(f"engine {instance_id!r} busy/loading: {r.text}")
                    else:
                        r.raise_for_status()
                        self.note_activity(instance_id)
                        try:
                            resp = SynthesizeResponse.model_validate(r.json())
                        except ValueError as exc:  # bad JSON, or pydantic's ValidationError
                            raise EngineBadResponseError(
                                f"engine {instance_id!r} sent an unusable answer: {exc}"
                            ) from exc
                        self._record_speed(instance, resp.duration_s, time.monotonic() - t0)
                        if cfg := self.configs.get(instance.engine_id):
                            self._on_to_gpu(cfg, instance)
                        return resp
                except httpx.TimeoutException:
                    # Not retried here: `/synthesize`'s timeout is 30 minutes.
                    # The scheduler treats it as "engine unreachable".
                    raise
                except (httpx.TransportError, EngineBadResponseError) as exc:
                    # A refused connection, but also an engine that died
                    # while answering (RemoteProtocolError/ReadError: a GPU
                    # fault, the OOM killer, the desktop restarting it) or
                    # answered garbage. Worth another try.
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
            # The desktop's pool scaler may have removed this replica (and
            # its bookkeeping, `set_pool_sockets`) while the request was in
            # flight: a KeyError here would hide the real error (the
            # connection the replica's shutdown closed).
            if instance_id in self._inflight_synth:
                self._inflight_synth[instance_id] -= 1
