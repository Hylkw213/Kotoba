"""VRAM governor: `app/services/vram.py::VramReader` against a fabricated
sysfs tree, and `EngineManager`'s admission/pressure-shedding policy
against `FakeEngine`s wired into an `httpx.MockTransport` (no real engine
container, no real GPU — a fake `VramReader`-shaped object controls what
the governor "sees" on the card).

Per the GPU-safety rules for this session: nothing here loads a real
engine or triggers real synthesis. `TestVramReader` reads real host sysfs
(read-only, no GPU involvement) to confirm the actual `/sys/class/drm`
layout on this machine parses the way `VramReader` expects.
"""

from __future__ import annotations

import asyncio

import pytest

from app.config import EngineConfig
from app.services.engines import EngineManager, EngineVramWaitError
from app.services.events import EventBus
from app.services.vram import NoVram, NvmlReader, VramReader, VramUsage
from tests.fake_engine import FakeEngine, make_transport


# -- VramReader (real sysfs parsing, fabricated tree) -----------------------


def _write_card(root, name: str, *, used: int, total: int) -> None:
    device = root / name / "device"
    device.mkdir(parents=True)
    (device / "mem_info_vram_used").write_text(str(used))
    (device / "mem_info_vram_total").write_text(str(total))


class _FakeNvml:
    """Stands in for `NvmlReader`: returns `value` and counts calls."""

    def __init__(self, value: tuple[int, int] | None = None) -> None:
        self.value = value
        self.calls = 0

    def read(self):
        self.calls += 1
        return self.value


class TestVramReader:
    def test_reads_used_and_total_in_mb(self, tmp_path):
        _write_card(tmp_path, "card0", used=1024 * 1024 * 1024, total=20 * 1024 * 1024 * 1024)
        reader = VramReader(drm_root=tmp_path)
        usage = reader.read()
        assert usage == VramUsage(used_mb=1024.0, total_mb=20480.0)

    def test_auto_detects_first_card_with_vram_total(self, tmp_path):
        # card0 has no `device/mem_info_vram_total` at all (e.g. an
        # integrated GPU) -- must be skipped in favor of card1.
        (tmp_path / "card0" / "device").mkdir(parents=True)
        _write_card(tmp_path, "card1", used=500, total=2000)
        reader = VramReader(drm_root=tmp_path)
        assert reader.card == "card1"
        assert reader.read() == VramUsage(used_mb=500 / (1024 * 1024), total_mb=2000 / (1024 * 1024))

    def test_the_integrated_gpu_is_not_the_one(self, tmp_path):
        # A Ryzen's own GPU has the same files, and may come first.
        _write_card(tmp_path, "card0", used=119, total=512)
        _write_card(tmp_path, "card1", used=3000, total=20464)
        assert VramReader(drm_root=tmp_path).card == "card1"

    def test_explicit_card_overrides_auto_detect(self, tmp_path):
        _write_card(tmp_path, "card0", used=1, total=1000)
        _write_card(tmp_path, "card5", used=2, total=2000)
        reader = VramReader(card="card5", drm_root=tmp_path)
        assert reader.card == "card5"

    def test_returns_none_when_drm_root_missing(self, tmp_path):
        reader = VramReader(drm_root=tmp_path / "does-not-exist", nvml=_FakeNvml())
        assert reader.read() is None

    def test_returns_none_when_no_card_has_vram_total(self, tmp_path):
        (tmp_path / "card0" / "device").mkdir(parents=True)
        reader = VramReader(drm_root=tmp_path, nvml=_FakeNvml())
        assert reader.read() is None

    def test_falls_back_to_nvidia_when_no_amd_card(self, tmp_path):
        mib = 1024 * 1024
        reader = VramReader(drm_root=tmp_path, nvml=_FakeNvml((3000 * mib, 12000 * mib)))
        assert reader.read() == VramUsage(used_mb=3000.0, total_mb=12000.0)

    def test_amd_card_wins_over_nvidia(self, tmp_path):
        _write_card(tmp_path, "card0", used=1024 * 1024, total=2048 * 1024 * 1024)
        nvml = _FakeNvml((1, 2))
        reader = VramReader(drm_root=tmp_path, nvml=nvml)
        assert reader.read() == VramUsage(used_mb=1.0, total_mb=2048.0)
        assert nvml.calls == 0

    def test_pinned_card_that_is_missing_does_not_fall_back(self, tmp_path):
        nvml = _FakeNvml((1, 2))
        reader = VramReader(card="card3", drm_root=tmp_path, nvml=nvml)
        assert reader.read() is None
        assert nvml.calls == 0

    def test_nvml_without_the_library_is_cleanly_unavailable(self):
        nv = NvmlReader(lib_name="libdefinitely-not-nvml.so.0")
        assert nv.read() is None
        assert nv.read() is None  # and doesn't retry the load

    def test_real_host_sysfs_is_readable_or_cleanly_unavailable(self):
        """Read-only sanity check against the ACTUAL host `/sys/class/drm`
        (no GPU load, no engine involved) — either it parses into a sane
        `VramUsage` (this dev box: a 20GB RX 7900 XT under `card1`) or the
        governor correctly reports unavailable; either is a pass, this
        just guards against an exception escaping `read()`."""
        usage = VramReader().read()
        if usage is not None:
            assert usage.total_mb > 0
            assert usage.used_mb >= 0


def _configs(*engines: FakeEngine, expected_vram_mb: dict[str, int] | None = None) -> list[EngineConfig]:
    expected_vram_mb = expected_vram_mb or {}
    return [
        EngineConfig(
            id=e.engine_id, display_name=e.engine_id, url=e.base_url, coresident=e.coresident,
            expected_vram_mb=expected_vram_mb.get(e.engine_id),
        )
        for e in engines
    ]


class FakeVramReader:
    """Test double for `VramReader` — `read()` returns whatever `usage` is
    currently set to (a plain attribute, mutated mid-test to simulate a
    game starting/stopping), or `None` to simulate the governor being
    disabled (no host sysfs)."""

    def __init__(self, usage: VramUsage | None) -> None:
        self.usage = usage
        self.calls = 0

    def read(self) -> VramUsage | None:
        self.calls += 1
        return self.usage


async def _wait_until(predicate, timeout: float = 2.0, interval: float = 0.01) -> None:
    await asyncio.wait_for(_poll(predicate, interval), timeout=timeout)


async def _poll(predicate, interval: float) -> None:
    while not predicate():
        await asyncio.sleep(interval)


# -- Admission ---------------------------------------------------------------


async def test_admission_refuses_a_load_that_would_exceed_budget():
    """20GB card, 4GB reserve -> 16GB budget. 15GB already used (e.g. by
    games/desktop) + a 3700MB engine would blow the budget, and there's
    nothing loaded to free -- acquire() must raise, never call /load."""
    heavy = FakeEngine("heavy", "http://heavy.test", coresident=False)
    reader = FakeVramReader(VramUsage(used_mb=15000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(heavy, expected_vram_mb={"heavy": 3700}),
        transport=make_transport([heavy]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        with pytest.raises(EngineVramWaitError):
            await mgr.acquire("heavy")
        assert heavy.load_calls == 0
        status = await mgr.get_status("heavy")
        assert status["waiting_for_vram"] is not None
        assert "3700" in status["waiting_for_vram"]
    finally:
        await mgr.stop()


async def test_admission_unloads_idle_lru_engine_first_then_admits():
    """kokoro (coresident, idle, loaded) is using VRAM; loading heavy
    would exceed budget unless kokoro is freed first -- admission must
    unload it (LRU, since it's the only loaded engine) and then proceed."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True, vram_used_mb=1000)
    heavy = FakeEngine("heavy", "http://heavy.test", coresident=False)
    reader = FakeVramReader(VramUsage(used_mb=15500, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(kokoro, heavy, expected_vram_mb={"heavy": 3700}),
        transport=make_transport([kokoro, heavy]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(mgr.configs["kokoro"])  # seed cache so the LRU scan sees it loaded
        # used_mb (15500) + expected heavy (3700) = 19200 > budget
        # (16000) -- kokoro must be unloaded first. Simulate the freed VRAM
        # landing on the next sysfs read the same way a real unload would.
        original_read = reader.read

        def read_with_kokoro_unload_effect():
            if not kokoro.loaded:
                reader.usage = VramUsage(used_mb=11500, total_mb=20000)
            return original_read()

        reader.read = read_with_kokoro_unload_effect  # type: ignore[method-assign]

        await mgr.acquire("heavy")

        assert kokoro.unload_calls == 1
        assert heavy.load_calls == 1
        assert heavy.loaded is True
        status = await mgr.get_status("heavy")
        assert status["waiting_for_vram"] is None
    finally:
        await mgr.stop()


async def test_admission_never_unloads_the_engine_currently_synthesizing():
    """kokoro is mid-synthesize() (tracked via `_inflight_synth`) when
    heavy tries to load -- the LRU scan must skip kokoro even though
    it's the only loaded engine, so admission fails rather than unloading
    an engine actively generating audio."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True, vram_used_mb=1000)
    heavy = FakeEngine("heavy", "http://heavy.test", coresident=False)
    reader = FakeVramReader(VramUsage(used_mb=15500, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(kokoro, heavy, expected_vram_mb={"heavy": 3700}),
        transport=make_transport([kokoro, heavy]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(mgr.configs["kokoro"])
        mgr._inflight_synth["kokoro"] = 1  # simulate an in-flight synth
        with pytest.raises(EngineVramWaitError):
            await mgr.acquire("heavy")
        assert kokoro.unload_calls == 0
        assert heavy.load_calls == 0
    finally:
        await mgr.stop()


async def test_admission_is_a_noop_when_governor_disabled():
    """`VramReader.read()` -> None (no host sysfs) disables the governor
    entirely -- acquire() must never refuse a load over it."""
    heavy = FakeEngine("heavy", "http://heavy.test", coresident=False)
    reader = FakeVramReader(None)
    mgr = EngineManager(
        EventBus(), _configs(heavy), transport=make_transport([heavy]), vram_reader=reader,
    )
    try:
        await mgr.acquire("heavy")
        assert heavy.loaded is True
        status = mgr.vram_status()
        assert status["available"] is False
        assert status["total_mb"] is None
        assert status["budget_mb"] is None
    finally:
        await mgr.stop()


async def test_expected_vram_refined_from_observed_usage_after_load():
    """The static/table `expected_vram_mb` is only ever a starting guess
    -- once an engine actually loads and reports its own `vram_used_mb`,
    the governor should use THAT for future admission math."""
    heavy = FakeEngine("heavy", "http://heavy.test", coresident=False, vram_used_mb=3950.0)
    reader = FakeVramReader(VramUsage(used_mb=1000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(heavy, expected_vram_mb={"heavy": 3700}),
        transport=make_transport([heavy]), vram_reader=reader,
    )
    try:
        assert mgr._expected_for("heavy") == 3700
        await mgr.acquire("heavy")
        assert mgr._expected_for("heavy") == 3950.0
    finally:
        await mgr.stop()


# -- vram_status() / GET /api/gpu shape --------------------------------------


async def test_vram_status_shape_with_governor_available():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True, vram_used_mb=900)
    reader = FakeVramReader(VramUsage(used_mb=5000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(kokoro), transport=make_transport([kokoro]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(mgr.configs["kokoro"])
        # vram_status() only ever reports the LAST reading the governor
        # took -- force one the same way the governor tick/acquire() would.
        mgr._read_vram()
        status = mgr.vram_status()
        assert status == {
            "available": True,
            "total_mb": 20000.0,
            "used_mb": 5000.0,
            "budget_mb": 20000.0 - 4096,
            "reserve_mb": 4096,
            "others_mb": 5000.0 - 900,
            "engines": {"kokoro": 900},
            "pressure": False,
        }
    finally:
        await mgr.stop()


# -- Pressure shedding (background governor tick) ----------------------------


async def test_pressure_shedding_unloads_lru_engine_when_over_budget():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True, vram_used_mb=1000)
    reader = FakeVramReader(VramUsage(used_mb=16500, total_mb=20000))  # over the 15904 budget
    mgr = EngineManager(
        EventBus(), _configs(kokoro), transport=make_transport([kokoro]),
        vram_reader=reader, vram_reserve_mb=4096, vram_governor_interval_s=0.02,
    )
    try:
        await mgr._refresh(mgr.configs["kokoro"])
        # Simulate VRAM actually freeing once kokoro unloads (a real
        # sysfs read would too, once the container's process frees it).
        original_read = reader.read

        def read_with_unload_effect():
            if not kokoro.loaded:
                reader.usage = VramUsage(used_mb=15500, total_mb=20000)
            return original_read()

        reader.read = read_with_unload_effect  # type: ignore[method-assign]

        await mgr.start()
        await _wait_until(lambda: kokoro.unload_calls >= 1)
        assert kokoro.loaded is False
        await asyncio.sleep(0.08)  # a few more governor ticks
        assert mgr.vram_pressure is False  # back under budget -- no pressure needed
    finally:
        await mgr.stop()


async def test_pressure_flag_set_when_others_alone_exceed_budget():
    """Nothing of ours is even loaded, yet `used_total` (all from "other"
    processes -- a game) still exceeds budget -- unloading everything
    can't help; the governor must set `vram_pressure` rather than loop."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)  # not loaded
    reader = FakeVramReader(VramUsage(used_mb=18000, total_mb=20000))  # others alone > 16000 budget
    mgr = EngineManager(
        EventBus(), _configs(kokoro), transport=make_transport([kokoro]),
        vram_reader=reader, vram_reserve_mb=4096, vram_governor_interval_s=0.02,
    )
    try:
        await mgr.start()
        await _wait_until(lambda: mgr.vram_pressure is True)
        assert kokoro.unload_calls == 0  # nothing was ever loaded to unload
    finally:
        await mgr.stop()


async def test_pressure_clears_with_hysteresis_once_headroom_returns():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    reader = FakeVramReader(VramUsage(used_mb=18000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(kokoro, expected_vram_mb={"kokoro": 1000}), transport=make_transport([kokoro]),
        vram_reader=reader, vram_reserve_mb=4096, vram_governor_interval_s=0.02,
    )
    try:
        await mgr.start()
        await _wait_until(lambda: mgr.vram_pressure is True)

        # Still under budget by only a sliver (15900 vs 16000) -- NOT
        # enough headroom for the smallest engine (1000MB) -- must stay
        # in pressure (hysteresis), not flap clear immediately.
        reader.usage = VramUsage(used_mb=15900, total_mb=20000)
        await asyncio.sleep(0.08)
        assert mgr.vram_pressure is True

        # Now genuinely clear -- 14000 + 1000 headroom <= 16000 budget.
        reader.usage = VramUsage(used_mb=14000, total_mb=20000)
        await _wait_until(lambda: mgr.vram_pressure is False)
    finally:
        await mgr.stop()


async def test_governor_disabled_never_sets_pressure():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    reader = FakeVramReader(None)
    mgr = EngineManager(
        EventBus(), _configs(kokoro), transport=make_transport([kokoro]),
        vram_reader=reader, vram_governor_interval_s=0.02,
    )
    try:
        await mgr._refresh(mgr.configs["kokoro"])
        await mgr.start()
        await asyncio.sleep(0.1)
        assert mgr.vram_pressure is False
        assert kokoro.unload_calls == 0
        status = mgr.vram_status()
        assert status["available"] is False
    finally:
        await mgr.stop()


# -- set_vram_reserve_mb (live switch, Settings UI) --------------------------


async def test_set_vram_reserve_mb_changes_the_computed_budget():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    reader = FakeVramReader(VramUsage(used_mb=5000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(kokoro), transport=make_transport([kokoro]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        mgr._read_vram()
        assert mgr._budget_mb() == 20000 - 4096
        mgr.set_vram_reserve_mb(8192)
        assert mgr._budget_mb() == 20000 - 8192
    finally:
        await mgr.stop()


async def test_vram_budget_override_bypasses_total_minus_reserve():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    reader = FakeVramReader(VramUsage(used_mb=5000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(kokoro), transport=make_transport([kokoro]),
        vram_reader=reader, vram_reserve_mb=4096, vram_budget_override_mb=10000,
    )
    try:
        mgr._read_vram()
        assert mgr._budget_mb() == 10000
    finally:
        await mgr.stop()


# -- GET /api/gpu (through the router, no real engine involved) -------------


async def test_get_api_gpu_endpoint_shape(client):
    resp = await client.get("/api/gpu")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {
        "available", "total_mb", "used_mb", "budget_mb", "reserve_mb", "others_mb", "engines", "pressure",
    }
    assert isinstance(body["available"], bool)
    assert isinstance(body["reserve_mb"], int)
    assert isinstance(body["engines"], dict)
    assert isinstance(body["pressure"], bool)


@pytest.mark.parametrize("queue, playing", [(False, False), (True, False), (False, True)])
async def test_api_gpu_tells_of_the_queue_and_of_the_book_that_is_listened_to(client, monkeypatch, queue, playing):
    async def held():
        return queue

    async def playing_waits():
        return playing

    monkeypatch.setattr(client.app.state.scheduler, "held", held)
    monkeypatch.setattr(client.app.state.scheduler, "playing_waits", playing_waits)
    assert (await client.get("/api/gpu")).json()["pressure"] is (queue or playing)


# -- CPU engines are never gated by the governor ------------------------------


async def test_cpu_device_engine_loads_even_with_zero_vram_free():
    cpu = FakeEngine("cpuk", "http://cpuk.test", coresident=False, device="cpu")
    reader = FakeVramReader(VramUsage(used_mb=20000, total_mb=20000))  # 0 MB free
    mgr = EngineManager(
        EventBus(), _configs(cpu, expected_vram_mb={"cpuk": 1200}),
        transport=make_transport([cpu]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(mgr.configs["cpuk"])  # learn the device from /health
        await mgr.acquire("cpuk")
        assert cpu.load_calls == 1
        await mgr._vram_tick()
        assert mgr.vram_pressure is False
    finally:
        await mgr.stop()


async def test_gpu_device_engine_still_waits_with_zero_vram_free():
    gpu = FakeEngine("gpuk", "http://gpuk.test", coresident=False, device="cuda")
    reader = FakeVramReader(VramUsage(used_mb=20000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(gpu, expected_vram_mb={"gpuk": 1200}),
        transport=make_transport([gpu]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._refresh(mgr.configs["gpuk"])
        with pytest.raises(EngineVramWaitError):
            await mgr.acquire("gpuk")
        assert gpu.load_calls == 0
        await mgr._vram_tick()
        assert mgr.vram_pressure is True
    finally:
        await mgr.stop()


async def test_pressure_flip_notifies_listener_once_per_change():
    gpu = FakeEngine("gpuk", "http://gpuk.test", coresident=False, device="cuda")
    reader = FakeVramReader(VramUsage(used_mb=20000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(gpu, expected_vram_mb={"gpuk": 1200}),
        transport=make_transport([gpu]), vram_reader=reader, vram_reserve_mb=4096,
    )
    calls: list[bool] = []

    async def on_change() -> None:
        calls.append(mgr.vram_pressure)

    mgr.on_pressure_change = on_change
    try:
        await mgr._refresh(mgr.configs["gpuk"])
        await mgr._vram_tick()
        await mgr._vram_tick()  # still pressured: no second notification
        assert calls == [True]
        reader.usage = VramUsage(used_mb=1000, total_mb=20000)
        await mgr._vram_tick()
        assert calls == [True, False]
    finally:
        await mgr.stop()


@pytest.mark.parametrize(("used_mb", "room"), [(3000, True), (15000, False)])
async def test_room_for_loading_ahead_never_counts_on_unloading(used_mb, room):
    """16GB budget: a full card is no room, even with an idle engine that
    `acquire()` would unload for it."""
    book = FakeEngine("book", "http://book.test", coresident=True)
    blend = FakeEngine("blend", "http://blend.test", coresident=True)
    reader = FakeVramReader(VramUsage(used_mb=1000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(book, blend, expected_vram_mb={"book": 1200, "blend": 1200}),
        transport=make_transport([book, blend]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr.acquire("book")
        reader.usage = VramUsage(used_mb=used_mb, total_mb=20000)
        assert mgr.has_room_for("blend") is room
        assert blend.load_calls == 0 and (await mgr.get_status("book"))["loaded"]
    finally:
        await mgr.stop()


async def test_an_engine_that_would_replace_another_has_no_room():
    book = FakeEngine("book", "http://book.test", coresident=False)
    blend = FakeEngine("blend", "http://blend.test", coresident=True)
    mgr = EngineManager(
        EventBus(), _configs(book, blend), transport=make_transport([book, blend]),
        vram_reader=FakeVramReader(VramUsage(used_mb=1000, total_mb=20000)),
    )
    try:
        await mgr.acquire("book")
        assert mgr.has_room_for("blend") is False and mgr.has_room_for("book") is True
    finally:
        await mgr.stop()


async def test_on_the_cpu_a_graphics_card_full_of_other_apps_pauses_nothing(monkeypatch):
    engine = FakeEngine("book", "http://book.test", coresident=True)
    for device, kind in (("cpu", NoVram), ("gpu", VramReader)):
        monkeypatch.setenv("KOTOBA_DEVICE", device)
        mgr = EngineManager(EventBus(), _configs(engine), transport=make_transport([engine]))
        assert type(mgr.vram_reader) is kind
        if device == "cpu":
            await mgr._vram_tick()
            assert mgr.vram_pressure is False and mgr.vram_status()["available"] is False
        await mgr.stop()


async def test_what_waits_for_room_is_told_with_the_numbers_it_waits_for():
    """The card is read between two looks of the governor as well: for some
    seconds the banner said to keep less memory free, on numbers with room."""
    voice = FakeEngine("voice", "http://voice.test", coresident=True, vram_used_mb=1000)
    reader = FakeVramReader(VramUsage(used_mb=19000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(voice, expected_vram_mb={"voice": 1000}), transport=make_transport([voice]),
        vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr._vram_tick()
        assert mgr.vram_pressure
        reader.usage = VramUsage(used_mb=1000, total_mb=20000)
        mgr._read_vram()  # the scaler
        said = mgr.vram_status(waits=True)
        assert (said["used_mb"], said["others_mb"]) == (19000, 19000)
        await mgr._vram_tick()
        assert not mgr.vram_pressure
        assert mgr.vram_status(waits=True)["others_mb"] == 1000
        mgr.vram_reader.usage = VramUsage(used_mb=1500, total_mb=20000)
        mgr._read_vram()
        assert mgr.vram_status()["used_mb"] == 1500, "nothing waits: the newest"
    finally:
        await mgr.stop()
