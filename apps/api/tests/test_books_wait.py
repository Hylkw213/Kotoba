"""Who waits for the graphics card: `EngineManager.books_wait` for every state a
voice can be in, with the card free, nearly full and over its limit (ADR 56,
points 5 and 6)."""

from __future__ import annotations

import asyncio

import pytest

from app.services import engines as engines_mod
from app.services.engines import EngineManager, EngineTooBigError, EngineVramWaitError
from app.services.events import EventBus
from app.services.vram import VramUsage
from tests.fake_engine import FakeEngine, make_transport
from tests.test_cpu_first import _settle
from tests.test_vram import FakeVramReader, _configs, _wait_until

# 15904 MB may be used, and the voice needs 1000.
FREE, NEARLY, OVER = 1000.0, 15400.0, 19000.0


@pytest.fixture(autouse=True)
def _installed_for_the_card(monkeypatch):
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")


class Case:
    """A voice that starts on the CPU, unless `card_only`. What other apps use
    is `others`; the card shows what the voice holds on top of that."""

    def __init__(self, *, card_only: bool = False, device: str = "cuda") -> None:
        self.voice = FakeEngine(
            "voice", "http://voice.test", coresident=True, vram_used_mb=1000, device=device, cpu_first=not card_only,
        )
        self.voice.slow_move = True
        self.others = FREE
        self.total = 20000.0
        self.readable = True
        case = self

        class Reader(FakeVramReader):
            def read(self):
                held = case.voice.health()["vram_used_mb"] if not case.voice.unreachable else 0.0
                return VramUsage(used_mb=case.others + held, total_mb=case.total) if case.readable else None

        self.mgr = EngineManager(
            EventBus(), _configs(self.voice, expected_vram_mb={"voice": 1000}), transport=make_transport([self.voice]),
            vram_reader=Reader(None), vram_reserve_mb=4096,
        )

    async def look(self) -> bool:
        await self.mgr.fresh_status("voice")
        await self.mgr._vram_tick()
        await self.mgr.fresh_status("voice")
        await self.mgr._vram_tick()
        return self.mgr.books_wait("voice")

    async def move(self) -> None:
        cfg = self.mgr.configs["voice"]
        await self.mgr.acquire("voice")
        await self.mgr._move_to_gpu(cfg, self.mgr._primary(cfg))
        await self.mgr.fresh_status("voice")
        assert "voice" in self.mgr._to_gpu


async def not_answering() -> Case:
    c = Case()
    await c.look()
    c.voice.set_unreachable(True)
    return c


async def idle() -> Case:
    return Case()


async def loading_on_the_cpu() -> Case:
    c = Case()
    c.voice.status = "loading"
    return c


async def on_the_cpu() -> Case:
    c = Case()
    await c.mgr.acquire("voice")
    return c


async def moving() -> Case:
    c = Case()
    await c.move()
    return c


async def on_the_card() -> Case:
    c = await moving()
    c.voice.end_move()
    return c


async def unloaded_but_holds_memory() -> Case:
    c = await on_the_card()
    await c.mgr.fresh_status("voice")
    await c.mgr.unload_instance("voice")
    c.voice.vram_left_mb = 400.0
    return c


async def cannot_start_on_the_cpu() -> Case:
    c = Case()
    c.voice.fails_on_cpu = True
    c.voice.do_load()
    return c


async def cannot_use_the_card() -> Case:
    c = await moving()
    c.voice.end_move(failed=True, final=True)
    await c.mgr.fresh_status("voice")
    c.mgr._gpu_tried.clear()  # an hour ago
    return c


async def move_failed() -> Case:
    c = await moving()
    c.voice.end_move(failed=True)
    return c


async def move_died() -> Case:
    c = await moving()
    c.voice.restart()
    return c


async def died_on_the_card() -> Case:
    c = await on_the_card()
    await c.mgr.fresh_status("voice")
    c.voice.restart()
    return c


async def died_and_not_back() -> Case:
    c = await died_on_the_card()
    c.voice.set_unreachable(True)
    return c


async def failed_long_ago() -> Case:
    c = await move_failed()
    await c.mgr.fresh_status("voice")
    c.mgr._gpu_tried["voice"] -= engines_mod.GPU_CRASH_RETRY_S
    return c


async def too_big() -> Case:
    c = Case()
    c.mgr._expected_vram_mb["voice"] = 16000.0
    return c


async def no_card() -> Case:
    c = Case()
    c.readable = False
    return c


async def set_to_the_cpu() -> Case:
    return Case(card_only=True, device="cpu")


async def card_only() -> Case:
    return Case(card_only=True)


async def card_only_that_says_cpu_until_loaded() -> Case:
    """And doesn't know whether PyTorch can use the card: loading it tells."""
    return Case(card_only=True, device="cpu")


async def card_only_that_knows_it_can_use_it() -> Case:
    c = Case(card_only=True, device="cpu")
    c.voice.gpu_usable = True
    return c


async def card_only_that_knows_it_cannot() -> Case:
    c = Case(card_only=True, device="cpu")
    c.voice.gpu_usable = False
    return c


async def card_only_loading() -> Case:
    c = Case(card_only=True)
    c.voice.status = "loading"
    c.voice.vram_left_mb = 300.0
    return c


async def card_only_loaded() -> Case:
    c = Case(card_only=True)
    await c.mgr.acquire("voice")
    return c


async def card_only_holds_memory() -> Case:
    c = Case(card_only=True)
    c.voice.vram_left_mb = 400.0
    return c


async def card_only_too_big() -> Case:
    c = Case(card_only=True)
    c.mgr.configs["voice"].expected_vram_mb = 16000
    c.mgr._expected_vram_mb["voice"] = 16000.0
    return c


async def card_only_that_once_held_too_much() -> Case:
    """Its number says that it fits, so that is tried again."""
    c = Case(card_only=True)
    c.mgr._expected_vram_mb["voice"] = 16000.0
    return c


async def card_only_ended_on_the_cpu() -> Case:
    c = Case(card_only=True, device="cpu")
    await c.mgr.acquire("voice")
    return c


async def unloaded(make) -> Case:
    c = await make()
    await c.mgr.fresh_status("voice")
    await c.mgr.unload_instance("voice")
    return c


async def in_a_new_process(make) -> Case:
    c = await make()
    await c.mgr.fresh_status("voice")
    c.voice.restart()
    return c


NO, WAIT = False, True
TABLE = [
    # state of the voice                                       free  nearly over
    (not_answering, None,                                      (NO, NO, WAIT)),
    (idle, None,                                               (NO, WAIT, WAIT)),
    (loading_on_the_cpu, None,                                 (NO, WAIT, WAIT)),
    (on_the_cpu, None,                                         (NO, WAIT, WAIT)),
    (moving, None,                                             (NO, NO, WAIT)),
    (on_the_card, None,                                        (NO, WAIT, WAIT)),  # nearly full: unloaded for the others
    (unloaded_but_holds_memory, None,                          (NO, WAIT, WAIT)),
    (cannot_start_on_the_cpu, None,                            (NO, NO, WAIT)),
    (cannot_use_the_card, None,                                (NO, NO, NO)),
    (cannot_use_the_card, unloaded,                            (NO, NO, NO)),
    (cannot_use_the_card, in_a_new_process,                    (NO, NO, NO)),
    (move_failed, None,                                        (NO, NO, NO)),
    (move_failed, unloaded,                                    (NO, NO, NO)),
    (move_failed, in_a_new_process,                            (NO, NO, NO)),
    (move_died, None,                                          (NO, NO, NO)),
    (move_died, unloaded,                                      (NO, NO, NO)),
    (died_on_the_card, None,                                   (NO, NO, NO)),
    (died_on_the_card, unloaded,                               (NO, NO, NO)),
    (died_and_not_back, None,                                  (NO, NO, NO)),
    (failed_long_ago, None,                                    (NO, WAIT, WAIT)),
    (too_big, None,                                            (NO, NO, NO)),
    (no_card, None,                                            (NO, NO, NO)),
    (set_to_the_cpu, None,                                     (NO, NO, NO)),
    (card_only, None,                                          (NO, NO, WAIT)),
    (card_only_that_says_cpu_until_loaded, None,               (NO, NO, NO)),
    (card_only_that_knows_it_can_use_it, None,                 (NO, NO, WAIT)),
    (card_only_that_knows_it_cannot, None,                     (NO, NO, NO)),
    (card_only_loading, None,                                  (NO, NO, WAIT)),
    (card_only_loaded, None,                                   (NO, NO, WAIT)),
    (card_only_holds_memory, None,                             (NO, NO, WAIT)),
    (card_only_too_big, None,                                  (NO, NO, NO)),  # says so instead
    (card_only_that_once_held_too_much, None,                  (NO, NO, WAIT)),
    (card_only_ended_on_the_cpu, None,                         (NO, NO, NO)),
    (card_only_ended_on_the_cpu, unloaded,                     (NO, NO, NO)),
]


@pytest.mark.parametrize("card", ["free", "nearly full", "over its limit"])
@pytest.mark.parametrize(
    "make, after, waits", TABLE, ids=[f"{m.__name__}{'-' + a.__name__ if a else ''}" for m, a, _ in TABLE]
)
async def test_every_state_of_a_voice(monkeypatch, make, after, waits, card):
    c = await (after(make) if after else make())
    if make is set_to_the_cpu:
        monkeypatch.setenv("KOTOBA_DEVICE", "cpu")
    try:
        column = ["free", "nearly full", "over its limit"].index(card)
        c.others = (FREE, NEARLY, OVER)[column]
        assert await c.look() is waits[column]
        if c.voice.on_cpu and not c.voice.unreachable:
            assert c.mgr.reads_without_gpu("voice"), "who listens doesn't wait"
        # Whatever it waited for: that ends by itself, without a part being made.
        c.others = 0.0
        assert not await c.look()
    finally:
        await c.mgr.stop()


async def test_a_voice_that_got_to_the_card_can_use_it():
    """What it said before doesn't count any more."""
    c = await cannot_use_the_card()
    try:
        await c.look()
        c.voice.do_unload()
        await c.move()
        c.voice.end_move()
        await c.look()
        await c.mgr.unload_instance("voice")
        c.others = OVER
        assert await c.look()
    finally:
        await c.mgr.stop()


async def test_another_amount_to_keep_free_counts_at_once():
    c = await idle()
    try:
        c.others = OVER
        assert await c.look()
        c.mgr.set_vram_reserve_mb(19500)  # now it can never fit
        assert not c.mgr.books_wait("voice")
        c.mgr.set_vram_reserve_mb(4096)
        assert await c.look()
        c.others = 18000.0
        assert await c.look()
        c.mgr.set_vram_reserve_mb(0)
        assert not await c.look()
    finally:
        await c.mgr.stop()


async def test_a_voice_that_never_fits_but_starts_on_the_cpu_goes_on_while_it_restarts():
    """An export asked just then said the voice is too big for the card."""
    c = await not_answering()
    try:
        c.mgr.set_vram_reserve_mb(19500)
        c.others = OVER
        assert not await c.look()
    finally:
        await c.mgr.stop()


async def test_a_voice_on_the_card_that_no_longer_fits_is_not_refused():
    """The governor unloads it, and it goes on on the CPU."""
    c = await on_the_card()
    try:
        await c.look()
        c.mgr.set_vram_reserve_mb(19500)
        c.mgr.vram_pressure = True  # not looked at again yet
        assert c.mgr.books_wait("voice")
        c.mgr.check_fits("voice")
        assert not await c.look()
    finally:
        await c.mgr.stop()


async def test_a_voice_only_for_the_card_that_never_fits_is_refused():
    c = await card_only_too_big()
    try:
        c.others = OVER
        assert not await c.look(), "waiting won't help"
        with pytest.raises(EngineTooBigError):
            c.mgr.check_fits("voice")
        with pytest.raises(EngineTooBigError):
            await c.mgr.acquire("voice")
    finally:
        await c.mgr.stop()


async def test_a_voice_that_never_fits_does_not_unload_the_others():
    c = await card_only_too_big()
    other = FakeEngine("other", "http://other.test", vram_used_mb=1000)
    c.mgr = EngineManager(
        EventBus(), _configs(c.voice, other, expected_vram_mb={"voice": 16000, "other": 1000}),
        transport=make_transport([c.voice, other]), vram_reader=FakeVramReader(VramUsage(used_mb=2000, total_mb=20000)),
        vram_reserve_mb=4096,
    )
    try:
        await c.mgr.acquire("other")
        with pytest.raises(EngineTooBigError):
            await c.mgr.acquire("voice")
        assert other.loaded
    finally:
        await c.mgr.stop()


async def test_a_voice_only_for_the_card_that_once_held_too_much_is_loaded_again():
    """Only loading it corrects what was seen."""
    c = await card_only_that_once_held_too_much()
    try:
        await c.look()
        await c.mgr.acquire("voice")
        assert c.voice.loaded
        assert c.mgr._expected_vram_mb["voice"] == 1000
    finally:
        await c.mgr.stop()


async def _with_a_voice_model() -> tuple[Case, FakeEngine]:
    """The voice on the CPU, next to a voice model on the card that was asked
    what it holds a moment ago, and grew since."""
    c = Case()
    model = FakeEngine("model", "http://model.test", coresident=True, vram_used_mb=500)
    c.mgr = EngineManager(
        EventBus(), _configs(c.voice, model, expected_vram_mb={"voice": 1000, "model": 500}),
        transport=make_transport([c.voice, model]), vram_reserve_mb=4096,
    )

    class Reader(FakeVramReader):
        def read(self):
            return VramUsage(used_mb=c.others + model.health()["vram_used_mb"], total_mb=c.total)

    c.mgr.vram_reader = Reader(None)
    await c.mgr.acquire("model")
    await c.mgr.acquire("voice")
    await c.mgr._vram_tick()
    assert not c.mgr.books_wait("voice")
    model.vram_used_mb = 14500
    return c, model


async def test_what_a_voice_model_just_took_is_not_another_apps():
    """The engines are only asked every 10 seconds, the card every 3."""
    c, model = await _with_a_voice_model()
    told = []

    async def tell():
        told.append(1)

    c.mgr.on_pressure_change = tell
    try:
        for _ in range(3):
            await c.mgr._vram_tick()
            await _settle()
            assert not c.mgr.books_wait("voice")
        assert not told
        c.others, model.vram_used_mb = 15000.0, 500  # now it is another app
        await c.mgr.fresh_status("model")
        await c.mgr._vram_tick()
        await _settle()
        assert "voice" in c.mgr._no_room
    finally:
        await c.mgr.stop()


async def test_a_voice_model_that_does_not_answer_holds_up_nothing(monkeypatch):
    c, model = await _with_a_voice_model()
    monkeypatch.setattr(engines_mod, "ROOM_ASK_S", 0.2)
    asked, fetch = [], c.mgr._fetch_instance_status

    async def slow(instance, cfg):
        if cfg.id == "model":
            asked.append(1)
            await asyncio.sleep(30)
        return await fetch(instance, cfg)

    monkeypatch.setattr(c.mgr, "_fetch_instance_status", slow)
    c.others, model.vram_used_mb = 15000.0, 500
    try:
        async with asyncio.timeout(0.15):
            await c.mgr._vram_tick()
            await c.mgr._vram_tick()
            await c.mgr.fresh_status("voice")
        await _wait_until(lambda: "voice" in c.mgr._no_room, 3)
        assert len(asked) == 1, "not again at every look"
        assert (c.mgr.get_cached("model") or {})["loaded"], "only slow, not gone"
    finally:
        await c.mgr.stop()


@pytest.mark.parametrize(
    "gpu_only, usable, needs_room",
    [(True, None, True), (True, True, True), (True, False, False),
     (False, None, False), (False, True, True), (False, False, False)],
)
async def test_a_voice_for_the_card_needs_room_there_before_its_first_load(gpu_only, usable, needs_room):
    """Before that it says "cpu", like one that turns out to run there. One that
    can't use the card must not wait for it."""
    c = Case(card_only=True, device="cpu")
    c.mgr.configs["voice"].gpu_only = gpu_only
    c.voice.gpu_usable = usable
    c.others = NEARLY
    try:
        await c.mgr.fresh_status("voice")
        assert c.mgr.has_room_for("voice") is not needs_room
        assert await c.mgr.worth_trying("voice") is not needs_room
        if needs_room:
            with pytest.raises(EngineVramWaitError):
                await c.mgr.acquire("voice")
            assert c.voice.load_calls == 0
            c.others = FREE
            assert c.mgr.has_room_for("voice") and await c.mgr.worth_trying("voice")
        await c.mgr.acquire("voice")
        assert c.voice.load_calls == 1
    finally:
        await c.mgr.stop()


@pytest.mark.parametrize("own, others, needs_room", [
    (None, [True], True), (None, [False], False), (None, [None], False), (None, [True, False], False),
    (False, [True], False), (True, [False], True),
])
async def test_engines_tell_each_other_whether_the_card_can_be_used(own, others, needs_room):
    """They all have the same PyTorch. What an engine says itself counts first."""
    voice = FakeEngine("voice", "http://voice.test", coresident=True, vram_used_mb=1000, device="cpu", gpu_usable=own)
    rest = [
        FakeEngine(f"other{n}", f"http://other{n}.test", coresident=True, gpu_usable=u) for n, u in enumerate(others)
    ]
    mgr = EngineManager(
        EventBus(), _configs(voice, *rest, expected_vram_mb={"voice": 1000}), transport=make_transport([voice, *rest]),
        vram_reader=FakeVramReader(VramUsage(used_mb=OVER, total_mb=20000.0)), vram_reserve_mb=4096,
    )
    try:
        for e in (voice, *rest):
            await mgr.fresh_status(e.engine_id)
        for e in rest:  # it stopped, which changes nothing about the card
            e.set_unreachable(True)
            await mgr.fresh_status(e.engine_id)
        await mgr._vram_tick()
        assert mgr.books_wait("voice") is needs_room
        assert mgr.has_room_for("voice") is not needs_room
    finally:
        await mgr.stop()


async def test_a_voice_that_only_runs_on_the_card_never_waits_without_one(monkeypatch):
    monkeypatch.setenv("KOTOBA_DEVICE", "cpu")
    c = Case(card_only=True, device="cpu")
    c.mgr.configs["voice"].gpu_only = True
    c.others = OVER
    try:
        await c.mgr.fresh_status("voice")
        assert c.mgr.has_room_for("voice") and await c.mgr.worth_trying("voice")
        await c.mgr.acquire("voice")
    finally:
        await c.mgr.stop()


# -- what Kotoba's own voice takes while it speaks ---------------------------

BUDGET = 20000.0 - 4096


def _speaks(c: Case, voice: FakeEngine | None = None, mb: float = 2400.0) -> None:
    """More than at rest. How much is made up."""
    voice = voice or c.voice
    voice.vram_used_mb = mb
    c.mgr._inflight_synth[voice.engine_id] = 1


def _rests(c: Case) -> None:
    c.voice.vram_used_mb = 1000.0
    c.mgr._inflight_synth["voice"] = 0


async def _voice_at_rest_on_the_card(room: float) -> Case:
    """`room`: what other apps leave under the limit."""
    c = await on_the_card()
    await c.mgr.fresh_status("voice")
    c.others = BUDGET - room
    return c


def _count_changes(c: Case) -> list[bool]:
    changes: list[bool] = []

    async def changed() -> None:  # also told when only who listens can go on
        if c.mgr.vram_pressure is not (changes[-1] if changes else False):
            changes.append(c.mgr.vram_pressure)

    c.mgr.on_pressure_change = changed
    return changes


@pytest.mark.parametrize("room", [1100, 1500, 2000])
async def test_books_do_not_wait_for_what_their_own_voice_takes_while_it_speaks(room):
    c = await _voice_at_rest_on_the_card(room)
    changes = _count_changes(c)
    try:
        for _ in range(4):
            _speaks(c)
            await c.mgr._vram_tick()
            assert not c.mgr.books_wait("voice")
            _rests(c)
            await c.mgr._vram_tick()
        assert not changes and c.voice.unload_calls == 0
    finally:
        await c.mgr.stop()


@pytest.mark.parametrize("room", [900, -3000])
async def test_an_app_that_fills_the_card_stops_books_while_the_voice_speaks(room):
    """With 900 MB the voice doesn't fit at rest either."""
    c = await _voice_at_rest_on_the_card(1500)
    try:
        _speaks(c)
        await c.mgr._vram_tick()
        assert not c.mgr.books_wait("voice")
        c.others = BUDGET - room
        await c.mgr._vram_tick()
        assert c.mgr.books_wait("voice") and c.voice.unload_calls == 0
        _rests(c)
        await c.mgr._vram_tick()
        assert c.voice.unload_calls == 1, "as soon as it is idle"
        await c.mgr._vram_tick()
        assert c.mgr.books_wait("voice")
        c.others = FREE
        await c.mgr._vram_tick()
        assert not c.mgr.books_wait("voice")
    finally:
        await c.mgr.stop()


async def test_books_go_on_with_the_voice_that_is_still_on_the_card():
    """Not only when a second one would fit next to it. And an app around the
    limit doesn't stop and start them."""
    c = await _voice_at_rest_on_the_card(900)
    changes = _count_changes(c)
    try:
        _speaks(c)
        await c.mgr._vram_tick()
        assert changes == [True]
        _rests(c)
        for room in (1010, 1200, 1050, 1240):
            c.others = BUDGET - room
            await c.mgr._vram_tick()
        assert changes == [True], "too close to the limit"
        c.others = BUDGET - 1300
        await c.mgr._vram_tick()
        assert changes == [True, False] and c.voice.unload_calls == 0
        for room in (1050, 1300, 1010, 1240):
            c.others = BUDGET - room
            _speaks(c)
            await c.mgr._vram_tick()
            _rests(c)
            await c.mgr._vram_tick()
        assert changes == [True, False]
    finally:
        await c.mgr.stop()


async def test_two_voices_that_speak_at_once_are_not_both_let_over_the_limit():
    voices = [
        FakeEngine(i, f"http://{i}.test", coresident=True, vram_used_mb=1000, initially_loaded=True) for i in ("one", "two")
    ]

    class Reader(FakeVramReader):
        def read(self):  # both fit, at rest
            return VramUsage(used_mb=BUDGET - 2100 + sum(v.vram_used_mb for v in voices), total_mb=20000.0)

    mgr = EngineManager(
        EventBus(), _configs(*voices, expected_vram_mb={"one": 1000, "two": 1000}), transport=make_transport(voices),
        vram_reader=Reader(None), vram_reserve_mb=4096,
    )
    try:
        for v in voices:
            await mgr.fresh_status(v.engine_id)
            mgr._inflight_synth[v.engine_id] = 1
        voices[0].vram_used_mb = 2400.0
        await mgr._vram_tick()
        assert not mgr.vram_pressure, "one of them"
        voices[1].vram_used_mb = 2400.0
        await mgr._vram_tick()
        assert mgr.vram_pressure
    finally:
        await mgr.stop()


async def test_a_voice_that_is_slow_to_say_what_it_holds_keeps_nobody_waiting(monkeypatch):
    """What is known of it is from before it spoke: books wait, to be safe."""
    monkeypatch.setattr(engines_mod, "ROOM_ASK_S", 0.2)
    c = await _voice_at_rest_on_the_card(1500)

    async def slow(*_args):
        assert not c.mgr._lock.locked()
        await asyncio.sleep(30)

    monkeypatch.setattr(c.mgr, "_fetch_instance_status", slow)
    try:
        _speaks(c)
        async with asyncio.timeout(1):
            await c.mgr._vram_tick()
        assert c.mgr.books_wait("voice")
        _rests(c)
        await c.mgr._vram_tick()
        assert not c.mgr.books_wait("voice"), "and go on once it is quiet"
    finally:
        await c.mgr.stop()


async def test_who_listens_goes_on_once_the_card_is_under_its_limit():
    """Another app took a bit more for one look, just while the voice spoke, and
    left too little for books to begin again: who listened got nothing more."""
    c = Case(card_only=True)
    told: list[bool] = []

    async def tell():
        told.append(c.mgr.listener_goes_on("voice"))

    async def look(*, speaks: bool) -> tuple[bool, bool]:
        c.mgr._inflight_synth["voice"] = int(speaks)
        c.voice.vram_used_mb = 2400 if speaks else 1000
        await c.mgr._vram_tick()
        return c.mgr.books_wait("voice"), c.mgr.listener_goes_on("voice")

    try:
        c.others = 14804.0  # 1100 MB for the voice, which needs 1000
        await c.mgr.acquire("voice")
        assert not (await look(speaks=True))[0]
        c.others += 200
        assert await look(speaks=True) == (True, False)
        c.others -= 200
        c.mgr.on_pressure_change = tell
        assert await look(speaks=False) == (True, True)
        assert told == [True], "the banner hears it"
        # What the voice takes while it speaks doesn't stop it again.
        assert await look(speaks=True) == (True, True)
        # Another app does, also while it already waited.
        c.others += 200
        assert await look(speaks=True) == (True, False)
        assert told == [True, False]
        await look(speaks=False)
        assert not c.voice.loaded, "over the limit at rest: unloaded for the others"
        assert await look(speaks=False) == (True, False)
        c.others = FREE
        assert not (await look(speaks=False))[0]
    finally:
        await c.mgr.stop()
