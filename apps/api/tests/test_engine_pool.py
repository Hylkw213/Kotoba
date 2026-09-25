"""`EngineManager` replica pools (M12 Phase 1) — a pool-of-1 engine must
behave byte-for-byte like before pools existed (see `test_engine_manager.py`
/`test_vram.py`, unmodified and still exercising exactly that), and a
multi-replica pool must get: independent per-instance admission/eviction,
same-engine replicas that are never mutually evicted, cross-engine eviction
that still reaches every replica (not just index 0), a `catalog()` merge
that folds N replicas into the one dict `GET /api/engines` has always
returned, and the new pool-aware discovery/acquire/synthesize surface
Phase 2 will build its dispatch on (`list_instances`/`acquire_instance`/
`acquire_any`/`synthesize_instance`/`unload_instance`).

Same `FakeEngine`/`httpx.MockTransport` harness as every other engines.py
test — a "replica" is just another `FakeEngine` at its own URL.
"""

from __future__ import annotations

import asyncio

import pytest

from app.config import EngineConfig
from app.services.engines import EngineManager, EngineVramWaitError
from app.services.events import EventBus
from app.services.vram import VramUsage
from tests.fake_engine import FakeEngine, make_transport
from tests.test_vram import FakeVramReader  # reuse the VRAM-governor test double


def _kokoro_pool_config(
    *engines: FakeEngine, expected_vram_mb: int | None = None, coresident: bool = True
) -> EngineConfig:
    """Builds ONE `EngineConfig` (id="kokoro") whose pool is every engine
    in `engines`, in order — `engines[0]`'s URL is `.url` (replica 0),
    the rest go in `.replica_urls`, mirroring how `engines.yaml` declares
    Kokoro's real pool. `coresident=True` by default (the REAL Kokoro's
    setting) -- pass `coresident=False` for tests specifically exercising
    the pre-emptive "evict every OTHER non-coresident engine" rule, which
    a coresident engine (real Kokoro included) is always exempt from
    regardless of pools; see `test_acquiring_a_different_engine_evicts_
    every_kokoro_replica`, which needs a NON-coresident stand-in to reach
    that code path at all."""
    urls = [e.base_url for e in engines]
    return EngineConfig(
        id="kokoro", display_name="Kokoro", url=urls[0], replica_urls=urls[1:],
        coresident=coresident, expected_vram_mb=expected_vram_mb,
    )


def _other_config(engine: FakeEngine, *, expected_vram_mb: int | None = None) -> EngineConfig:
    return EngineConfig(
        id=engine.engine_id, display_name=engine.engine_id, url=engine.base_url,
        coresident=engine.coresident, expected_vram_mb=expected_vram_mb,
    )


# -- catalog() merge: pool-of-1 identity, and real multi-replica merging ----


async def test_pool_of_one_catalog_entry_matches_a_hand_built_single_instance_dict():
    """The whole premise of Phase 1: an engine with no `replica_urls` at
    all must produce EXACTLY the dict `_fetch_instance_status` itself
    returns, with only `waiting_for_vram` added -- no pool machinery
    visible in the output."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True, vram_used_mb=123.0)
    cfg = _other_config(kokoro)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([kokoro]))
    try:
        [entry] = await mgr.catalog()
        instance = mgr._pool(cfg)[0]
        # Fetch directly (bypassing the pool machinery) to build the
        # "hand-built" comparison dict `catalog()` should match exactly.
        direct = await mgr._fetch_instance_status(instance, cfg)
        assert entry == {**direct, "waiting_for_vram": None}
    finally:
        await mgr.stop()


async def test_multi_replica_catalog_merges_to_one_entry():
    """Three Kokoro replicas: one ready+loaded, one idle (never loaded),
    one unreachable -- `GET /api/engines` must still show ONE "kokoro"
    entry, `availability="ready"` (the best of the three), `loaded=True`/
    `warm=True` (any), and `vram_used_mb` summed over the two REACHABLE
    replicas only."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, vram_used_mb=0.0)  # idle, reachable
    r2 = FakeEngine("kokoro", "http://kokoro-2.test", coresident=True)
    r2.set_unreachable(True)
    cfg = _kokoro_pool_config(r0, r1, r2)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1, r2]))
    try:
        catalog = await mgr.catalog()
        assert len(catalog) == 1  # one merged entry per engine id, not per replica
        entry = catalog[0]
        assert entry["id"] == "kokoro"
        assert entry["availability"] == "ready"
        assert entry["loaded"] is True
        assert entry["warm"] is True
        assert entry["vram_used_mb"] == 1000.0  # r2 (unreachable) contributes nothing
    finally:
        await mgr.stop()


async def test_all_replicas_unreachable_merges_to_unreachable_with_none_fields():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    r0.set_unreachable(True)
    r1.set_unreachable(True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        [entry] = await mgr.catalog()
        assert entry["availability"] == "unreachable"
        assert entry["loaded"] is None
        assert entry["warm"] is None
        assert entry["vram_used_mb"] is None
    finally:
        await mgr.stop()


# -- list_instances() ---------------------------------------------------


async def test_list_instances_reports_each_replica_independently():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True, vram_used_mb=900.0)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        instances = await mgr.list_instances("kokoro")
        assert [i["instance_id"] for i in instances] == ["kokoro", "kokoro#1"]
        assert instances[0]["loaded"] is True
        assert instances[0]["vram_used_mb"] == 900.0
        assert instances[1]["loaded"] is False
    finally:
        await mgr.stop()


async def test_list_instances_for_non_replicated_engine_is_a_single_element_list():
    heavy = FakeEngine("chatterbox", "http://chatterbox.test", coresident=False)
    cfg = _other_config(heavy)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([heavy]))
    try:
        instances = await mgr.list_instances("chatterbox")
        assert [i["instance_id"] for i in instances] == ["chatterbox"]
    finally:
        await mgr.stop()


# -- same-engine coresidency vs. cross-engine eviction -----------------------


async def test_acquire_instance_on_one_replica_does_not_evict_a_loaded_sibling():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        await mgr.acquire_instance("kokoro#1")
        assert r1.loaded is True
        assert r0.unload_calls == 0
        assert r0.loaded is True  # untouched -- same-engine replicas are mutually coresident
    finally:
        await mgr.stop()


async def test_acquiring_a_different_engine_evicts_every_pooled_replica_of_a_noncoresident_engine():
    """The pre-emptive "evict every OTHER non-coresident engine" step in
    `_acquire_instance` has always skipped coresident engines entirely
    (unchanged -- the real Kokoro is coresident, so this exact path never
    fires for it in production; see `test_admission_for_other_engine_
    unloads_lru_replica_first` for how VRAM-admission eviction, the OTHER
    path, does reach a coresident engine's replicas). What's new in Phase 1
    is that this pre-emptive step must reach EVERY replica of a pooled
    engine, not just replica 0 -- exercised here with a non-coresident
    stand-in pool so the pre-emptive path actually triggers."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=False, initially_loaded=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=False, initially_loaded=True)
    heavy = FakeEngine("chatterbox", "http://chatterbox.test", coresident=False)
    kokoro_cfg = _kokoro_pool_config(r0, r1, coresident=False)
    heavy_cfg = _other_config(heavy)
    mgr = EngineManager(EventBus(), [kokoro_cfg, heavy_cfg], transport=make_transport([r0, r1, heavy]))
    try:
        await mgr.acquire("chatterbox")
        assert r0.unload_calls == 1
        assert r0.loaded is False
        assert r1.unload_calls == 1
        assert r1.loaded is False
        assert heavy.loaded is True
    finally:
        await mgr.stop()


async def test_legacy_acquire_only_ever_touches_replica_zero():
    """`acquire("kokoro")`/`synthesize("kokoro", ...)` -- what `Scheduler`
    calls -- must resolve to replica 0 ONLY, leaving every other replica
    untouched. This is the whole Phase-1 compatibility contract."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        await mgr.acquire("kokoro")
        assert r0.load_calls == 1
        assert r1.load_calls == 0
        assert r1.loaded is False

        resp = await mgr.synthesize("kokoro", "hello", "v1", 1.0)
        assert resp.duration_s > 0
        assert r0.synth_calls == [("hello", "v1", 1.0)]
        assert r1.synth_calls == []
    finally:
        await mgr.stop()


# -- acquire_any() ------------------------------------------------------


async def test_acquire_any_prefers_an_already_warm_replica_without_loading():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, initially_loaded=True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        chosen = await mgr.acquire_any("kokoro")
        assert chosen == "kokoro#1"
        assert r0.load_calls == 0  # never touched -- r1 was already warm
    finally:
        await mgr.stop()


async def test_acquire_any_loads_the_first_replica_that_fits_when_none_are_warm():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        chosen = await mgr.acquire_any("kokoro")
        assert chosen == "kokoro"  # replica 0, tried first
        assert r0.load_calls == 1
        assert r1.load_calls == 0
    finally:
        await mgr.stop()


async def test_synthesize_instance_posts_to_the_named_replica_only():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, initially_loaded=True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        resp = await mgr.synthesize_instance("kokoro#1", "hi there", "v1", 1.0)
        assert resp.duration_s > 0
        assert r1.synth_calls == [("hi there", "v1", 1.0)]
        assert r0.synth_calls == []
    finally:
        await mgr.stop()


async def test_unload_instance_leaves_siblings_loaded():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, initially_loaded=True)
    cfg = _kokoro_pool_config(r0, r1)
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([r0, r1]))
    try:
        await mgr.unload_instance("kokoro#1")
        assert r1.loaded is False
        assert r0.loaded is True
    finally:
        await mgr.stop()


# -- VRAM admission/eviction across a pool -----------------------------------


async def test_admitting_a_second_replica_never_evicts_the_first_for_room():
    """Budget only has room for ONE more Kokoro-sized replica; loading a
    second replica of the SAME engine must still go through normal
    cross-engine eviction logic, which never touches this engine's own
    other replicas -- so if nothing ELSE is loaded, admission just refuses
    (there's nothing eligible to evict), it does NOT unload replica 0 to
    make room for replica 1."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    cfg = _kokoro_pool_config(r0, r1, expected_vram_mb=1000)
    reader = FakeVramReader(VramUsage(used_mb=15500, total_mb=20000))  # 16000 budget (4096 reserve)
    mgr = EngineManager(
        EventBus(), [cfg], transport=make_transport([r0, r1]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(cfg)  # seed both instances' caches
        with pytest.raises(EngineVramWaitError):
            await mgr.acquire_instance("kokoro#1")
        assert r0.unload_calls == 0
        assert r0.loaded is True  # replica 0 is never a valid eviction target for its own sibling
        assert r1.loaded is False
    finally:
        await mgr.stop()


async def test_admission_for_other_engine_unloads_lru_replica_first():
    """Two Kokoro replicas loaded, one more recently active than the other
    -- admitting Chatterbox (non-coresident) must unload the OLDER replica
    first (LRU by instance, not by engine), not both at once, if freeing
    just one is enough."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    heavy = FakeEngine("chatterbox", "http://chatterbox.test", coresident=False)
    kokoro_cfg = _kokoro_pool_config(r0, r1, expected_vram_mb=1000)
    heavy_cfg = _other_config(heavy, expected_vram_mb=3700)
    # 20000 total, 4096 reserve -> 15904 budget. 13000 used + 3700 expected
    # = 16700 > budget (needs an eviction); freeing ONE 1000MB replica ->
    # 12000 + 3700 = 15700 <= budget (that alone is enough -- r0 must
    # survive).
    reader = FakeVramReader(VramUsage(used_mb=13000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), [kokoro_cfg, heavy_cfg], transport=make_transport([r0, r1, heavy]),
        vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(kokoro_cfg)
        # r0 acquired (and thus made "more recently active") after r1 --
        # r1 should be the LRU victim.
        mgr.note_activity("kokoro#1")
        await asyncio.sleep(0.01)
        mgr.note_activity("kokoro")

        original_read = reader.read

        def read_with_unload_effect():
            if not r1.loaded:
                reader.usage = VramUsage(used_mb=12000, total_mb=20000)
            return original_read()

        reader.read = read_with_unload_effect  # type: ignore[method-assign]

        await mgr.acquire("chatterbox")

        assert r1.unload_calls == 1
        assert r1.loaded is False
        assert r0.unload_calls == 0
        assert r0.loaded is True  # freeing r1 alone was enough
        assert heavy.loaded is True
    finally:
        await mgr.stop()


async def test_pressure_shedding_frees_one_replica_at_a_time():
    """20000 total, 4096 reserve -> 15904 budget; 16500 used is over
    budget, but freeing exactly ONE 1000MB replica (15500) is enough --
    pressure shedding must stop there rather than also unloading the other,
    still-useful replica, and it must pick the LRU one (r0, which has no
    recorded activity at all -- `_last_activity.get(..., 0.0)` -- so it
    sorts before r1's real, freshly-set timestamp)."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    cfg = _kokoro_pool_config(r0, r1)
    reader = FakeVramReader(VramUsage(used_mb=16500, total_mb=20000))
    mgr = EngineManager(
        EventBus(), [cfg], transport=make_transport([r0, r1]),
        vram_reader=reader, vram_reserve_mb=4096, vram_governor_interval_s=0.02,
    )
    try:
        await mgr._refresh(cfg)
        mgr.note_activity("kokoro#1")  # only r1 gets a real, "recently active" timestamp
        await asyncio.sleep(0.01)

        original_read = reader.read

        def read_with_unload_effect():
            if not r0.loaded:
                reader.usage = VramUsage(used_mb=15500, total_mb=20000)
            return original_read()

        reader.read = read_with_unload_effect  # type: ignore[method-assign]

        await mgr.start()
        await _wait_until(lambda: r0.unload_calls >= 1)
        assert r0.loaded is False
        assert r1.unload_calls == 0
        assert r1.loaded is True  # only the LRU replica was needed
        assert mgr.vram_pressure is False
    finally:
        await mgr.stop()


async def test_admission_never_unloads_an_instance_mid_synthesize():
    """`_inflight_synth` is keyed per INSTANCE -- loaded kokoro#1 is mid-
    synthesize, kokoro#0 is idle-loaded; admission for another engine must
    skip #1 and unload #0 instead, never the busy one."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, initially_loaded=True, vram_used_mb=1000.0)
    heavy = FakeEngine("chatterbox", "http://chatterbox.test", coresident=False)
    kokoro_cfg = _kokoro_pool_config(r0, r1, expected_vram_mb=1000)
    heavy_cfg = _other_config(heavy, expected_vram_mb=3700)
    # See the budget arithmetic comment in
    # test_admission_for_other_engine_unloads_lru_replica_first -- same
    # numbers, same reasoning: freeing exactly one 1000MB replica is (just)
    # enough to admit chatterbox's 3700MB.
    reader = FakeVramReader(VramUsage(used_mb=13000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), [kokoro_cfg, heavy_cfg], transport=make_transport([r0, r1, heavy]),
        vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(kokoro_cfg)
        mgr._inflight_synth["kokoro#1"] = 1  # r1 busy -- never evictable

        original_read = reader.read

        def read_with_unload_effect():
            if not r0.loaded:
                reader.usage = VramUsage(used_mb=12000, total_mb=20000)
            return original_read()

        reader.read = read_with_unload_effect  # type: ignore[method-assign]

        await mgr.acquire("chatterbox")

        assert r0.unload_calls == 1
        assert r1.unload_calls == 0
        assert r1.loaded is True
    finally:
        await mgr.stop()


# -- vram_status()/GET-/api/gpu over a pool ----------------------------------


async def test_vram_status_sums_loaded_replicas_for_one_engine_key():
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True, initially_loaded=True, vram_used_mb=900.0)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True, initially_loaded=True, vram_used_mb=850.0)
    r2 = FakeEngine("kokoro", "http://kokoro-2.test", coresident=True)  # not loaded -- excluded
    cfg = _kokoro_pool_config(r0, r1, r2)
    reader = FakeVramReader(VramUsage(used_mb=5000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), [cfg], transport=make_transport([r0, r1, r2]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(cfg)
        mgr._read_vram()
        status = mgr.vram_status()
        assert status["engines"] == {"kokoro": 1750.0}
    finally:
        await mgr.stop()


async def _wait_until(predicate, interval: float = 0.01) -> None:
    while not predicate():
        await asyncio.sleep(interval)
