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
  after `IDLE_UNLOAD_S` with no `acquire()`/`synthesize()` activity (Kokoro
  on the CPU: `CPU_IDLE_UNLOAD_S`). This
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
      even unloading everything isn't enough, and it isn't only what one
      engine takes while it speaks (`_others_fill_the_card`), sets `vram_pressure = True`, which `Scheduler._next_job`/
      `_run_job` gate on to stop dispatching. Clears automatically,
      with hysteresis, once `used_total` again leaves headroom for the
      smallest configured engine, or a little when one is still loaded.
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
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Container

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
from app.services import later_packages, synth_split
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
# The same for the voice that comes with the app while it is on the CPU: it holds
# no video memory, and it is loaded ahead only once (ADR 56). Voice models hold
# more, and go after `IDLE_UNLOAD_S` there too.
CPU_IDLE_UNLOAD_S = 900.0
IDLE_CHECK_INTERVAL_S = 5.0

# VRAM governor tick interval — see the module docstring's "Runs the VRAM
# governor" section. 3s per the plan: quick enough to react to a game
# suddenly grabbing VRAM without polling sysfs so often it's noisy.
VRAM_GOVERNOR_INTERVAL_S = 3.0


SYNTH_BACKOFF_S = 0.5

UNREACHABLE_ERROR = "engine not reachable — is it running?"
# An idle connection to an engine is used again for this long. uvicorn closes it
# after 5 seconds, httpx's own limit: a request at that moment got no answer, and
# a healthy engine looked as if it had died.
ENGINE_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=2.0)
# The desktop app opens its window first and starts the voice after it (ADR
# 56): this long an engine that never answered yet reads "loading", not "is it
# running?".
STARTING_GRACE_S = 60.0
STARTING_POLL_S = 0.2
# After the graphics card had no room for a voice that speaks on the CPU, this
# long until it is asked again.
GPU_RETRY_S = 30.0
# Books that waited for room there (`books_wait`) go on when there is this much
# more than needed: free memory that hovers around the limit would stop and
# start them all the time.
ROOM_MARGIN_MB = 256.0
# Before they begin to wait, this long for Kotoba's own engines to say what they
# hold there now.
ROOM_ASK_S = 2.0
# The same after its process died on the way there: a broken driver would do that
# every time, and the CPU works.
GPU_CRASH_RETRY_S = 1800.0
# And after it couldn't move, but says that it may work later (out of memory):
# every try loads the whole model.
GPU_FAILED_RETRY_S = 600.0
# An engine on its way there can be too busy to answer /health. Without an answer
# for this long it isn't taken to be on its way any more.
GPU_SILENT_S = 120.0


# How long to wait for an engine whose process stopped. The desktop app looks
# every 3 s, but waits 30 s when it stopped twice within a minute, and then it has
# to start (apps/desktop/src/engines.js).
ENGINE_BACK_S = 180.0
ENGINE_BACK_POLL_S = 1.0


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


class _CpuStartError(EngineUnreachableError):
    """It couldn't start on the CPU (ADR 56). Loaded again it goes to the
    graphics card, which needs room there first."""


class EngineLoadError(EngineUnreachableError):
    """It runs, but says that it can't load, or doesn't get ready."""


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


class EngineTooBigError(EngineVramWaitError):
    """The same, but waiting won't help: it needs more than Kotoba may use of
    this card, also when nothing else is on it."""

    LIKE = "% of memory on the graphics card, and Kotoba can use %"  # finds the parts that failed with it

    def __init__(self, name: str, need_mb: float, most_mb: float) -> None:
        super().__init__(
            f"{name} needs {need_mb / 1024:.1f} GB of memory on the graphics card, "
            f"and Kotoba can use {most_mb / 1024:.1f} GB of it at most"
        )


def lost_engine(exc: Exception) -> bool:
    """Whether the engine's process stopped, or isn't there: whoever has work
    for it can wait for it (`EngineManager.wait_until_back`). Not when it is only
    slow, says that it can't load, or has no room on the graphics card."""
    return isinstance(exc, (httpx.TransportError, EngineUnreachableError)) and not isinstance(
        exc, (httpx.TimeoutException, EngineVramWaitError, EngineLoadError)
    )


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
    # Its /health `downloaded`: None when it doesn't say.
    downloaded: bool | None = None
    moving: bool | None = None
    process: str | None = None
    # Its process didn't take the last connection, or closed it. Not so when it
    # was only too slow, or answered nonsense.
    gone: bool = False
    # When `cache` was asked for, and when a part last failed: a new process may
    # speak since then, and somewhere else.
    asked_at: float = 0.0
    failed_at: float = -1.0
    # What its process holds on the graphics card, whatever its state: PyTorch
    # keeps some after an unload. The last it said when it is too busy to answer;
    # nothing once it is gone.
    vram_mb: float = 0.0
    # It ever said `cpu_first`.
    started_on_cpu: bool = False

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
        cpu_idle_unload_s: float = CPU_IDLE_UNLOAD_S,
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
            transport = httpx.AsyncHTTPTransport(uds=engine_uds, limits=ENGINE_LIMITS)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            limits=ENGINE_LIMITS,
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
        # The voice models whose process is being started (`VoiceModels`):
        # these read "unreachable" until they answer.
        self.being_started: Container[str] = ()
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
        self._cpu_idle_unload_s = cpu_idle_unload_s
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
        # During `vram_pressure`: whether other apps still have the card over its
        # limit, or it only lacks the room to begin again (`_vram_tick`).
        self._over_limit = True
        # What the last `_vram_tick` ended with: the card's usage, and what
        # Kotoba's engines hold of it (`vram_status`).
        self._looked: tuple[VramUsage | None, float] | None = None
        # How often Kotoba's own engines put the card over its limit, by speaking
        # at once: for the scaler, which then has fewer of them.
        self.outgrew_card = 0
        self.outgrew_with_mb = 0.0  # what they held together, the last time
        # Until when an engine that hasn't answered is still starting.
        self._first_answer_until = time.monotonic() + STARTING_GRACE_S
        self._starting_until = (
            self._first_answer_until if os.environ.get("KOTOBA_ENGINE_STARTS_LATER") == "1" else 0.0
        )
        self._answered: set[str] = set()  # engine ids
        if later_packages.pending():
            # The voice is still being downloaded: until it is there, however long.
            self._first_answer_until = self._starting_until = math.inf

            def there() -> None:
                self._first_answer_until = self._starting_until = time.monotonic() + STARTING_GRACE_S

            later_packages.when_there(there)
        # When an instance was last to go from the CPU to the graphics card (ADR 56).
        self._gpu_tried: dict[str, float] = {}
        # Its process died of the graphics card -> until when it keeps off it.
        self._gpu_crashed_until: dict[str, float] = {}
        # On their way there -> when that was asked, or last heard.
        self._to_gpu: dict[str, float] = {}
        # Asked to go there and not unloaded since -> its /health `process` then.
        self._went_to_gpu: dict[str, str | None] = {}
        # Speak on the CPU because the graphics card has no room (`books_wait`).
        self._no_room: set[str] = set()
        # Those for which the other engines are being asked what they hold.
        self._asking_room: set[str] = set()
        # Stayed on the CPU when it could have used the graphics card, and wasn't
        # on the card since. Also kept over an unload and a new process: the card
        # is the same, and with it full no part is made that would tell again.
        # What does tell: a part that is made asks for the card as always.
        self._cant_use_gpu: set[str] = set()
        # Engine id -> the last `gpu_usable` it said. Also of one that stopped.
        self._said_gpu_usable: dict[str, bool] = {}
        # Engine ids loading before anyone asked for them (`warm_on_cpu`).
        self._ahead: set[str] = set()
        # Awaited whenever `vram_pressure` or `_no_room` changes, so the Queue banner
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
                transport=httpx.AsyncHTTPTransport(uds=instance.uds, limits=ENGINE_LIMITS),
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
            for d in (
                self._last_activity, self._inflight_synth, self._vram_wait_reason, self._expected_vram_mb,
                self._gpu_tried, self._gpu_crashed_until, self._to_gpu, self._went_to_gpu,
            ):
                d.pop(iid, None)
            self._no_room.discard(iid)
            self._cant_use_gpu.discard(iid)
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
        `_idle_unload_s` (`_cpu_idle_unload_s` for Kokoro on the CPU).
        Iterates every instance in `self._pool(cfg)`, so a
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
                        on_cpu = not cfg.optional and self._is_cpu_instance(instance)
                        limit = self._cpu_idle_unload_s if on_cpu else self._idle_unload_s
                        if now - last > limit:
                            logger.info(
                                "unloading %r after %.0fs idle",
                                instance.instance_id, limit,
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

    def _starts_on_cpu(self, instance: EngineInstance) -> bool:
        """Whether it speaks on the CPU before it goes to the graphics card
        (ADR 56). While it doesn't answer: whether it did, or will most likely."""
        status = instance.cache or {}
        if "cpu_first" in status:
            return bool(status["cpu_first"])
        return instance.started_on_cpu or bool((self._cache.get(instance.engine_id) or {}).get("starting"))

    def _gpu_usable(self, engine_id: str) -> bool | None:
        """Whether PyTorch can use the graphics card, as far as is known: what
        this engine said, else what the others did, which have the same PyTorch.
        None: unknown, or they don't agree."""
        if engine_id in self._said_gpu_usable:
            return self._said_gpu_usable[engine_id]
        said = set(self._said_gpu_usable.values())
        return said.pop() if len(said) == 1 else None

    def _will_use_gpu(self, instance: EngineInstance) -> bool:
        """An engine says "cpu" before its first load, whatever it will use.
        Whether this one goes to the graphics card then. Only when that is
        known, or it can't do without: the others must not wait for a card they
        can't use, and loading one tells."""
        if (instance.cache or {}).get("loaded") or self._starts_on_cpu(instance):
            return False
        if get_engine_device() == "cpu" or instance.instance_id in self._cant_use_gpu:
            return False
        usable = self._gpu_usable(instance.engine_id)
        return usable is True or (usable is None and self.configs[instance.engine_id].gpu_only)

    def _needs_no_room(self, instance: EngineInstance) -> bool:
        """Whether loading it takes nothing on the graphics card."""
        return self._is_cpu_instance(instance) and not self._will_use_gpu(instance)

    def _belongs_on_cpu(self, instance: EngineInstance) -> bool:
        """Whether the CPU is the place of this voice now, so that a full
        graphics card is no reason to wait: for good (Kotoba is set to the CPU,
        the voice can't use the card, or needs more than Kotoba may ever use
        there), or for a while, after it failed or died there. The one rule for
        that (ADR 56, point 6)."""
        iid = instance.instance_id
        if instance.moving or iid in self._to_gpu:
            return False
        if self._starts_on_cpu(instance):
            return (
                iid in self._cant_use_gpu
                or self._gpu_tried.get(iid, 0.0) > time.monotonic()
                or self._too_big(instance)
            )
        return self._needs_no_room(instance)

    def stays_on_cpu(self, engine_id: str) -> bool:
        """Whether this voice is read on the CPU here, and not only until it
        has moved to the graphics card (`instance_on_cpu` says that too)."""
        try:
            _cfg, instance = self._resolve_instance(engine_id)
        except KeyError:
            return False
        return self._belongs_on_cpu(instance)

    def _all_cpu(self) -> bool:
        """Whether nothing here uses the graphics card, or will soon."""
        insts = [i for cfg in self.configs.values() for i in self._pool(cfg)]
        return bool(insts) and all(self._belongs_on_cpu(i) for i in insts)

    def books_wait(self, instance_id: str) -> bool:
        """Whether preparing and exporting books wait with this voice, because
        the graphics card is full (ADR 56). What is listened to doesn't, when
        `listener_goes_on`."""
        try:
            _cfg, instance = self._resolve_instance(instance_id)
        except KeyError:
            return self.vram_pressure
        if self._belongs_on_cpu(instance) or self._never_fits(instance):
            return False  # nothing to wait for: `acquire` says that it is too big
        return self.vram_pressure or instance_id in self._no_room

    def _never_fits(self, instance: EngineInstance) -> bool:
        """Whether this voice needs the graphics card, and more of it than Kotoba
        may ever use. Not while it is loaded or loading: it did get in."""
        if (instance.cache or {}).get("loaded") or self._is_coming(instance) or self._starts_on_cpu(instance):
            return False
        return not self._needs_no_room(instance) and self._too_big(instance)

    def check_fits(self, engine_id: str) -> None:
        """Raises `EngineTooBigError` when this voice can never fit on the
        graphics card, so that waiting for room there won't help. Not while it is
        loaded: the governor unloads it first, and it may go on on the CPU."""
        cfg = self.configs[engine_id]
        instance = self._primary(cfg)
        if self._too_big(instance) and not (instance.cache or {}).get("loaded"):
            raise EngineTooBigError(cfg.display_name, self._expected_for(instance.instance_id), self._budget_mb())

    def fits_now(self, engine_id: str) -> bool:
        """Whether `check_fits` has nothing to say, for certain: not before the
        card was read."""
        instance = self._primary(self.configs[engine_id])
        if self._needs_no_room(instance):
            return True
        known = self.vram_budget_override_mb is not None or self._vram_last_usage is not None
        return known and not self._too_big(instance)

    def _misses_room(self, instance: EngineInstance) -> bool:
        """Whether this voice speaks on the CPU only because other apps leave
        too little room on the graphics card."""
        iid = instance.instance_id
        if not (instance.cache or {}).get("cpu_first") or iid in self._to_gpu:
            return False
        usage = self._read_vram()  # first: `_belongs_on_cpu` needs the card's size
        if usage is None or self._belongs_on_cpu(instance):
            return False
        expected, budget = self._expected_for(iid), self._budget_mb()
        if iid in self._no_room:
            expected += min(ROOM_MARGIN_MB, (budget - expected) / 2)
        # Only what other apps use: a voice model that reads now is unloaded
        # when it is done, and this voice needn't wait for that. One that is
        # loading holds more by the time the card is read than it said, so what
        # it still needs can be its own too: no reason to begin to wait.
        ours = self._held_mb()
        if iid not in self._no_room:
            ours += self._still_coming_mb(iid)
        return max(usage.used_mb - ours, 0.0) + expected > budget

    def _look_for_room(self, instance: EngineInstance) -> None:
        """Keeps `_no_room` up to date. Also without anything being made: the
        governor looks at every tick, or what waits would wait for ever."""
        iid, misses = instance.instance_id, self._misses_room(instance)
        if misses == (iid in self._no_room):
            return
        if misses and (others := self._others_on_gpu(instance)):
            # A voice model that grew since it was last asked looks like another
            # app. Not waited for here: it can be slow to answer.
            if iid not in self._asking_room:
                self._asking_room.add(iid)
                start_task(self._ask_before_waiting(instance, others))
            return
        self._set_no_room(instance, misses)

    def _others_on_gpu(self, instance: EngineInstance | None) -> list[tuple[EngineConfig, EngineInstance]]:
        return [
            (cfg, i) for cfg in self.configs.values() for i in self._pool(cfg)
            if i is not instance and (i.vram_mb or self._is_coming(i))
        ]

    async def _ask_what_they_hold(self, engines: list[tuple[EngineConfig, EngineInstance]]) -> None:
        """Brings `vram_mb` up to date. An engine that doesn't answer in time
        counts for what it said last."""

        async def ask(cfg: EngineConfig, instance: EngineInstance) -> None:
            async with asyncio.timeout(ROOM_ASK_S):
                await self._refresh_instance_and_remerge(instance, cfg)

        await asyncio.gather(*(ask(cfg, i) for cfg, i in engines), return_exceptions=True)

    async def _ask_before_waiting(
        self, instance: EngineInstance, others: list[tuple[EngineConfig, EngineInstance]]
    ) -> None:
        """The rest of `_look_for_room`, with what the other engines hold now."""
        iid = instance.instance_id
        try:
            await self._ask_what_they_hold(others)
            still_there = any(i is instance for i in self._pool(self.configs[instance.engine_id]))
            if still_there and iid not in self._no_room and self._misses_room(instance):
                self._set_no_room(instance, True)
        finally:
            self._asking_room.discard(iid)

    def _set_no_room(self, instance: EngineInstance, misses: bool) -> None:
        iid = instance.instance_id
        if misses:
            logger.info("no room on the graphics card for %r: preparing books waits", iid)
            self._no_room.add(iid)
        else:
            self._no_room.discard(iid)
            if self._gpu_tried.get(iid, 0.0) <= time.monotonic():
                self._gpu_tried.pop(iid, None)  # there after its next part, not half a minute later
        if self.on_pressure_change is not None:
            start_task(self._tell_pressure_change())

    def _held_mb(self) -> float:
        """What Kotoba's engines hold on the card together."""
        return sum(i.vram_mb for cfg in self.configs.values() for i in self._pool(cfg))

    def _needs_mb(self, instance: EngineInstance) -> float:
        """What it takes on top of what is in use, to load `instance`. What it
        still holds of the last time is in both numbers."""
        return max(self._expected_for(instance.instance_id) - instance.vram_mb, 0.0)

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
        engine_id = instance_id.split("#", 1)[0]
        table = float(DEFAULT_EXPECTED_VRAM_MB.get(engine_id, 1000))
        seen = self._expected_vram_mb.get(instance_id)
        if seen is None:
            return table
        # Seen to hold more than Kotoba may use, though it should fit: a peak,
        # or a wrong number. A voice that only runs on the card would never be
        # loaded again to correct that. One that starts on the CPU just stays there.
        cfg = self.configs.get(engine_id)
        usual = float(cfg.expected_vram_mb) if cfg and cfg.expected_vram_mb else table
        instance = next((i for i in self._instances.get(engine_id, []) if i.instance_id == instance_id), None)
        starts_on_cpu = instance is None or instance.started_on_cpu or self._starts_on_cpu(instance)
        if not starts_on_cpu and usual <= self._budget_mb() < seen:
            return usual
        return seen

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

    def vram_status(self, *, waits: bool = False) -> dict[str, Any]:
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
        "what does `GET /api/engines` report for this engine" there).

        `waits`: something waits for room, so with the numbers that was decided
        on. The card is also read in between, and newer ones could say that there
        is room while the wait only ends at the next look."""
        usage, held = self._vram_last_usage, self._held_mb()
        if waits and self._looked is not None and self._looked[0] is not None:
            usage, held = self._looked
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
            others_mb = max(usage.used_mb - held, 0.0)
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
        found = self._unloadable_instances(exclude_instance_id=exclude_instance_id, exclude_engine_id=exclude_engine_id)
        return found[0] if found else None

    def _unloadable_instances(
        self, *, exclude_instance_id: str | None = None, exclude_engine_id: str | None = None, idle_s: float = 0.0
    ) -> list[tuple[EngineConfig, EngineInstance]]:
        """Every candidate of `_lru_unloadable_instance`, the first to go first.
        `idle_s`: only what wasn't used for that long."""
        now = time.monotonic()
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
                last = self._last_activity.get(inst.instance_id)
                if last is not None and now - last < idle_s:
                    continue
                candidates.append((last or 0.0, cfg, inst))
        candidates.sort(key=lambda t: t[0])
        return [(cfg, inst) for _, cfg, inst in candidates]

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
        if self.vram_reader is None or self._needs_no_room(instance):
            self._vram_wait_reason.pop(instance.instance_id, None)  # it starts on the CPU after all
            return True
        return await self._make_room(cfg, instance)

    def _is_coming(self, instance: EngineInstance) -> bool:
        """On its way to the graphics card, or loading there. Not while it
        downloads its model, which can take long."""
        if instance.instance_id in self._to_gpu:
            return True
        status = instance.cache or {}
        return (
            status.get("availability") == "loading"
            and (status.get("progress") or {}).get("stage") != "downloading"
            and not self.instance_on_cpu(instance.instance_id)
        )

    def _still_coming_mb(self, instance_id: str) -> float:
        """What the engines that are `_is_coming` don't hold yet, but will. Not
        counting `instance_id` itself."""
        return sum(
            self._needs_mb(inst)
            for cfg in self.configs.values()
            for inst in self._pool(cfg)
            if inst.instance_id != instance_id and self._is_coming(inst)
        )

    async def _vram_claimed(self, instance: EngineInstance) -> float | None:
        """What is in use on the card, plus what is on its way there next to
        `instance`. None when the card can't be read."""
        for cfg in self.configs.values():
            for inst in list(self._pool(cfg)):
                if inst is not instance and self._is_coming(inst):
                    # What it holds by now, or that would count twice.
                    await self._refresh_instance_and_remerge(inst, cfg)
        usage = self._read_vram()
        return None if usage is None else usage.used_mb + self._still_coming_mb(instance.instance_id)

    async def _make_room(self, cfg: EngineConfig, instance: EngineInstance, *, optional: bool = False) -> bool:
        """The rest of `_vram_admit_instance`. `optional`: it goes on without
        the graphics card, so nobody is told it waits for memory, and nothing
        is unloaded for it unless that makes enough room, nor what was used less
        than the idle time ago: a book that is listened to pauses between parts."""

        def unloadable() -> list[tuple[EngineConfig, EngineInstance]]:
            return self._unloadable_instances(
                exclude_instance_id=instance.instance_id, exclude_engine_id=cfg.id,
                idle_s=self._idle_unload_s if optional else 0.0,
            )

        used = await self._vram_claimed(instance)
        if used is None:
            return True  # governor disabled -- never block a load
        budget = self._budget_mb()
        expected = self._needs_mb(instance)
        if optional:
            freed = sum((inst.cache or {}).get("vram_used_mb") or 0.0 for _, inst in unloadable())
            if used - freed + expected > budget:
                return False

        while used + expected > budget and (victims := unloadable()):
            victim_cfg, victim_inst = victims[0]
            logger.info(
                "VRAM admission for %r needs room (used=%.0f expected=%.0f budget=%.0f) "
                "-- unloading idle %r first",
                instance.instance_id, used, expected, budget, victim_inst.instance_id,
            )
            await self._unload_instance_and_wait(victim_inst, victim_cfg)
            self._last_activity.pop(victim_inst.instance_id, None)
            await self._publish_governor_action(
                victim_cfg.id, f"unloaded to make room for {cfg.display_name}"
            )
            used = await self._vram_claimed(instance)
            if used is None:
                return True
            budget = self._budget_mb()

        if used + expected <= budget:
            self._vram_wait_reason.pop(instance.instance_id, None)
            return True

        if optional:
            return False
        free_mb = max(budget - used, 0.0)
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
        try:
            await self._look_at_card()
        finally:
            self._looked = (self._vram_last_usage, self._held_mb())

    async def _look_at_card(self) -> None:
        for cfg in self.configs.values():
            for inst in self._pool(cfg):
                self._look_for_room(inst)
        if self._all_cpu():
            # Every engine runs on CPU: card usage is none of our business.
            await self._set_pressure(False)
            return
        usage = self._read_vram()
        if usage is None:
            return
        budget = self._budget_mb()
        if usage.used_mb > budget:
            # Asked without the lock: an engine can be slow to answer.
            if (
                await self._shed_for_pressure(budget) and not (self.vram_pressure and self._over_limit)
                and await self._others_fill_the_card()
            ):
                self._over_limit = True
                if self.vram_pressure:
                    await self._tell_pressure_change()  # who listened could go on
                    return
                logger.warning(
                    "VRAM pressure: %.0f MB used > %.0f MB budget with nothing left to unload "
                    "-- pausing synthesis", usage.used_mb, budget,
                )
                await self._set_pressure(True)
            return
        if self.vram_pressure:
            # Hysteresis: only clear once there's headroom for the
            # smallest configured engine, not the instant we dip under
            # budget by one MB -- otherwise a single loaded engine could
            # flap admitted/evicted every tick right at the boundary. An
            # engine that is still there needs no room for a second one.
            still_there = any(
                (i.cache or {}).get("loaded") and not self._is_cpu_instance(i)
                for cfg in self.configs.values() for i in self._pool(cfg)
            )
            headroom = min(map(self._expected_for, self._expected_vram_mb), default=0.0)
            if still_there:
                headroom = min(headroom, ROOM_MARGIN_MB)
            if usage.used_mb + headroom <= budget:
                logger.info(
                    "VRAM pressure cleared (%.0f MB used, %.0f MB budget)", usage.used_mb, budget
                )
                await self._set_pressure(False)
            elif self._over_limit:
                self._over_limit = False
                await self._tell_pressure_change()  # who listens can go on

    async def _others_fill_the_card(self) -> bool:
        """Over the budget, with nothing left to unload: whether that is more
        than what one engine of Kotoba took on top of its need at rest, while
        it speaks. Only one: several at once would go far over it together."""
        await self._ask_what_they_hold(self._others_on_gpu(None))
        usage = self._read_vram()  # after asking, so that both are of the same moment
        if usage is None:
            return False
        grown = [
            max(i.vram_mb - self._expected_for(i.instance_id), 0.0)
            for cfg in self.configs.values() for i in self._pool(cfg)
        ]
        if usage.used_mb - max(grown, default=0.0) <= self._budget_mb():
            return False
        if usage.used_mb - sum(grown) <= self._budget_mb():
            self.outgrew_card += 1
            self.outgrew_with_mb = self._held_mb()
        return True

    async def room_for_all_mb(self) -> float | None:
        """What Kotoba's engines may hold together, next to what other apps use
        now. None when the card can't be read."""
        await self._ask_what_they_hold(self._others_on_gpu(None))
        usage = self._read_vram()
        return None if usage is None else self._budget_mb() - max(usage.used_mb - self._held_mb(), 0.0)

    async def _set_pressure(self, value: bool) -> None:
        """Sets `vram_pressure`; on a flip, tells `on_pressure_change` (the
        generation queue's `paused` field derives from it)."""
        if self.vram_pressure == value:
            return
        self.vram_pressure = value
        await self._tell_pressure_change()

    async def _tell_pressure_change(self) -> None:
        if self.on_pressure_change is not None:
            try:
                await self.on_pressure_change()
            except Exception:
                logger.exception("vram pressure change notification failed")

    async def _shed_for_pressure(self, budget: float) -> bool:
        """`used_total > budget` right now (e.g. a game just started) --
        unloads loaded INSTANCES (any engine's, any replica) LRU-first
        until back under budget or nothing eligible is left -- freeing a
        single Kokoro replica's ~1.2GB is a real, useful partial step now,
        not just an all-or-nothing per-engine unload. True when that isn't
        enough: another process fills the card, or an engine that can't be
        unloaded because it speaks (`_others_fill_the_card`)."""
        async with self._lock:
            while True:
                usage = self._read_vram()
                if usage is None or usage.used_mb <= budget:
                    return False
                victim = self._lru_unloadable_instance()
                if victim is None:
                    return True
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
        since = time.monotonic()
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
            instance.downloaded = health.downloaded
            instance.moving = health.moving
            instance.process = health.process
            if health.gpu_usable is not None:
                self._said_gpu_usable[cfg.id] = health.gpu_usable
            instance.gone = False
            instance.vram_mb = health.vram_used_mb or 0.0
            instance.started_on_cpu = instance.started_on_cpu or health.cpu_first
        except (httpx.HTTPError, ValueError) as exc:
            instance.gone = isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError))
            instance.asked_at = since
            if instance.gone:
                instance.vram_mb = 0.0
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
        instance.asked_at = since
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
            # Loaded there without `cpu_first`: on its way to the graphics card,
            # or it couldn't get there.
            "reads_without_gpu": health.cpu_first or (health.loaded and health.device.lower().startswith("cpu")),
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
        since, before = time.monotonic(), instance.cache
        last_used = self._last_activity.get(instance.instance_id)
        instance.cache = status = await self._fetch_instance_status(instance, cfg)
        if not any(i is instance for i in self._pool(cfg)):
            return status  # removed meanwhile: the next one gets its number
        if (
            status["warm"] and status["vram_used_mb"] and not instance.moving and not self._is_cpu_instance(instance)
            and not self._inflight_synth.get(instance.instance_id)
            and self._last_activity.get(instance.instance_id) == last_used
        ):
            # What it needs on the graphics card. Only at rest: while it speaks
            # PyTorch keeps far more, and with that it would never fit again.
            self._expected_vram_mb[instance.instance_id] = float(status["vram_used_mb"])
        if since >= self._to_gpu.get(instance.instance_id, since):  # else it is from before the move
            self._watch_move(instance, status)
        if status["availability"] == "unreachable" and not instance.gone and instance.instance_id in self._to_gpu and before:
            # Only too busy loading to answer in time: it still speaks on the CPU.
            instance.cache = status = before
        if status["warm"] and not instance.moving and instance.instance_id not in self._to_gpu:
            if not self._is_cpu_instance(instance):
                self._cant_use_gpu.discard(instance.instance_id)
            elif not status["cpu_first"]:
                self._cant_use_gpu.add(instance.instance_id)
        self._look_for_room(instance)
        return status

    def _watch_move(self, instance: EngineInstance, status: dict[str, Any]) -> None:
        """Whether an engine that was asked to move (`_to_gpu`) still does, and
        whether it lives on the graphics card after that (`_went_to_gpu`)."""
        iid = instance.instance_id
        if iid not in self._went_to_gpu:
            return
        now = time.monotonic()
        # Closed the connection, or back already as a new process. Nobody
        # restarts it on purpose while Kotoba runs.
        if instance.gone or instance.process != self._went_to_gpu[iid]:
            logger.warning("%r died of the graphics card, or on its way there: it stays on the CPU for a while", iid)
            self._gpu_tried[iid] = now + GPU_CRASH_RETRY_S - GPU_RETRY_S
            self._gpu_crashed_until[iid] = now + GPU_CRASH_RETRY_S
            del self._went_to_gpu[iid]
            self._to_gpu.pop(iid, None)
            return
        if status["loaded"] is False:  # unloaded, by the api or by itself
            del self._went_to_gpu[iid]
            self._to_gpu.pop(iid, None)
            return
        if iid not in self._to_gpu:
            return
        if status["availability"] == "unreachable":
            if now - self._to_gpu[iid] <= GPU_SILENT_S:
                return
        elif instance.moving:
            self._to_gpu[iid] = now
            return
        elif self._is_cpu_instance(instance):
            # `cpu_first` says whether it is asked again.
            logger.info("%r couldn't move to the graphics card", iid)
            self._gpu_tried[iid] = now + GPU_FAILED_RETRY_S - GPU_RETRY_S
            del self._went_to_gpu[iid]
        del self._to_gpu[iid]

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
        # What is listened to is read by the first one.
        merged["reads_without_gpu"] = bool((instances[0].cache or {}).get("reads_without_gpu"))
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
        usage = None if self.vram_reader is None or self._needs_no_room(instance) else self._read_vram()
        if usage is None:
            return True
        used = usage.used_mb + self._still_coming_mb(instance.instance_id)
        return used + self._needs_mb(instance) <= self._budget_mb()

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

    async def _acquire_instance(self, cfg: EngineConfig, instance: EngineInstance, *, ahead: bool = False) -> None:
        """Shared implementation behind `acquire()`/`acquire_instance()`
        — the only place that performs the cross-engine
        eviction step, so every entry point gets the identical rule: unload
        every OTHER non-coresident engine's whole pool (never THIS engine's
        own other replicas — see `acquire_instance`'s docstring), then run
        VRAM admission, then `/load` if admitted. `ahead` (`warm_on_cpu`):
        on the CPU or not at all."""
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
            if ahead and not self._can_warm(instance):
                return  # changed while it waited for its turn
            if instance.gone:  # nothing to unload other voices for
                raise EngineUnreachableError(f"could not reach engine {cfg.id!r} ({instance.instance_id}) to load it")
            if self._never_fits(instance):
                self.check_fits(cfg.id)  # before the other voices are unloaded for it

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

            try:
                await self._admit_and_load(cfg, instance)
            except _CpuStartError:
                if ahead:
                    raise
                await self._admit_and_load(cfg, instance)
            self.note_activity(instance.instance_id)

    def has_answered(self, engine_id: str) -> bool:
        """Whether it ran since Kotoba started. If not, it may still be starting."""
        return engine_id in self._answered

    async def wait_until_back(self, engine_id: str) -> bool:
        """After `lost_engine`: waits until the engine's first process answers
        again. False when it doesn't come back. One that never answered may not
        be there at all: only waited for while Kotoba itself just started."""
        cfg = self.configs[engine_id]
        back_by = time.monotonic() + ENGINE_BACK_S if engine_id in self._answered else None

        def too_late() -> bool:
            # Read each time: it only starts to count once the voice is there.
            return time.monotonic() >= (self._first_answer_until if back_by is None else back_by)

        if too_late():
            return False
        while engine_id not in self.parked:  # `acquire` starts that one
            status = await self._refresh_instance_and_remerge(self._primary(cfg), cfg)
            if status.get("availability") != "unreachable":
                return True
            if too_late():
                return False
            await asyncio.sleep(ENGINE_BACK_POLL_S)
        return True

    async def worth_trying(self, engine_id: str) -> bool:
        """After `acquire` was refused (`EngineVramWaitError`): whether it may
        work now. Trying unloads the other voices first, so a caller that waits
        would take them away again and again, for nothing. Also True when it can
        never work: `acquire` says so."""
        cfg = self.configs[engine_id]
        instance = self._primary(cfg)
        status = await self._refresh_instance_and_remerge(instance, cfg)
        if status.get("loaded") or self._needs_no_room(instance) or instance.gone:
            return True
        used = await self._vram_claimed(instance)
        if used is None or self._too_big(instance):
            return True
        freed = sum(
            (i.cache or {}).get("vram_used_mb") or 0.0 for _, i in self._unloadable_instances(exclude_engine_id=cfg.id)
        )
        return used - freed + self._needs_mb(instance) <= self._budget_mb()

    def _too_big(self, instance: EngineInstance) -> bool:
        """Not when the card wasn't read yet, or can't be."""
        if self.vram_budget_override_mb is None and self._vram_last_usage is None:
            return False
        return self._expected_for(instance.instance_id) > self._budget_mb()

    async def _admit_and_load(self, cfg: EngineConfig, instance: EngineInstance) -> None:
        if not await self._vram_admit_instance(cfg, instance):
            if instance is self._primary(cfg):
                self.check_fits(cfg.id)
            raise EngineVramWaitError(self._vram_wait_reason.get(instance.instance_id, "waiting for VRAM"))
        await self._load_instance_and_wait(instance, cfg)

    @staticmethod
    def _can_warm(instance: EngineInstance) -> bool:
        """Idle, and loading it touches neither the graphics card nor the network."""
        status = instance.cache or {}
        return (
            status.get("availability") == "idle"
            and bool(get_engine_device() == "cpu" or status.get("cpu_first"))
            and bool(instance.downloaded)  # not when it doesn't say
        )

    async def warm_on_cpu(self, engine_id: str) -> bool:
        """Loads an engine ahead of time, when that is on the CPU only (ADR
        56): whoever just reads keeps the graphics card's memory. Nor does it
        download anything: nobody asked for a voice yet."""
        cfg = self.configs[engine_id]
        instance = self._primary(cfg)
        await self._refresh_instance_and_remerge(instance, cfg)
        if not self._can_warm(instance):
            return False
        self._ahead.add(engine_id)
        try:
            await self._acquire_instance(cfg, instance, ahead=True)
        except _CpuStartError:
            logger.warning("%r couldn't be loaded ahead of time on the CPU", engine_id)
            return False
        finally:
            self._ahead.discard(engine_id)
        return True

    def crashed_on_gpu(self, engine_id: str) -> bool:
        """Whether this voice keeps off the graphics card because it died there.
        Once that time is over, until the first one has tried it again: extras
        load there at once."""
        now = time.monotonic()
        return any(
            iid in self._gpu_crashed_until and (now < self._gpu_crashed_until[iid] or self.instance_on_cpu(iid))
            for iid in (i.instance_id for i in self._pool(self.configs[engine_id]))
        )

    def _on_to_gpu(self, cfg: EngineConfig, instance: EngineInstance) -> None:
        """After it read something: on to the graphics card, if it is still on
        the CPU. Not before, so that loading doesn't slow the first words."""
        if instance.instance_id in self._to_gpu:
            return  # on its way
        now = time.monotonic()
        last = self._gpu_tried.get(instance.instance_id)
        if (instance.cache or {}).get("cpu_first") and (last is None or now - last >= GPU_RETRY_S):
            self._gpu_tried[instance.instance_id] = now
            self._gpu_crashed_until.pop(instance.instance_id, None)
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
            except httpx.HTTPError as exc:
                logger.warning("couldn't ask %s to use the graphics card: %s", iid, exc)
                if isinstance(exc, (httpx.HTTPStatusError, httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
                    return  # refused, or it never got there
                # Else it may be moving: the next /health tells.
            self._to_gpu[iid] = time.monotonic()
            self._went_to_gpu[iid] = instance.process

    async def unload_instance(self, instance_id: str) -> None:
        """Unloads exactly the named replica, leaving every sibling in its pool untouched."""
        cfg, instance = self._resolve_instance(instance_id)
        async with self._lock:
            await self._unload_instance_and_wait(instance, cfg)

    async def _unload_instance_and_wait(
        self, instance: EngineInstance, cfg: EngineConfig, timeout: float = UNLOAD_TIMEOUT_S
    ) -> None:
        moving = self._to_gpu.pop(instance.instance_id, None) is not None
        try:
            await self._http(instance).post(f"{instance.url}/unload")
        except httpx.HTTPError as exc:
            logger.warning("unload request to %s failed: %s", instance.instance_id, exc)
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = await self._refresh_instance_and_remerge(instance, cfg)
            # It ends its move first, and can be too busy with that to answer.
            busy = moving and status.get("availability") == "unreachable" and not instance.gone
            if not status.get("loaded") and not busy:
                return
            await asyncio.sleep(LOAD_POLL_INTERVAL_S)
        logger.warning("timed out waiting for %s to unload", instance.instance_id)

    async def _load_instance_and_wait(
        self, instance: EngineInstance, cfg: EngineConfig, timeout: float = LOAD_TIMEOUT_S
    ) -> None:
        starts_on_cpu = bool((instance.cache or {}).get("cpu_first"))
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
                raise EngineLoadError(f"engine {cfg.id!r} failed to load: {status.get('error')}")
            if instance.gone:
                raise EngineUnreachableError(f"engine {cfg.id!r} stopped while it loaded")
            if status.get("availability") == "idle":  # it reads "loading" from the moment it accepted
                if starts_on_cpu and not status.get("cpu_first"):
                    raise _CpuStartError(f"engine {cfg.id!r} couldn't start on the CPU")
                raise EngineUnreachableError(f"engine {cfg.id!r} stopped loading")
            await asyncio.sleep(LOAD_POLL_INTERVAL_S)
        raise EngineLoadError(f"engine {cfg.id!r} did not warm up within {timeout}s")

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

    def listener_goes_on(self, instance_id: str) -> bool:
        """Whether who listens gets new audio while `books_wait`: from the CPU,
        or from a voice that is still on the card, once that is under its limit.
        Books wait for more room than that, or they would stop and start."""
        if self.reads_without_gpu(instance_id):
            return True
        try:
            _cfg, instance = self._resolve_instance(instance_id)
        except KeyError:
            return False
        return self.vram_pressure and not self._over_limit and bool((instance.cache or {}).get("warm"))

    def reads_without_gpu(self, instance_id: str) -> bool:
        """Whether this replica can speak without the graphics card's memory:
        it is on the CPU, or starts there when it is loaded (ADR 56)."""
        try:
            _cfg, instance = self._resolve_instance(instance_id)
        except KeyError:
            return False
        return bool((instance.cache or {}).get("reads_without_gpu"))

    def instance_on_cpu(self, instance_id: str) -> bool:
        """Whether this replica runs on the CPU. An engine only knows its
        device once loaded (`/health` says "cpu" before that), so until then
        it's what this installation is set up for, or the CPU when it starts
        there (ADR 56). One that hasn't answered yet most likely does."""
        try:
            cfg, instance = self._resolve_instance(instance_id)
        except KeyError:
            return False
        status = instance.cache or {}
        if status.get("loaded"):
            return self._is_cpu_instance(instance)
        starting = (self._cache.get(cfg.id) or {}).get("starting")
        return get_engine_device() == "cpu" or bool(status.get("cpu_first") or starting)

    def synth_speed_x(self, engine_id: str) -> float | None:
        """Seconds of audio `engine_id` makes per second here (see
        `engine_speed.py`), None until it has made some."""
        if self.speed is None or engine_id not in self.configs:
            return None
        kind = "cpu" if self.instance_on_cpu(engine_id) else "gpu"
        return self.speed.latest(f"{engine_id}:{kind}")

    def _speaks_on(self, instance: EngineInstance) -> str | None:
        """"cpu" or "gpu", as far as that is certain: during the move it can be
        either, and after a failure it can be a new process."""
        status = instance.cache or {}
        if instance.instance_id in self._to_gpu or instance.asked_at <= instance.failed_at or not status.get("loaded"):
            return None
        return "cpu" if (status.get("device") or "cpu") == "cpu" else "gpu"

    def _record_speed(self, instance: EngineInstance, kind: str | None, audio_s: float, wall_s: float) -> None:
        """`kind`: where it spoke when the part was asked for."""
        if self.speed is None or kind is None or kind != self._speaks_on(instance):
            return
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
                    t0, kind = time.monotonic(), self._speaks_on(instance)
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
                        self._record_speed(instance, kind, resp.duration_s, time.monotonic() - t0)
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
                instance.failed_at = time.monotonic()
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
