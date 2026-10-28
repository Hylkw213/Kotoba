"""`EngineManager.acquire`: unload-before-load ordering and the coresident
exemption (Kokoro-like engines never get unloaded by another engine's
acquire), against `FakeEngine`s wired into an `httpx.MockTransport` — no
real engine container involved. Also `unload_all`/`set_gpu_mode`/the
`gpu_mode="balanced"` idle-unload watchdog (M-GPU-sharing).
"""

from __future__ import annotations

import asyncio

from app.config import EngineConfig
from app.services.engines import EngineManager
from app.services.events import EventBus
from tests.fake_engine import FakeEngine, make_transport


def _configs(*engines: FakeEngine) -> list[EngineConfig]:
    return [
        EngineConfig(id=e.engine_id, display_name=e.engine_id, url=e.base_url, coresident=e.coresident)
        for e in engines
    ]


async def test_acquire_unloads_other_noncoresident_engines_but_spares_coresident():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    heavy1 = FakeEngine("heavy1", "http://heavy1.test", coresident=False, initially_loaded=True)
    heavy2 = FakeEngine("heavy2", "http://heavy2.test", coresident=False)

    mgr = EngineManager(EventBus(), _configs(kokoro, heavy1, heavy2), transport=make_transport([kokoro, heavy1, heavy2]))
    try:
        await mgr.acquire("heavy2")

        assert heavy1.unload_calls == 1
        assert heavy1.loaded is False
        assert kokoro.unload_calls == 0
        assert kokoro.loaded is True  # coresident: never unloaded by another engine's acquire
        assert heavy2.load_calls == 1
        assert heavy2.loaded is True
        assert heavy2.warm is True
    finally:
        await mgr.stop()


async def test_acquire_is_a_noop_when_target_already_warm():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    kokoro.load_calls = 0  # `initially_loaded` itself calls `do_load()`; reset before the real check
    mgr = EngineManager(EventBus(), _configs(kokoro), transport=make_transport([kokoro]))
    try:
        await mgr.acquire("kokoro")
        assert kokoro.load_calls == 0  # already warm: no /load round-trip needed
    finally:
        await mgr.stop()


async def test_acquire_switching_between_two_noncoresident_engines_unloads_the_other_each_time():
    a = FakeEngine("engine-a", "http://a.test", coresident=False)
    b = FakeEngine("engine-b", "http://b.test", coresident=False)
    mgr = EngineManager(EventBus(), _configs(a, b), transport=make_transport([a, b]))
    try:
        await mgr.acquire("engine-a")
        assert a.loaded is True and b.loaded is False

        await mgr.acquire("engine-b")
        assert b.loaded is True
        assert a.loaded is False
        assert a.unload_calls == 1
    finally:
        await mgr.stop()


async def test_synthesize_returns_parsed_response():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = EngineManager(EventBus(), _configs(kokoro), transport=make_transport([kokoro]))
    try:
        resp = await mgr.synthesize("kokoro", "Hello world", "v1", 1.0)
        assert resp.sample_rate == 24000
        assert resp.duration_s > 0
        assert resp.words is not None
        assert kokoro.synth_calls == [("Hello world", "v1", 1.0)]
    finally:
        await mgr.stop()


async def test_unload_all_unloads_every_loaded_engine_including_coresident():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    heavy = FakeEngine("heavy", "http://heavy.test", coresident=False, initially_loaded=True)
    idle = FakeEngine("idle", "http://idle.test", coresident=False)  # never loaded
    mgr = EngineManager(EventBus(), _configs(kokoro, heavy, idle), transport=make_transport([kokoro, heavy, idle]))
    try:
        await mgr.unload_all()
        assert kokoro.loaded is False
        assert kokoro.unload_calls == 1  # coresident is NOT exempt from unload_all
        assert heavy.loaded is False
        assert heavy.unload_calls == 1
        assert idle.unload_calls == 0  # was never loaded -- nothing to unload
    finally:
        await mgr.stop()


async def test_set_gpu_mode_paused_unloads_immediately():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = EngineManager(EventBus(), _configs(kokoro), transport=make_transport([kokoro]))
    try:
        assert mgr.gpu_mode == "balanced"  # the default
        await mgr.set_gpu_mode("paused")
        assert mgr.gpu_mode == "paused"
        assert kokoro.loaded is False
        assert kokoro.unload_calls == 1
    finally:
        await mgr.stop()


async def test_set_gpu_mode_normalises_legacy_and_unknown_values():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    mgr = EngineManager(EventBus(), _configs(kokoro), transport=make_transport([kokoro]))
    try:
        await mgr.set_gpu_mode("paused")
        await mgr.set_gpu_mode("shared")
        assert mgr.gpu_mode == "balanced"
        await mgr.set_gpu_mode("paused")
        await mgr.set_gpu_mode("nonsense")
        assert mgr.gpu_mode == "balanced"
    finally:
        await mgr.stop()


async def test_set_gpu_mode_balanced_does_not_unload_by_itself():
    """Switching to "balanced" doesn't immediately unload anything -- only the
    idle watchdog (tested below) does, after the idle window elapses."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = EngineManager(EventBus(), _configs(kokoro), transport=make_transport([kokoro]))
    try:
        await mgr.set_gpu_mode("balanced")
        assert kokoro.unload_calls == 0
        assert kokoro.loaded is True
    finally:
        await mgr.stop()


async def test_balanced_mode_idle_watchdog_unloads_coresident_engine_after_window():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = EngineManager(
        EventBus(),
        _configs(kokoro),
        transport=make_transport([kokoro]),
        balanced_idle_unload_s=0.05,
        balanced_idle_check_interval_s=0.02,
    )
    try:
        await mgr.start()
        await mgr._refresh(mgr.configs["kokoro"])  # seed the cache so the watchdog sees `loaded=True`
        await mgr.set_gpu_mode("balanced")
        await asyncio.wait_for(_wait_until(lambda: kokoro.unload_calls >= 1), timeout=2.0)
        assert kokoro.loaded is False
    finally:
        await mgr.stop()


async def test_balanced_mode_idle_watchdog_does_not_fire_in_full_mode():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = EngineManager(
        EventBus(),
        _configs(kokoro),
        transport=make_transport([kokoro]),
        balanced_idle_unload_s=0.05,
        balanced_idle_check_interval_s=0.02,
    )
    try:
        await mgr.start()
        await mgr._refresh(mgr.configs["kokoro"])
        await mgr.set_gpu_mode("full")
        await asyncio.sleep(0.3)
        assert kokoro.unload_calls == 0
        assert kokoro.loaded is True
    finally:
        await mgr.stop()


async def test_note_activity_resets_balanced_idle_clock():
    """A fresh `synthesize()` call resets the idle clock -- the engine must
    NOT be unloaded while it's still within the window of its last
    activity, even if that activity happened after `set_gpu_mode`."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = EngineManager(
        EventBus(),
        _configs(kokoro),
        transport=make_transport([kokoro]),
        balanced_idle_unload_s=0.2,
        balanced_idle_check_interval_s=0.02,
    )
    try:
        await mgr.start()
        await mgr._refresh(mgr.configs["kokoro"])
        await mgr.set_gpu_mode("balanced")
        await asyncio.sleep(0.1)
        await mgr.synthesize("kokoro", "hi", "v1", 1.0)  # resets the clock
        await asyncio.sleep(0.15)  # 0.25s since set_gpu_mode, but only 0.15s since synth
        assert kokoro.unload_calls == 0
        assert kokoro.loaded is True
    finally:
        await mgr.stop()


async def _wait_until(predicate, interval: float = 0.01) -> None:
    while not predicate():
        await asyncio.sleep(interval)
