"""Automatic engine pool size ("prepare another book whenever there is VRAM
to spare, give it back when another app needs it").

The api only DECIDES; the launcher (apps/desktop/src/engines.js) owns the
processes (ADR 54). Every `interval_s` the scaler computes a `desired` pool
size for ONE engine. The launcher reads it (`GET /api/engines/processes`,
`counts`), spawns/stops engine processes and tells the api the resulting
socket list (`PUT /api/engines/{engine_id}/pool`). `GET /api/engines/pool`
and the SSE `engines.pool` show the same to Settings, with the reason.

Which engine: the one the first waiting book in the queue is prepared with
(`_choose_engine`), so a book on Kitten or Zonos gets the extra engines a
Kokoro book gets. When that changes, the new engine starts from its
running size and the desktop stops the previous engine's extras. Without a
waiting book the scaler stays on its last engine and shrinks it to 1.

Algorithm (`next_desired`, pure, unit-tested):

- Not eligible -> 1. Eligible = a GPU with readable VRAM, downloads not
  paused, the engines not on the CPU, and no other program busy on the
  graphics card (`host_load.py`: a game, a video editor). The pool frees
  the card for it: held at one engine (reason `busy`) once two samples in
  a row (`HOST_SAMPLE_S` apart) show other programs over `HOST_GPU_BUSY`
  of its time, until `HOST_QUIET_S` without that. Nor while the voice keeps
  off the card because it died there (`crashed`, ADR 56).
- `want` = `cap` while a queued book (background synthesis, not stuck
  on failed parts) is waiting or listened to, else 1. The pool prepares one book
  at a time with every engine on it (ADR 36): one Kokoro process runs
  batch-1 forwards that leave most of the GPU idle, so a single book gets
  much faster with several engines. How many is left to the rules below
  (free VRAM, the reserve); `cap` = 24, and <= the CPU
  cores over the engine's `cpu_per_engine` (engines.yaml): an engine that
  listens to its own audio (the aligner) is CPU-bound well before VRAM
  runs out.
- All of this is the AUTOMATIC mode (`parallel_prepare` NULL, the
  default). With "Engines per book" set to a number the pool is exactly
  that many while a book waits, started at once, and none of these rules
  apply (`_tick_fixed`). Only when they put the card over its limit by
  speaking at once is it one fewer, for `CEILING_RETRY_S` or until there is
  room for all of them.
- Pressure (free VRAM < the reserve, the governor's `vram_pressure`, or an
  extra instance refused admission): scale DOWN one engine per tick.
- Otherwise, `want` below the current size: drop to `want` at once.
- `want` above the current size: +1, but only after free VRAM has stayed
  >= reserve + `up_margin` x per_engine_mb for `up_hold_s` (and the
  previous change has been applied, i.e. running == desired); the hold
  restarts after each step so the new engine can load before the next is
  judged. The margin is there because `per_engine_mb` is what a loaded
  engine holds at rest; one that is synthesizing holds more.
- Nothing is learned or kept between runs (#342): every decision is made
  from the video memory free right now. (Versions before kept a history of
  the sizes that held and the VRAM other apps used; `remove_old_history`
  deletes those files.)
- Cool-down: after a pressure scale-down, no growth until `blocked_until`
  (the scaler's state, not this function's). An engine that is added and
  then lost to pressure within `FLAP_WINDOW_S` doubles the cool-down (up to
  `MAX_COOLDOWN_S`); `STABLE_RESET_S` without a pressure drop resets it.
  Without this the pool flapped: +1, the new engine starts working, free
  VRAM dips under the reserve, -1, VRAM frees up, +1 again 20 s later.

Throughput (`_note_throughput`): VRAM and the CPU cap say how many engines
FIT, not how many HELP. Past the point where the GPU is saturated another
engine adds little audio and a lot of CPU load (measured with Kitten: 4
engines 185 parts/min at 100% GPU, 5 engines 198 with the load average at
30 on 16 cores). So while a book is being prepared the scaler measures the
audio made per second at each size (`scheduler.audio_seconds_made`; after
`WARMUP_S` for a new engine to load, over `MEASURE_S`), grows only from a
measured size, and when a size made less than `MIN_GAIN` more than the one
below it, steps back to that one and stays there (`ceiling`, reason
`saturated`) for `CEILING_RETRY_S` (another book, a game closed, ...).
Measurements older than `RATE_FRESH_S` aren't compared.

RAM (#247): a GPU engine holds much more RAM than VRAM (Kokoro on ROCm:
1.5 GB private for 1 GB of VRAM), so sized by VRAM alone a big card on a
16 GB computer could take the pool past the RAM and into swap or the OOM
killer. So growth also needs the RAM for one more engine
(`ram_per_engine_mb` x the same margin as VRAM) on top of `RAM_MARGIN_MB`
in the system's available memory (`host_load.available_memory`:
MemAvailable), and available memory under `RAM_LOW_MB` is pressure like
VRAM's: one engine fewer per tick, never below 1, the same cool-down.
Reason `low_ram` when RAM, not VRAM, is what holds the pool back. What one
more engine costs is the largest `ram_private_mb` a loaded engine reports
(engines/common/ram.py), else `ram_mb` in engines.yaml, else
`config.DEFAULT_RAM_MB`. A fixed "Engines per book" isn't limited; the
snapshot's `ram_fits` says how many engines fit, for Settings' warning.

`per_engine_mb` is what ONE MORE engine would hold: the smallest loaded
instance's `vram_used_mb`, but no more than the largest any instance held
when the scaler first saw it loaded (a fresh engine). Only instances on the
card count: one on the CPU, or still moving to the card (ADR 56), holds less.
A busy engine's cache grows toward its peak (one lone engine reached 8.5 GB), and pricing the
next engine at that kept the pool at 1 with ~5 GB to spare. Falls back to
the engine's expected VRAM when nothing is loaded.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable


from app.config import DEFAULT_RAM_MB, get_data_dir
from app.db import Database
from app.services.engines import MAX_POOL_SIZE, ROOM_MARGIN_MB, EngineInstance, EngineManager
from app.services.host_load import HostLoad
from app.services.events import GLOBAL_TOPIC, EventBus

logger = logging.getLogger(__name__)

ENGINE_ID = "kokoro"  # where the scaler starts
DEFAULT_INTERVAL_S = 3.0
DEFAULT_UP_HOLD_S = 60.0
DEFAULT_UP_MARGIN = 1.5
BASE_COOLDOWN_S = 300.0
MAX_COOLDOWN_S = 1800.0
FLAP_WINDOW_S = 600.0
STABLE_RESET_S = 1800.0
WARMUP_S = 20.0
MEASURE_S = 45.0
MIN_GAIN = 0.10
CEILING_RETRY_S = 1800.0
RATE_FRESH_S = 900.0
HOST_SAMPLE_S = 10.0
HOST_GPU_BUSY = 0.03  # EU4 measured 4-10%; the compositor (Hyprland ~4%) is left out, #332
HOST_QUIET_S = 90.0
# Available RAM to leave for everything else after one more engine, and
# under which the pool gives an engine back (the gap keeps it from
# flapping: one engine freed is about RAM_MARGIN_MB - RAM_LOW_MB).
RAM_MARGIN_MB = 1536.0
RAM_LOW_MB = 768.0


def ram_room(ram_free_mb: float | None, ram_per_engine_mb: float, margin: float = 1.0) -> bool:
    """True when available RAM fits one more engine (x `margin`) and still
    leaves `RAM_MARGIN_MB`; also when RAM is unknown (no limit then)."""
    if ram_free_mb is None or ram_per_engine_mb <= 0:
        return True
    return ram_free_mb - RAM_MARGIN_MB >= ram_per_engine_mb * margin


def ram_fits(running: int, ram_free_mb: float | None, ram_per_engine_mb: float) -> int | None:
    """How many engines fit in RAM in all: the `running` ones (already in
    the available figure) plus as many more as fit above `RAM_MARGIN_MB`.
    None when unknown. Never below 1."""
    if ram_free_mb is None or ram_per_engine_mb <= 0:
        return None
    more = int(max(0.0, ram_free_mb - RAM_MARGIN_MB) // ram_per_engine_mb)
    return max(1, running + more)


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
    up_margin: float = DEFAULT_UP_MARGIN,
    blocked_until: float | None = None,
    ram_free_mb: float | None = None,
    ram_per_engine_mb: float = 0.0,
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
        spare = free_mb is not None and free_mb - reserve_mb >= per_engine_mb * up_margin
        spare = spare and ram_room(ram_free_mb, ram_per_engine_mb, up_margin)
        cooling = blocked_until is not None and now < blocked_until
        if not spare or running != current or cooling:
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
        db: Database,
        bus: EventBus,
        *,
        engine_id: str = ENGINE_ID,
        interval_s: float = DEFAULT_INTERVAL_S,
        up_hold_s: float = DEFAULT_UP_HOLD_S,
        up_margin: float = DEFAULT_UP_MARGIN,
        clock=time.monotonic,
        host_load: HostLoad | None = None,
        available_memory: Callable[[], int | None] | None = None,
    ) -> None:
        self.engines = engines
        self.scheduler = scheduler
        self.db = db
        self.bus = bus
        self.engine_id = engine_id
        self.interval_s = interval_s
        self.up_hold_s = up_hold_s
        self.up_margin = up_margin
        # Cool-down after a pressure scale-down (see the module docstring).
        self._cooldown_s = BASE_COOLDOWN_S
        self._blocked_until: float | None = None
        self._last_up_at: float | None = None
        self._last_pressure_down_at: float | None = None
        self._clock = clock
        self.desired: int | None = None  # None until the first tick: starts at `running`
        self._up_since: float | None = None
        self._limit_setting: int | None = None
        # Fewer than "Engines per book" says, until then (`_fixed_that_fit`).
        self._fixed_max: int | None = None
        self._fixed_max_until = 0.0
        self._fixed_needs_mb: float | None = None  # what the set number held; None: no early try
        self._fixed_room_since: float | None = None
        self._fixed_early_at: float | None = None  # when it was last tried again early
        self._outgrew_seen = engines.outgrew_card
        self._reason = "available"
        self._want = 1
        # Each instance's `vram_used_mb` the first time it was seen loaded:
        # what a fresh engine holds (see `_per_engine_mb`).
        self._fresh_mb: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._last_published: tuple | None = None
        # Other programs on the graphics card (see the module docstring);
        # None = not watched (tests, and anywhere /proc isn't there).
        self._host = host_load if host_load is not None and host_load.available else None
        self._host_next_at = 0.0
        self._host_busy_streak = 0
        self._host_quiet_since: float | None = None
        self._busy_with: str | None = None  # set while the pool is held for it
        # Available RAM in bytes (host_load.available_memory); None = not
        # watched (tests), and the pool is sized by VRAM alone.
        self._available_memory = available_memory
        self._ram_free_mb: float | None = None
        # Throughput per pool size (see the module docstring).
        self._reset_throughput()

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        remove_old_history(get_data_dir())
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

    async def _choose_engine(self) -> str | None:
        """The engine of the book being prepared (`QueueSelector.
        current_book`: the queued book being listened to, else the first
        waiting book that has work left, on a running engine), or None when no book is waiting."""
        if getattr(self.scheduler, "downloads_paused", False):
            return None
        book = await self.scheduler._queue.current_book()
        return book["engine_id"] if book is not None else None

    def _reset_throughput(self) -> None:
        self._rate_at: dict[int, tuple[float, float]] = {}  # size -> (audio s per s, measured at)
        self._measure: tuple[int, float, float | None] | None = None  # (size, start, audio at start)
        self._ceiling: int | None = None
        self._ceiling_until = 0.0

    def _note_throughput(self, running: int, measuring: bool, now: float) -> None:
        """Measures the audio made per second at the running size while it
        holds (`measuring`: a book waiting, applied, no pressure), and sets
        the ceiling when the last engine added didn't pay off."""
        if self._ceiling is not None and now >= self._ceiling_until:
            logger.info("engine pool: trying past %d %s engines again", self._ceiling, self.engine_id)
            self._ceiling = None
            self._rate_at.clear()
        if not measuring:
            self._measure = None
            return
        made = getattr(self.scheduler, "audio_seconds_made", None)
        if made is None:
            return
        if self._measure is None or self._measure[0] != running:
            self._measure = (running, now + WARMUP_S, None)
            return
        size, start, base = self._measure
        if now < start:
            return
        if base is None:
            self._measure = (size, now, made(self.engine_id))
            return
        if now - start < MEASURE_S:
            return
        rate = (made(self.engine_id) - base) / (now - start)
        self._measure = (size, now, made(self.engine_id))  # keep measuring this size
        self._rate_at[size] = (rate, now)
        below = self._rate_at.get(size - 1)
        if below is None or now - below[1] > RATE_FRESH_S or below[0] <= 0:
            return
        if rate < below[0] * (1 + MIN_GAIN):
            self._ceiling = size - 1
            self._ceiling_until = now + CEILING_RETRY_S
            logger.info(
                "engine pool: %d %s engines make %.2f s of audio per s, %d made %.2f: staying at %d",
                size, self.engine_id, rate, size - 1, below[0], size - 1,
            )

    def _watches_output(self) -> bool:
        return hasattr(self.scheduler, "audio_seconds_made")

    def _measured(self, size: int, now: float) -> bool:
        got = self._rate_at.get(size)
        return got is not None and now - got[1] <= RATE_FRESH_S

    def _switch_engine(self, engine_id: str) -> None:
        """Scale `engine_id` from now on: its own running size, fresh
        hold state (the previous engine's
        extras are stopped by the desktop, which sees the new id)."""
        logger.info("engine pool: following %s (was %s)", engine_id, self.engine_id)
        self.engine_id = engine_id
        self.desired = len(self._pool())
        self._up_since = None
        self._fixed_max = None
        self._reset_throughput()
        self._fresh_mb.clear()

    def _vram_held(self, instance: EngineInstance) -> float | None:
        """What this instance holds, once all of it is on the card."""
        cache = instance.cache
        if not cache or not cache.get("loaded") or self.engines._is_cpu_instance(instance):
            return None
        return float(cache["vram_used_mb"]) if cache.get("vram_used_mb") else None

    def _note_fresh(self) -> None:
        pool = self._pool()
        ids = {i.instance_id for i in pool}
        for gone in set(self._fresh_mb) - ids:
            del self._fresh_mb[gone]  # a re-added replica is fresh again
        for i in pool:
            if i.instance_id not in self._fresh_mb and (held := self._vram_held(i)) is not None:
                self._fresh_mb[i.instance_id] = held

    def _per_engine_mb(self) -> float | None:
        """What one more engine would hold (see the module docstring)."""
        pool = self._pool()
        loaded = [held for i in pool if (held := self._vram_held(i)) is not None]
        if loaded:
            fresh = [v for k, v in self._fresh_mb.items() if any(i.instance_id == k for i in pool)]
            return min(min(loaded), max(fresh)) if fresh else min(loaded)
        return float(self.engines._expected_for(pool[0].instance_id)) if pool else None

    def _ram_per_engine_mb(self) -> float:
        """RAM one more engine would hold: the most any loaded engine of
        the pool reports (`ram_private_mb`), else engines.yaml's `ram_mb`
        for the device, else DEFAULT_RAM_MB. One that is on the CPU for now
        says nothing about the next, which goes to the graphics card."""
        all_cpu = self.engines._all_cpu()
        reported = [
            float(i.cache["ram_private_mb"])
            for i in self._pool()
            if i.cache and i.cache.get("loaded") and i.cache.get("ram_private_mb")
            and (all_cpu or not self.engines._is_cpu_instance(i))
        ]
        if reported:
            return max(reported)
        cfg = self.engines.configs[self.engine_id]
        ram = getattr(cfg, "ram_mb", None) or {}
        device = "cpu" if all_cpu else "gpu"
        return float(ram.get(device) or ram.get("gpu") or DEFAULT_RAM_MB)

    def _read_ram(self) -> None:
        if self._available_memory is None:
            self._ram_free_mb = None
            return
        try:
            free = self._available_memory()
        except Exception:
            logger.exception("engine pool: reading available memory failed")
            free = None
        self._ram_free_mb = free / (1024 * 1024) if free is not None else None

    async def _watch_host(self, now: float) -> None:
        """Updates `_busy_with` from a `HOST_SAMPLE_S`-spaced sample."""
        if self._host is None or now < self._host_next_at:
            return
        self._host_next_at = now + HOST_SAMPLE_S
        try:
            load = await asyncio.to_thread(self._host.sample)
        except Exception:
            logger.exception("engine pool: reading other programs' load failed")
            return
        if load is None:
            return
        if load.gpu_share >= HOST_GPU_BUSY:
            self._host_busy_streak += 1
            self._host_quiet_since = None
            if self._busy_with is None and self._host_busy_streak >= 2:
                self._busy_with = load.top or "another program"
                logger.info(
                    "engine pool: %s is using the graphics card (%.0f%%), holding at 1 engine",
                    self._busy_with, load.gpu_share * 100,
                )
            elif self._busy_with is not None and load.top:
                self._busy_with = load.top
            return
        self._host_busy_streak = 0
        if self._busy_with is None:
            return
        if self._host_quiet_since is None:
            self._host_quiet_since = now
        elif now - self._host_quiet_since >= HOST_QUIET_S:
            logger.info("engine pool: the graphics card is free again")
            self._busy_with = None
            self._host_quiet_since = None

    def _eligibility(self) -> tuple[bool, str]:
        eng = self.engines
        if eng._all_cpu():
            return False, "cpu"
        if getattr(self.scheduler, "downloads_paused", False):
            return False, "downloads_paused"
        if not eng._vram_available or eng._vram_last_usage is None:
            return False, "no_vram_info"
        if self._busy_with is not None:
            return False, "busy"
        if held := self._no_extras():
            return False, held
        return True, "available"

    def _no_extras(self) -> str | None:
        """Why this voice may have no extra engines on the graphics card now,
        however many are asked for: they start there at once, not on the CPU as
        the first one does (ADR 56). None when it may."""
        if self.engines.crashed_on_gpu(self.engine_id):
            return "crashed"
        # The first one waits on the CPU for room there. Not while it is on the
        # card: our own engines can fill that, and would stop and start again.
        if self.engines.instance_on_cpu(self.engine_id) and self.engines.books_wait(self.engine_id):
            return "low_vram"
        return None

    async def _read_limit(self) -> int | None:
        cur = await self.db.execute("SELECT parallel_prepare FROM settings WHERE id = 1")
        row = await cur.fetchone()
        return None if row is None else row["parallel_prepare"]

    def _cpu_cap(self) -> int:
        """How many of this engine the CPU can keep busy (`cpu_per_engine`;
        unset: no limit)."""
        per = getattr(self.engines.configs[self.engine_id], "cpu_per_engine", None)
        if not per:
            return MAX_POOL_SIZE
        return max(1, int((os.cpu_count() or 1) // per))

    def _cap(self) -> int:
        if self._limit_setting is not None and not self.engines._all_cpu():
            return min(self._limit_setting, MAX_POOL_SIZE)  # fixed: the user's number, no CPU limit
        return min(self._limit_setting or MAX_POOL_SIZE, MAX_POOL_SIZE, self._cpu_cap())

    async def _count_want(self, cap: int) -> int:
        """`cap` engines while there is a queued book to prepare (they all
        work on it together), else 1: replica 0 alone serves playback."""
        sched = self.scheduler
        listened = await sched._queue.listened_book()
        if listened is not None:
            return cap if listened["engine_id"] == self.engine_id else 1
        docs = await sched._queue.docs_for_engine(self.engine_id)
        for d in docs:
            if not d["background_synthesis"] or sched.is_playing(d["id"]):
                continue
            # A book with only failed parts left has nothing to prepare.
            if await sched._queue.is_stuck(d):
                continue
            return cap
        return 1

    async def tick(self) -> None:
        eng = self.engines
        eng._read_vram()  # refresh the free-VRAM reading
        # Every tick, or a number chosen later would pay for what is long past.
        outgrew, self._outgrew_seen = eng.outgrew_card != self._outgrew_seen, eng.outgrew_card
        target = await self._choose_engine()
        if target is not None and target != self.engine_id:
            self._switch_engine(target)
            outgrew = False  # that was with the other one
        pool = self._pool()
        running = len(pool)
        await self._watch_host(self._clock())
        self._note_fresh()
        self._read_ram()
        started = self.desired is None
        if self.desired is None:
            self.desired = running
        limit = await self._read_limit()
        if limit != self._limit_setting and not started:
            self._fixed_max, outgrew = None, False  # chosen again: try that
        self._limit_setting = limit
        if self._limit_setting is not None and await self._tick_fixed(running, outgrew):
            return
        cap = self._cap()
        eligible, reason = self._eligibility()
        self._want = await self._count_want(cap) if eligible else 1
        usage = eng._vram_last_usage
        free = (usage.total_mb - usage.used_mb) if usage else None
        per_engine = self._per_engine_mb() or 0.0
        waiting = any(eng._vram_wait_reason.get(i.instance_id) for i in pool[1:])
        ram_free = self._ram_free_mb
        ram_per_engine = self._ram_per_engine_mb()
        ram_pressure = eligible and running > 1 and ram_free is not None and ram_free < RAM_LOW_MB
        pressure = eligible and (
            eng.vram_pressure or waiting or (free is not None and free < eng.vram_reserve_mb) or ram_pressure
        )
        now = self._clock()
        if (
            self._last_pressure_down_at is not None
            and now - self._last_pressure_down_at >= STABLE_RESET_S
        ):
            self._cooldown_s = BASE_COOLDOWN_S
            self._last_pressure_down_at = None
        self._note_throughput(running, eligible and self._want > 1 and running == self.desired and not pressure, now)
        want = self._want
        if self._ceiling is not None:
            want = min(want, self._ceiling)
        elif want > self.desired and self._watches_output() and not self._measured(self.desired, now):
            want = self.desired  # grow only from a size whose output is known
        new, self._up_since = next_desired(
            current=self.desired, running=running, want=want, cap=cap,
            eligible=eligible, pressure=bool(pressure), free_mb=free,
            reserve_mb=float(eng.vram_reserve_mb), per_engine_mb=per_engine,
            now=now, up_since=self._up_since, up_hold_s=self.up_hold_s,
            up_margin=self.up_margin, blocked_until=self._blocked_until,
            ram_free_mb=ram_free, ram_per_engine_mb=ram_per_engine,
        )
        if new > self.desired:
            self._last_up_at = now
        elif pressure and new < self.desired:
            # Lost an engine to another app: hold off growing again, longer
            # each time one we just added is the one that gets lost.
            if self._last_up_at is not None and now - self._last_up_at < FLAP_WINDOW_S:
                self._cooldown_s = min(self._cooldown_s * 2, MAX_COOLDOWN_S)
            self._blocked_until = now + self._cooldown_s
            self._last_pressure_down_at = now
            logger.info(
                "engine pool: %s pressure, no growth for %.0f s",
                "RAM" if ram_pressure else "VRAM", self._cooldown_s,
            )
        vram_spare = free is not None and free - eng.vram_reserve_mb >= per_engine
        if eligible and reason == "available" and ram_pressure:
            reason = "low_ram"
        elif (
            eligible and reason == "available" and not pressure and want > new and vram_spare
            and not ram_room(ram_free, ram_per_engine)
        ):
            reason = "low_ram"  # VRAM has room for another engine, RAM hasn't
        elif eligible and reason == "available" and pressure and new <= 1:
            reason = "low_vram"
        elif eligible and cap == 1 and self._limit_setting == 1:
            reason = "limit"
        elif eligible and self._ceiling is not None and self._want > self._ceiling and new >= self._ceiling:
            reason = "saturated"
        self._reason = reason
        if new != self.desired:
            logger.info(
                "engine pool: desired %d -> %d (running %d, free %s MB VRAM, %s MB RAM)",
                self.desired, new, running, free, None if ram_free is None else round(ram_free),
            )
        self.desired = new
        await self.publish()

    async def _tick_fixed(self, running: int, outgrew: bool) -> bool:
        """A fixed "Engines per book" (`parallel_prepare` set): exactly that
        many engines on the book being prepared, started at once. None of
        the automatic rules apply (growth hold, free VRAM and the reserve,
        the throughput ceiling, making room for a game): the user
        chose the number. Fewer when they turn out not to fit while they all
        speak (`_fixed_that_fit`). Still 1 while no book is waiting, while downloads
        are paused, on the CPU, and when extras may not start (`_no_extras`). Returns False on the CPU, where the
        automatic path's own "1 engine" handling applies."""
        if self.engines._all_cpu():
            return False
        n = max(1, min(self._limit_setting or 1, MAX_POOL_SIZE))
        paused = getattr(self.scheduler, "downloads_paused", False)
        held = "downloads_paused" if paused else self._no_extras()
        fit = await self._fixed_that_fit(running, outgrew)
        if not held and fit is not None and fit < n:
            n, held = fit, "low_vram"
            self._want = await self._count_want(n)
        else:
            self._want = 1 if held else await self._count_want(n)
        self._up_since = None
        self._busy_with = None
        new = self._want
        if new != self.desired:
            logger.info("engine pool: fixed size, desired %s -> %d (running %d)", self.desired, new, running)
        self.desired = new
        self._reason = held or "fixed"
        await self.publish()
        return True

    async def _fixed_that_fit(self, running: int, outgrew: bool) -> int | None:
        """How many engines the card holds while they all speak, when that is
        known to be fewer than asked for. Each time they put it over its limit
        together one goes: held at the same number, they stopped and started
        without end. Tried again after `CEILING_RETRY_S`, or once there has been
        room for what they held then for `up_hold_s`: an app that was starting
        looks like their own growth, and can be closed again. That only once
        per `CEILING_RETRY_S`, or one that comes and goes would stop and start
        them."""
        now = self._clock()
        if self._fixed_max is not None and now >= self._fixed_max_until:
            self._fixed_max = None
        if self._fixed_max is not None and self._fixed_needs_mb is not None and not outgrew:
            room = await self.engines.room_for_all_mb()
            if room is None or room < self._fixed_needs_mb + ROOM_MARGIN_MB:
                self._fixed_room_since = None
            elif self._fixed_room_since is None:
                self._fixed_room_since = now
            elif now - self._fixed_room_since >= self.up_hold_s:
                logger.info("engine pool: room for the set number of %s engines again", self.engine_id)
                self._fixed_max, self._fixed_early_at = None, now
        if outgrew and running > 1:
            if self._fixed_max is None:  # else it was for more engines
                early = self._fixed_early_at is None or now - self._fixed_early_at >= CEILING_RETRY_S
                self._fixed_needs_mb = self.engines.outgrew_with_mb if early else None
            self._fixed_room_since = None
            self._fixed_max, self._fixed_max_until = running - 1, now + CEILING_RETRY_S
            logger.info("engine pool: %d %s engines don't fit while they speak", running, self.engine_id)
        return self._fixed_max

    def counts(self, engine_ids: list[str]) -> dict[str, int]:
        """How many processes of each of these engines should run: one, and
        `desired` of the engine that is being grown."""
        desired = self.desired if self.desired is not None else len(self._pool())
        return {i: desired if i == self.engine_id else 1 for i in engine_ids}

    def sockets(self, engine_ids: list[str]) -> dict[str, list[str]]:
        """The unix sockets in each engine's pool, first = replica 0; not
        the engines reached over TCP."""
        pools = {i: [r.uds for r in self.engines._pool(self.engines.configs[i]) if r.uds] for i in engine_ids}
        return {i: socks for i, socks in pools.items() if socks}

    def snapshot(self) -> dict[str, Any]:
        eng = self.engines
        pool = self._pool()
        usage = eng._vram_last_usage
        eligible, _ = self._eligibility()
        per = self._per_engine_mb()
        return {
            "engine_id": self.engine_id,
            "desired": self.desired if self.desired is not None else len(pool),
            "running": len(pool),
            "limit": self._cap(),
            "limit_setting": self._limit_setting,
            "per_engine_mb": round(per) if per else None,
            "vram_free_mb": round(usage.total_mb - usage.used_mb) if usage else None,
            "reserve_mb": eng.vram_reserve_mb,
            "auto_available": eligible,
            "reason": self._reason,
            "busy_with": self._busy_with,
            # Where more engines stopped making more audio (None: not found).
            "ceiling": self._ceiling,
            # RAM (#247): available now, what one more engine holds, and how
            # many engines fit in all (None: not known).
            "ram_free_mb": round(self._ram_free_mb) if self._ram_free_mb is not None else None,
            "ram_per_engine_mb": round(self._ram_per_engine_mb()),
            "ram_fits": ram_fits(len(pool), self._ram_free_mb, self._ram_per_engine_mb()),
            "sockets": [i.uds for i in pool if i.uds],
        }

    async def publish(self, force: bool = False) -> None:
        snap = self.snapshot()
        key = (snap["engine_id"], snap["desired"], snap["running"], snap["limit"], snap["auto_available"], snap["reason"],
               snap["busy_with"], round((snap["per_engine_mb"] or 0) / 100), snap["ram_fits"])
        if not force and key == self._last_published:
            return
        self._last_published = key
        await self.bus.publish(GLOBAL_TOPIC, "engines.pool", snap)


# The files versions before #342 kept in the data dir: the pool sizes that
# held and the VRAM other apps used, one per engine.
OLD_HISTORY_GLOB = "engine_pool_history*.json"


def remove_old_history(data_dir: Path) -> None:
    """Deletes what earlier versions learned about the pool (best effort)."""
    try:
        for f in data_dir.glob(OLD_HISTORY_GLOB):
            f.unlink(missing_ok=True)
            logger.info("engine pool: removed %s (no history is kept any more)", f.name)
    except OSError:
        logger.warning("engine pool: couldn't remove the old pool history", exc_info=True)
