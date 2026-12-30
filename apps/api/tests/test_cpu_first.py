"""The voice after the reader: first on the CPU, then on the graphics card
(ADR 56)."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.config import EngineConfig
from app.services import engines as engines_mod
from app.services.engines import EngineManager, EngineVramWaitError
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


async def test_a_full_card_is_a_full_card_while_the_voice_is_on_the_cpu():
    """Or a game would be slowed down by preparing books on the CPU. Only
    when nothing here can use the card it doesn't matter."""
    voice = _voice()
    mgr = _manager(voice, used_mb=19000)
    cfg = mgr.configs["voice"]
    try:
        for load in (False, True):
            if load:
                await mgr.acquire("voice")
            await mgr.fresh_status("voice")
            await mgr._vram_tick()
            assert mgr.vram_pressure
        voice.slow_move = True
        mgr.vram_reader.usage = VramUsage(used_mb=1000, total_mb=20000)
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        await mgr.fresh_status("voice")
        mgr.vram_reader.usage = VramUsage(used_mb=19000, total_mb=20000)
        await mgr._vram_tick()
        assert mgr.vram_pressure, "on its way"
        voice.end_move(failed=True, final=True)
        await mgr.fresh_status("voice")
        await mgr._vram_tick()
        assert not mgr.vram_pressure
    finally:
        await mgr.stop()


async def test_a_voice_that_starts_on_the_cpu_waits_for_no_memory():
    """Not even when it did: it couldn't start there, and a new process can."""
    voice = _voice()
    voice.fails_on_cpu = True
    mgr = _manager(voice, used_mb=15800)
    try:
        with pytest.raises(EngineVramWaitError):
            await mgr.acquire("voice")
        assert (await mgr.get_status("voice"))["waiting_for_vram"]
        voice.fails_on_cpu = False
        voice.restart()
        await mgr.acquire("voice")
        assert (await mgr.get_status("voice"))["waiting_for_vram"] is None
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


async def test_the_window_hears_whether_the_voice_can_do_without_the_card():
    """By the same rule as the queue: also on its way there, and when it stays
    on the CPU."""
    voice = _voice()
    voice.slow_move = True
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]

    async def says() -> bool:
        await mgr.fresh_status("voice")
        [status] = await mgr.catalog()
        assert status["reads_without_gpu"] == mgr.reads_without_gpu("voice")
        return status["reads_without_gpu"]

    try:
        assert await says()
        await mgr.acquire("voice")
        assert await says()
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert await says()
        voice.end_move(failed=True, final=True)
        assert await says()
        voice.end_move()
        assert not await says()
        voice.set_unreachable(True)
        assert not await says()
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
    voice.slow_move = True
    mgr = _manager(voice)
    try:
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1)
        await _settle()
        voice.restart()
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello again.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 1
        assert mgr.reads_without_gpu("voice")
    finally:
        await mgr.stop()


@pytest.mark.parametrize("final", [False, True])
async def test_a_failed_move_is_not_a_crash_when_the_engine_unloads_later(final):
    """It stayed on the CPU, and unloads by itself after 15 minutes idle."""
    voice = _voice()
    voice.slow_move = True
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        await mgr.fresh_status("voice")
        assert mgr._still_coming_mb("other") == 1000
        voice.end_move(failed=True, final=final)
        await mgr.fresh_status("voice")
        assert not mgr._to_gpu and mgr._still_coming_mb("other") == 0, "its room is free at once"
        tried = mgr._gpu_tried["voice"]
        voice.do_unload()
        await mgr.fresh_status("voice")
        assert mgr._gpu_tried["voice"] == tried
    finally:
        await mgr.stop()


async def test_the_voice_stays_loaded_longer_on_the_cpu_than_on_the_graphics_card():
    voice = _voice()
    mgr = _manager(voice)
    mgr._idle_unload_s, mgr._idle_check_interval_s = 0.05, 0.02
    try:
        await mgr.start()
        await mgr.warm_on_cpu("voice")
        await asyncio.sleep(0.3)
        assert voice.unload_calls == 0, "loaded ahead only once: it has to last until someone presses Play"
        mgr._cpu_idle_unload_s = 0.05
        await _wait_until(lambda: voice.unload_calls == 1)

        mgr._cpu_idle_unload_s = 900.0
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1)
        await mgr.fresh_status("voice")
        await _wait_until(lambda: voice.unload_calls == 2)
    finally:
        await mgr.stop()


async def test_a_voice_model_on_the_cpu_is_not_kept_longer():
    model = FakeEngine("model", "http://model.test", device="cpu", initially_loaded=True)
    mgr = _manager(model)
    mgr.configs["model"].optional = True
    mgr._idle_unload_s, mgr._idle_check_interval_s = 0.05, 0.02
    try:
        await mgr.start()
        await mgr.fresh_status("model")
        await _wait_until(lambda: model.unload_calls == 1)
    finally:
        await mgr.stop()


async def test_the_move_unloads_another_engine_only_when_that_makes_room():
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, initially_loaded=True, vram_used_mb=500)
    # 15904 MB may be used, and the voice needs 1000: 500 from `other` is enough only when 15400 or less is used.
    reader = FakeVramReader(VramUsage(used_mb=15800, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(voice, other, expected_vram_mb={"voice": 1000}), transport=make_transport([voice, other]),
        vram_reader=reader, vram_reserve_mb=4096,
    )
    cfg = mgr.configs["voice"]
    try:
        await mgr.fresh_status("other")
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert (other.unload_calls, voice.gpu_calls) == (0, 0)

        real = reader.read
        reader.usage = VramUsage(used_mb=15300, total_mb=20000)

        def read():
            if not other.loaded:
                reader.usage = VramUsage(used_mb=14800, total_mb=20000)
            return real()

        reader.read = read  # type: ignore[method-assign]
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert (other.unload_calls, voice.gpu_calls) == (1, 1)
    finally:
        await mgr.stop()


async def test_loading_ahead_downloads_nothing(monkeypatch):
    """Whoever opens Kotoba to read didn't ask for 330 MB."""
    monkeypatch.setenv("KOTOBA_DEVICE", "cpu")
    engine = FakeEngine("voice", "http://voice.test", device="cpu", downloaded=False)
    mgr = _manager(engine)
    try:
        assert not await mgr.warm_on_cpu("voice")
        engine.downloaded = None  # an engine that doesn't say
        assert not await mgr.warm_on_cpu("voice")
        assert engine.load_calls == 0
        engine.downloaded = True
        assert await mgr.warm_on_cpu("voice")
        assert engine.load_calls == 1
    finally:
        await mgr.stop()


async def test_the_move_leaves_an_engine_alone_that_was_just_used():
    """Another voice model, between two parts of the book it reads."""
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, vram_used_mb=2000)
    reader = FakeVramReader(VramUsage(used_mb=1000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(voice, other, expected_vram_mb={"voice": 1000}), transport=make_transport([voice, other]),
        vram_reader=reader, vram_reserve_mb=4096,
    )
    cfg = mgr.configs["voice"]
    real = reader.read

    def read():
        reader.usage = VramUsage(used_mb=15800 if other.loaded else 13800, total_mb=20000)
        return real()

    try:
        await mgr.acquire("other")
        await mgr.synthesize("other", "Hello there.", "v1", 1.0)
        await mgr.acquire("voice")
        reader.read = read  # type: ignore[method-assign]
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert (other.unload_calls, voice.gpu_calls) == (0, 0)
        mgr._last_activity["other"] -= engines_mod.IDLE_UNLOAD_S + 1
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert (other.unload_calls, voice.gpu_calls) == (1, 1)
    finally:
        await mgr.stop()


async def test_what_is_on_its_way_to_the_graphics_card_has_its_room_there():
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, vram_used_mb=1000)
    # 15904 MB may be used: there is room for one of the two.
    reader = FakeVramReader(VramUsage(used_mb=14500, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(voice, other, expected_vram_mb={"voice": 1000, "other": 1000}),
        transport=make_transport([voice, other]), vram_reader=reader, vram_reserve_mb=4096,
    )
    cfg = mgr.configs["voice"]
    real = voice.health
    voice.slow_move = True
    try:
        await mgr.acquire("voice")
        assert mgr.has_room_for("other")
        held = 0.0
        voice.health = lambda: {**real(), "vram_used_mb": held}  # type: ignore[method-assign]
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert voice.gpu_calls == 1
        assert not mgr.has_room_for("other")
        with pytest.raises(EngineVramWaitError):
            await mgr.acquire("other")
        assert other.load_calls == 0

        # Half of it is there: the other half is still to come, not all of it.
        held, reader.usage = 500.0, VramUsage(used_mb=14400, total_mb=20000)
        await mgr.acquire("other")
        assert other.load_calls == 1

        voice.health = real  # type: ignore[method-assign]
        voice.end_move()
        await mgr.fresh_status("voice")
        assert not mgr._to_gpu and mgr._still_coming_mb("other") == 0
    finally:
        await mgr.stop()


@pytest.mark.parametrize("trouble", ["timeout", "nonsense"])
async def test_a_slow_answer_during_the_move_is_not_a_crash(trouble):
    """Loading PyTorch can keep it from answering for 10 seconds. It speaks on
    the CPU all the while: it needs no room, and nothing makes room for it."""
    voice = _voice()
    voice.slow_move = True
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    real = voice.health

    def slow():
        if trouble == "timeout":
            raise httpx.ReadTimeout("too slow")
        return {"half": "an answer"}

    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        voice.health = slow  # type: ignore[method-assign]
        mgr.vram_reader.usage = VramUsage(used_mb=19000, total_mb=20000)
        status = await mgr.fresh_status("voice")
        assert (status["availability"], status["device"]) == ("ready", "cpu")
        assert "voice" in mgr._to_gpu and "voice" not in mgr._gpu_tried
        assert mgr.reads_without_gpu("voice") and mgr.has_room_for("voice")
        await mgr.acquire("voice")
        assert voice.load_calls == 1

        voice.health = real  # type: ignore[method-assign]
        voice.end_move()
        assert (await mgr.fresh_status("voice"))["device"] == "cuda"
        assert not mgr._to_gpu and "voice" not in mgr._gpu_tried
        assert mgr._expected_for(cfg.id) == 1200, "what it uses there is known now"
    finally:
        await mgr.stop()


async def test_an_unload_during_the_move_waits_until_it_is_really_unloaded(monkeypatch):
    """It ends its move first. What is loaded next would count on memory that
    isn't free yet."""
    monkeypatch.setattr(engines_mod, "LOAD_POLL_INTERVAL_S", 0.001)
    voice = _voice()
    voice.slow_move = True
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    real_health, real_handle = voice.health, voice.handle
    silent = 0

    def busy():
        nonlocal silent
        silent += 1
        if silent == 3:
            voice.do_unload()
            voice.health = real_health  # type: ignore[method-assign]
        raise httpx.ReadTimeout("too slow")

    def unload_later(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/unload":
            return real_handle(request)
        voice.health = busy  # type: ignore[method-assign]
        return httpx.Response(200, json={})

    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        voice.handle = unload_later  # type: ignore[method-assign]
        await asyncio.wait_for(mgr.unload_instance("voice"), 5)
        assert silent == 3 and not voice.loaded
        assert not mgr._to_gpu and mgr._gpu_tried.get("voice") is None, "not a crash"
    finally:
        await mgr.stop()


async def test_a_closed_connection_during_the_move_is_a_crash():
    voice = _voice()
    mgr = _manager(voice)

    def died():
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    try:
        await mgr.acquire("voice")
        for trouble in (lambda: voice.set_unreachable(True), lambda: setattr(voice, "health", died)):
            mgr._to_gpu["voice"], mgr._went_to_gpu["voice"] = time.monotonic(), "1"
            trouble()
            await mgr.fresh_status("voice")
            assert not mgr._to_gpu and mgr._gpu_tried.pop("voice") > time.monotonic()
            voice.set_unreachable(False)
    finally:
        await mgr.stop()


async def test_after_a_failed_move_it_is_asked_again_but_not_soon(monkeypatch):
    """Out of memory, say: a long queue would keep it on the CPU for hours."""
    monkeypatch.setattr(engines_mod, "GPU_RETRY_S", 0.0)
    voice = _voice()
    voice.slow_move = True
    mgr = _manager(voice)
    try:
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: "voice" in mgr._to_gpu)
        await mgr.synthesize("voice", "On its way.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 1

        voice.end_move(failed=True)
        await mgr.fresh_status("voice")
        await mgr.synthesize("voice", "Too soon.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 1
        wait = mgr._gpu_tried["voice"] - time.monotonic()
        assert engines_mod.GPU_FAILED_RETRY_S - 60 < wait <= engines_mod.GPU_FAILED_RETRY_S
        mgr._gpu_tried["voice"] -= engines_mod.GPU_FAILED_RETRY_S
        await mgr.synthesize("voice", "Later.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 2)
    finally:
        await mgr.stop()


@pytest.mark.parametrize("noticed", ["while it is gone", "when it is back"])
async def test_a_voice_that_dies_on_the_graphics_card_stays_on_the_cpu_for_a_while(monkeypatch, noticed):
    """Or it goes there again after every restart, and dies again."""
    monkeypatch.setattr(engines_mod, "GPU_RETRY_S", 0.0)
    voice = _voice()
    mgr = _manager(voice)
    try:
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1)
        await _settle()
        assert (await mgr.fresh_status("voice"))["device"] == "cuda" and not mgr._to_gpu
        voice.restart()
        if noticed == "while it is gone":
            voice.set_unreachable(True)
            await mgr.fresh_status("voice")
            voice.set_unreachable(False)
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello again.", "v1", 1.0)
        await _settle()
        assert voice.gpu_calls == 1 and mgr.reads_without_gpu("voice")

        mgr._gpu_tried["voice"] -= engines_mod.GPU_CRASH_RETRY_S
        await mgr.synthesize("voice", "Half an hour later.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 2)
    finally:
        await mgr.stop()


@pytest.mark.parametrize("over", ["tcp", "its own unix socket", "the unix socket of all"])
async def test_a_connection_the_engine_closes_is_not_a_crash(monkeypatch, tmp_path, over):
    """uvicorn closes one that is idle for 5 seconds. A request that is sent at
    that moment gets no answer, though the engine is fine. Here it does so
    earlier, and every time."""
    if over != "tcp" and not hasattr(asyncio, "start_unix_server"):
        pytest.skip("no unix sockets")
    voice = _voice()
    dropped = []

    async def serve(reader, writer):
        last = time.monotonic()
        try:
            while head := (await reader.readuntil(b"\r\n\r\n")).decode():
                if time.monotonic() - last > 2.5:
                    dropped.append(1)
                    break
                method, path, _ = head.split(maxsplit=2)
                answer = voice.handle(httpx.Request(method, f"http://voice.test{path}")).content
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: %d\r\n\r\n" % len(answer) + answer)
                await writer.drain()
                last = time.monotonic()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    if over == "tcp":
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        where = {"url": f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"}
    else:
        server = await asyncio.start_unix_server(serve, tmp_path / "e")
        where = {"url": "http://kotoba", "uds_paths": [str(tmp_path / "e")] if over.startswith("its own") else []}
    if over == "the unix socket of all":
        monkeypatch.setenv("ENGINE_UDS", str(tmp_path / "e"))
    cfg = EngineConfig(id="voice", display_name="voice", coresident=True, **where)
    mgr = EngineManager(EventBus(), [cfg], vram_reader=FakeVramReader(None))
    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert (await mgr.fresh_status("voice"))["device"] == "cuda"
        await asyncio.sleep(2.7)
        status = await mgr.fresh_status("voice")
        assert not dropped and status["availability"] == "ready"
        assert not mgr._gpu_crashed_until
    finally:
        await mgr.stop()
        server.close()


@pytest.mark.parametrize("by", ["the api", "itself"])
@pytest.mark.parametrize("moved", [True, False])
async def test_an_unload_on_the_graphics_card_is_not_a_crash(by, moved):
    """Nor is one that waited for the end of the move."""
    voice = _voice()
    voice.slow_move = not moved
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        await mgr.fresh_status("voice")
        if by == "the api":
            await mgr.unload_instance("voice")
        else:
            voice.do_unload()
            await mgr.fresh_status("voice")
        voice.set_unreachable(True)  # once unloaded it can go
        await mgr.fresh_status("voice")
        voice.set_unreachable(False)
        assert not mgr._to_gpu and "voice" not in mgr._gpu_tried
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello again.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 2)
    finally:
        await mgr.stop()


async def test_an_answer_from_before_the_move_does_not_end_it(monkeypatch):
    voice = _voice()
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    real = mgr._fetch_instance_status

    async def slow(instance, cfg):
        status = await real(instance, cfg)
        mgr._to_gpu["voice"] = time.monotonic() + 0.001  # asked meanwhile
        return status

    try:
        await mgr.acquire("voice")
        monkeypatch.setattr(mgr, "_fetch_instance_status", slow)
        await mgr._refresh_instance(mgr._primary(cfg), cfg)
        assert "voice" in mgr._to_gpu and "voice" not in mgr._gpu_tried
    finally:
        await mgr.stop()


async def test_an_engine_that_stays_silent_is_not_on_its_way_for_ever():
    voice = _voice()
    voice.slow_move = True
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]

    def slow():
        raise httpx.ReadTimeout("too slow")

    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        voice.health = slow  # type: ignore[method-assign]
        mgr._to_gpu["voice"] -= engines_mod.GPU_SILENT_S + 1
        assert (await mgr.fresh_status("voice"))["availability"] == "unreachable"
        assert not mgr._to_gpu
    finally:
        await mgr.stop()


@pytest.mark.parametrize(
    "answer, moves",
    [
        (httpx.ReadTimeout("too slow"), True),
        (httpx.RemoteProtocolError("closed"), True),
        (httpx.ConnectError("refused"), False),
        (httpx.ConnectTimeout("not there"), False),
        (httpx.Response(500), False),
    ],
)
async def test_a_move_without_an_answer_is_followed_when_it_may_have_started(answer, moves):
    voice = _voice()
    voice.slow_move = True
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    real = voice.handle

    def handle(request):
        if request.url.path != "/gpu":
            return real(request)
        if moves:
            real(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    voice.handle = handle  # type: ignore[method-assign]
    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        await mgr.fresh_status("voice")
        assert ("voice" in mgr._to_gpu) is moves
        assert mgr._still_coming_mb("other") == (1000 if moves else 0)
        voice.restart()
        await mgr.fresh_status("voice")
        assert ("voice" in mgr._gpu_tried) is moves
    finally:
        await mgr.stop()


async def test_loading_ahead_never_falls_back_to_the_graphics_card(monkeypatch):
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    voice = _voice()
    voice.fails_on_cpu = True
    mgr = _manager(voice)
    try:
        assert not await asyncio.wait_for(mgr.warm_on_cpu("voice"), 5)
        assert (voice.load_calls, voice.loaded) == (1, False)
        assert (await mgr.get_status("voice"))["availability"] == "idle", "nobody asked for it: no error to show"
        assert not await mgr.warm_on_cpu("voice")
        assert voice.load_calls == 1
        await mgr.acquire("voice")
        assert (voice.load_calls, voice.device, voice.loaded) == (2, "cuda", True), "Play still ends in a voice"
    finally:
        await mgr.stop()


async def test_a_voice_that_cannot_start_on_the_cpu_needs_room_on_the_graphics_card():
    voice = _voice()
    voice.fails_on_cpu = True
    mgr = _manager(voice, used_mb=15800)  # under the budget, but not by 1000 MB
    try:
        for _ in range(2):
            with pytest.raises(EngineVramWaitError):
                await asyncio.wait_for(mgr.acquire("voice"), 5)
        assert (voice.load_calls, voice.loaded) == (1, False)
        mgr.vram_reader.usage = VramUsage(used_mb=1000, total_mb=20000)
        await mgr.acquire("voice")
        assert (voice.load_calls, voice.device) == (2, "cuda")
    finally:
        await mgr.stop()


async def test_a_part_made_again_after_a_crash_says_nothing_about_the_cards_speed():
    """The new process made it on the CPU, before anyone asked where it is."""
    voice = _voice()
    mgr = _manager(voice)
    made_on: list[str] = []
    mgr.speed = type("Speed", (), {"record": lambda self, key, *a: made_on.append(key)})()  # type: ignore[assignment]
    synthesize, died = voice.do_synthesize, []

    def dies_once(*args):
        if not died:
            died.append(1)
            voice.restart()
            raise httpx.ReadError("the connection was closed")
        return synthesize(*args)

    try:
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1 and bool(mgr._to_gpu))
        await mgr.fresh_status("voice")
        await mgr.synthesize("voice", "On the card.", "v1", 1.0)
        assert made_on == ["voice:cpu", "voice:gpu"]

        voice.do_synthesize = dies_once  # type: ignore[method-assign]
        await mgr.synthesize("voice", "Made again by the new process.", "v1", 1.0)
        await mgr.synthesize("voice", "And the next, before it is asked.", "v1", 1.0)
        assert voice.device == "cpu" and made_on == ["voice:cpu", "voice:gpu"]

        await mgr.fresh_status("voice")
        await mgr.synthesize("voice", "Known again.", "v1", 1.0)
        assert not made_on[2:], "it isn't loaded, so it doesn't say where it speaks"
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "Known again.", "v1", 1.0)
        assert made_on[2:] == ["voice:cpu"]
    finally:
        await mgr.stop()


async def test_what_a_voice_needs_is_measured_at_rest():
    """While it speaks PyTorch keeps far more: with that number it had no room
    for the next move, and only a move could correct it."""
    voice = _voice()
    mgr = _manager(voice)
    speaking, go_on = asyncio.Event(), asyncio.Event()
    real = voice.handle

    async def handle(request):
        if request.url.path == "/synthesize":
            speaking.set()
            await go_on.wait()
        return real(request)

    voice.slow_move = True
    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(mgr.configs["voice"], mgr._primary(mgr.configs["voice"]))
        await mgr.fresh_status("voice")
        mgr._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        reading = asyncio.create_task(mgr.synthesize("voice", "Hello there.", "v1", 1.0))
        await asyncio.wait_for(speaking.wait(), 5)
        voice.vram_used_mb = 6000
        voice.end_move()
        assert (await mgr.fresh_status("voice"))["device"] == "cuda"
        assert mgr._expected_for("voice") == 1000
        go_on.set()
        await reading

        for used in (1300, 1200):  # it also comes down, without another move
            voice.vram_used_mb = used
            await mgr.fresh_status("voice")
            assert mgr._expected_for("voice") == used
        assert voice.gpu_calls == 1
    finally:
        go_on.set()
        await mgr.stop()


async def test_a_measurement_during_which_it_spoke_does_not_count(monkeypatch):
    voice = _voice()
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    try:
        await mgr.acquire("voice")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        await mgr.fresh_status("voice")
        assert mgr._expected_for("voice") == 1200
        fetch = mgr._fetch_instance_status

        async def spoke_meanwhile(*args):
            voice.vram_used_mb = 6000
            status = await fetch(*args)
            await mgr.synthesize("voice", "Hello there.", "v1", 1.0)
            return status

        monkeypatch.setattr(mgr, "_fetch_instance_status", spoke_meanwhile)
        await mgr.fresh_status("voice")
        assert mgr._expected_for("voice") == 1200
    finally:
        await mgr.stop()


NEARLY_FULL, ROOM = VramUsage(used_mb=15400, total_mb=20000), VramUsage(used_mb=1000, total_mb=20000)


async def test_books_wait_while_the_voice_has_no_room_on_the_graphics_card():
    """500 MB is free: no `vram_pressure`, but too little for the voice."""
    voice = _voice()
    mgr = _manager(voice, used_mb=NEARLY_FULL.used_mb)
    told: list[bool] = []

    async def tell():
        told.append(mgr.books_wait("voice"))

    mgr.on_pressure_change = tell
    try:
        await mgr.fresh_status("voice")
        assert mgr.books_wait("voice"), "also before anything was made with it"
        assert not mgr.vram_pressure and mgr.reads_without_gpu("voice")
        await mgr.acquire("voice")
        await mgr.synthesize("voice", "For who listens.", "v1", 1.0)
        await _settle()
        assert mgr.books_wait("voice") and voice.gpu_calls == 0

        # Nothing is made any more, so only the governor looks. Around the
        # limit nothing changes.
        for used, waits in ((14900, True), (15000, True), (14800, True), (14600, False), (14850, False), (15000, True)):
            mgr.vram_reader.usage = VramUsage(used_mb=used, total_mb=20000)
            await mgr._vram_tick()
            assert mgr.books_wait("voice") is waits, used
            await asyncio.sleep(0)  # it is told
        mgr.vram_reader.usage = ROOM
        await mgr._vram_tick()
        await _settle()
        assert not mgr.books_wait("voice") and told == [True, False, True, False]
        await mgr.synthesize("voice", "The first part of the book.", "v1", 1.0)
        await _wait_until(lambda: voice.gpu_calls == 1)
        await mgr.fresh_status("voice")
        mgr.vram_reader.usage = NEARLY_FULL
        await mgr._vram_tick()
        assert not mgr.books_wait("voice"), "it is on the card"
    finally:
        await mgr.stop()


@pytest.mark.parametrize("budget_left", [0, 50])
async def test_the_wait_ends_on_a_card_the_voice_just_fits_on(budget_left):
    voice = _voice()
    mgr = _manager(voice)
    mgr.vram_reserve_mb = 19000 - budget_left
    mgr.vram_reader.usage = VramUsage(used_mb=500, total_mb=20000)
    try:
        await mgr.fresh_status("voice")
        assert mgr.books_wait("voice")
        mgr.vram_reader.usage = VramUsage(used_mb=0, total_mb=20000)
        await mgr._vram_tick()
        assert not mgr.books_wait("voice")
    finally:
        await mgr.stop()


@pytest.mark.parametrize("why", ["not to be read", "cpu", "too small", "failed", "cannot use it", "died", "moving", "gone"])
async def test_books_do_not_wait_when_the_cpu_is_the_place_of_the_voice(why):
    voice = _voice()
    voice.slow_move = True
    if why == "cpu":
        voice = FakeEngine("voice", "http://voice.test", coresident=True, device="cpu")
    mgr = _manager(voice)
    cfg = mgr.configs["voice"]
    try:
        await mgr.acquire("voice")
        if why == "not to be read":
            mgr.vram_reader.usage = None
        elif why == "too small":
            # As much to keep free as there is: always too much in use.
            mgr.vram_reader.usage = VramUsage(used_mb=300, total_mb=4096)
        elif why == "gone":
            mgr.vram_reader.usage = NEARLY_FULL
            await mgr.fresh_status("voice")
            assert mgr.books_wait("voice")
            voice.set_unreachable(True)
        elif why != "cpu":
            await mgr._move_to_gpu(cfg, mgr._primary(cfg))
            await mgr.fresh_status("voice")
            if why == "died":
                voice.restart()
            elif why != "moving":
                voice.end_move(failed=True, final=why == "cannot use it")
            await mgr.fresh_status("voice")
        if why not in ("not to be read", "too small"):
            mgr.vram_reader.usage = NEARLY_FULL
        if why == "cannot use it":
            voice.do_unload()  # it says `cpu_first` again after that
            voice.gpu_is_final = False
            mgr._gpu_tried.clear()
        await mgr.fresh_status("voice")
        await mgr._vram_tick()
        assert not mgr.books_wait("voice") and not mgr.vram_pressure
        if why in ("failed", "died"):
            mgr._gpu_tried["voice"] -= engines_mod.GPU_CRASH_RETRY_S
            await mgr.fresh_status("voice")
            assert mgr.books_wait("voice"), "it can go there again"
    finally:
        await mgr.stop()


async def test_a_voice_that_never_fits_does_not_wait_for_another_app_either():
    """Another voice model needs the card, so its being full counts."""
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, vram_used_mb=500)
    mgr = EngineManager(
        EventBus(), _configs(voice, other, expected_vram_mb={"voice": 1000, "other": 500}),
        transport=make_transport([voice, other]), vram_reserve_mb=7500,
        vram_reader=FakeVramReader(VramUsage(used_mb=0, total_mb=8192)),
    )
    try:
        await mgr.acquire("other")
        await mgr.fresh_status("voice")
        mgr.vram_reader.usage = VramUsage(used_mb=5000, total_mb=8192)
        mgr._inflight_synth["other"] = 1
        await mgr._vram_tick()
        assert mgr.vram_pressure and mgr.books_wait("other") and not mgr.books_wait("voice")
    finally:
        await mgr.stop()


async def test_books_do_not_wait_for_another_voice_model_of_kotoba():
    """It said "another app", for a minute after every book that model read."""
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, vram_used_mb=14000)
    reader = FakeVramReader(VramUsage(used_mb=1000, total_mb=20000))
    mgr = EngineManager(
        EventBus(), _configs(voice, other, expected_vram_mb={"voice": 1000, "other": 14000}),
        transport=make_transport([voice, other]), vram_reader=reader, vram_reserve_mb=4096,
    )
    try:
        await mgr.acquire("other")
        reader.usage = VramUsage(used_mb=15400, total_mb=20000)
        for reading in (0, 1):
            mgr._inflight_synth["other"] = reading
            await mgr.fresh_status("voice")
            assert not mgr.books_wait("voice")
        await mgr.unload_instance("other")
        reader.usage = NEARLY_FULL
        await mgr.fresh_status("voice")
        assert mgr.books_wait("voice"), "now it is another app"
    finally:
        mgr._inflight_synth.clear()
        await mgr.stop()


def _two(voice: FakeEngine, other: FakeEngine, used_mb: float) -> EngineManager:
    return EngineManager(
        EventBus(), _configs(voice, other, expected_vram_mb={"voice": 1000, "other": 4000}),
        transport=make_transport([voice, other]), vram_reserve_mb=4096,
        vram_reader=FakeVramReader(VramUsage(used_mb=used_mb, total_mb=20000)),
    )


@pytest.mark.parametrize("state", ["unloaded", "loading", "loading, said late", "too busy to answer", "downloading"])
async def test_what_kotobas_own_voices_hold_is_not_another_apps(state, monkeypatch):
    """Whatever their state: PyTorch keeps some memory after an unload."""
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, vram_used_mb=4000)
    mgr = _two(voice, other, 15500)
    real = other.health
    if state != "unloaded":
        other.status = "loading"
    other.vram_left_mb = 0.0 if state in ("loading, said late", "downloading") else 700.0
    if state == "downloading":
        progress = {"stage": "downloading", "pct": 5}
        other.health = lambda: {**real(), "progress": progress}  # type: ignore[method-assign]
    try:
        await mgr.fresh_status("other")
        if state == "too busy to answer":
            def busy():
                raise httpx.ReadTimeout("too slow")

            other.health = busy  # type: ignore[method-assign]
            await mgr.fresh_status("other")
        await mgr.fresh_status("voice")
        await mgr._vram_tick()
        assert mgr.books_wait("voice") is (state == "downloading"), "that one holds nothing: it is another app"
        assert mgr.vram_status()["others_mb"] == 15500 - other.vram_left_mb

        other.set_unreachable(True)  # it is gone, and so is what it held
        await mgr.fresh_status("other")
        await mgr._vram_tick()
        assert mgr.books_wait("voice") and mgr.vram_status()["others_mb"] == 15500
    finally:
        await mgr.stop()


async def test_a_voice_model_that_loads_has_its_room_on_the_card(monkeypatch):
    """Books needn't wait for it, but the voice doesn't go there either: both
    wouldn't fit."""
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, vram_used_mb=4000)
    mgr = _two(voice, other, 11500)
    cfg = mgr.configs["voice"]
    try:
        await mgr.acquire("voice")
        other.status = "loading"
        await mgr.fresh_status("other")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert voice.gpu_calls == 0 and not mgr.books_wait("voice")
        other.status, other.vram_left_mb = "idle", 0.0
        await mgr.fresh_status("other")
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert voice.gpu_calls == 1
    finally:
        await mgr.stop()


async def test_a_hold_does_not_end_because_a_voice_model_begins_to_load(monkeypatch):
    """Or the books start and stop again with every load."""
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    voice = _voice()
    other = FakeEngine("other", "http://other.test", coresident=True, vram_used_mb=4000)
    mgr = _two(voice, other, 15500)
    try:
        await mgr.fresh_status("voice")
        assert mgr.books_wait("voice")
        other.status = "loading"
        await mgr.fresh_status("other")
        await mgr._vram_tick()
        assert mgr.books_wait("voice")
    finally:
        await mgr.stop()


@pytest.mark.parametrize("on_card", [False, True])
async def test_what_a_voice_still_holds_counts_once(on_card):
    """What it needs was measured with that included. 15904 MB may be used."""
    if on_card:
        voice = FakeEngine("voice", "http://voice.test", coresident=True, vram_used_mb=1000)
    else:
        voice = _voice()
    voice.vram_left_mb = 500.0
    mgr = _manager(voice, used_mb=15300)  # of which 14800 of other apps
    cfg = mgr.configs["voice"]
    try:
        await mgr.fresh_status("voice")
        assert not mgr.books_wait("voice")
        assert mgr.has_room_for("voice") and await mgr.worth_trying("voice")
        await mgr.acquire("voice")
        if not on_card:
            await mgr._move_to_gpu(cfg, mgr._primary(cfg))
            assert voice.gpu_calls == 1
    finally:
        await mgr.stop()
