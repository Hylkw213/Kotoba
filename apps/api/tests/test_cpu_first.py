"""The voice after the reader: first on the CPU, then on the graphics card
(ADR 56)."""

from __future__ import annotations

import asyncio

from app.services import engines as engines_mod
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.vram import VramUsage
from tests.fake_engine import FakeEngine, make_transport
from tests.test_vram import FakeVramReader, _configs, _wait_until


def _voice(**kw) -> FakeEngine:
    return FakeEngine("voice", "http://voice.test", coresident=True, vram_used_mb=1200, cpu_first=True, **kw)


def _manager(engine: FakeEngine, *, used_mb: float = 1000) -> EngineManager:
    return EngineManager(
        EventBus(), _configs(engine, expected_vram_mb={"voice": 1000}), transport=make_transport([engine]),
        vram_reader=FakeVramReader(VramUsage(used_mb=used_mb, total_mb=20000)), vram_reserve_mb=4096,
    )


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.005)


async def test_loading_ahead_stays_off_the_graphics_card_until_something_is_read():
    voice = _voice()
    mgr = _manager(voice)
    try:
        assert await mgr.warm_on_cpu("voice")
        await _settle()
        assert (voice.load_calls, voice.gpu_calls) == (1, 0)
        assert mgr._expected_for("voice") == 1000, "nothing learned from an engine on the CPU"

        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1)
        await mgr.synthesize("voice", "Hello again.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 1
        assert (await mgr.fresh_status("voice"))["device"] == "cuda"
        assert mgr._expected_for("voice") == 1200, "what it uses there is known now"
    finally:
        await mgr.stop()


async def test_without_room_on_the_graphics_card_it_goes_on_on_the_cpu(monkeypatch):
    voice = _voice()
    mgr = _manager(voice, used_mb=15800)  # under the budget, but not by 1000 MB
    try:
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 0
        assert (await mgr.get_status("voice")).get("waiting_for_vram") is None, "it isn't waiting for anything"

        mgr.vram_reader.usage = VramUsage(used_mb=1000, total_mb=20000)
        await mgr.synthesize("voice", "Too soon to ask again.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 0
        monkeypatch.setattr(engines_mod, "GPU_RETRY_S", 0.0)
        await mgr.synthesize("voice", "Now there is room.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1)
    finally:
        await mgr.stop()


async def test_after_an_unload_it_starts_on_the_cpu_again(monkeypatch):
    monkeypatch.setattr(engines_mod, "GPU_RETRY_S", 0.0)
    voice = _voice()
    mgr = _manager(voice)
    try:
        for n in (1, 2):
            await mgr.acquire("voice")
            await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
            await _wait_until(lambda n=n: voice.gpu_calls == n)
            await mgr.unload_instance("voice")
    finally:
        await mgr.stop()


async def test_an_engine_that_needs_the_graphics_card_is_not_loaded_ahead(monkeypatch):
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    engine = FakeEngine("voice", "http://voice.test", vram_used_mb=1200)
    mgr = _manager(engine)
    try:
        assert not await mgr.warm_on_cpu("voice")
        assert engine.load_calls == 0
    finally:
        await mgr.stop()


async def test_an_engine_that_starts_after_the_window_reads_loading(monkeypatch):
    monkeypatch.setenv("KOTOBA_ENGINE_STARTS_LATER", "1")
    voice = _voice()
    voice.set_unreachable(True)
    mgr = _manager(voice)
    mgr._known = {"voice": {"voices": [{"id": "v1", "name": "Voice One"}]}}
    back = []
    mgr.add_recovery_listener(back.append)
    try:
        [status] = await mgr.catalog()
        assert (status["availability"], status["error"]) == ("loading", None)
        assert [v["id"] for v in status["voices"]] == ["v1"], "the voices it had last time"
        voice.set_unreachable(False)
        assert (await mgr.fresh_status("voice"))["availability"] == "idle"
        assert back == ["voice"], "what waited for it goes on at once"
        # Gone after it answered: that is a real problem.
        voice.set_unreachable(True)
        assert (await mgr.fresh_status("voice"))["availability"] == "unreachable"
    finally:
        await mgr.stop()


async def test_an_engine_that_never_comes_is_said_to_be_missing(monkeypatch):
    monkeypatch.setenv("KOTOBA_ENGINE_STARTS_LATER", "1")
    monkeypatch.setattr(engines_mod, "STARTING_GRACE_S", 0.0)
    voice = _voice()
    voice.set_unreachable(True)
    mgr = _manager(voice)
    try:
        assert (await mgr.get_status("voice"))["availability"] == "unreachable"
    finally:
        await mgr.stop()


async def test_load_cpu_only_with_little_memory_free(client, monkeypatch):
    from app.routers import engines as router

    asked = []

    async def warm(engine_id):
        asked.append(engine_id)

    monkeypatch.setattr(client.app.state.engines, "warm_on_cpu", warm)
    monkeypatch.setattr(router, "available_memory", lambda: 1024**3)
    assert (await client.post("/api/engines/kokoro/load?cpu_only=true")).json() == {"accepted": False}
    monkeypatch.setattr(router, "available_memory", lambda: 8 * 1024**3)
    assert (await client.post("/api/engines/kokoro/load?cpu_only=true")).json() == {"accepted": True}
    await _settle()
    assert asked == ["kokoro"]


async def test_a_voice_asked_for_while_it_starts_is_waited_for(monkeypatch):
    monkeypatch.setenv("KOTOBA_ENGINE_STARTS_LATER", "1")
    voice = _voice()
    voice.set_unreachable(True)
    mgr = _manager(voice, used_mb=19000)  # a full card is no reason to refuse either
    try:
        await mgr.catalog()
        asked = asyncio.create_task(mgr.acquire("voice"))
        await asyncio.sleep(0.05)
        assert not asked.done()
        voice.set_unreachable(False)
        await asyncio.wait_for(asked, 5)
        assert voice.load_calls == 1
    finally:
        await mgr.stop()


async def test_a_voice_that_could_not_reach_the_graphics_card_still_counts_on_the_cpu():
    """The card filled up while it moved there: listening goes on."""
    voice = _voice()
    mgr = _manager(voice)
    try:
        await mgr.warm_on_cpu("voice")
        real = voice.health
        voice.health = lambda: {**real(), "cpu_first": False}  # type: ignore[method-assign]
        await mgr.fresh_status("voice")
        assert mgr.reads_without_gpu("voice")
        voice.on_cpu = False
        await mgr.fresh_status("voice")
        assert not mgr.reads_without_gpu("voice")
    finally:
        await mgr.stop()


async def test_loading_ahead_is_marked_until_someone_asks():
    voice = _voice()
    voice.do_load = lambda: setattr(voice, "status", "loading")  # type: ignore[method-assign]
    mgr = _manager(voice)
    try:
        ahead = asyncio.create_task(mgr.warm_on_cpu("voice"))
        await _settle()
        assert (await mgr.fresh_status("voice"))["ahead"] is True
        asked = asyncio.create_task(mgr.acquire("voice"))
        await _settle()
        assert "ahead" not in await mgr.fresh_status("voice")
        for t in (ahead, asked):
            t.cancel()
        await asyncio.gather(ahead, asked, return_exceptions=True)
    finally:
        await mgr.stop()


async def test_a_voice_that_dies_on_its_way_to_the_graphics_card_stays_on_the_cpu(monkeypatch):
    """A broken driver would take it down after every restart."""
    monkeypatch.setattr(engines_mod, "GPU_RETRY_S", 0.0)
    voice = _voice()
    mgr = _manager(voice)
    real = voice.health
    try:
        await mgr.acquire("voice")
        # Asked, and still loading there.
        voice.health = lambda: {**real(), "device": "cpu", "cpu_first": voice.gpu_calls == 0}  # type: ignore[method-assign]
        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1)
        await _settle()
        voice.health = real  # type: ignore[method-assign]
        voice.do_unload()  # a new process
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello again.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 1
        assert mgr.reads_without_gpu("voice")
    finally:
        await mgr.stop()
