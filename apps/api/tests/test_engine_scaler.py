"""Automatic engine pool size: `next_desired` math (hysteresis, pressure,
caps), `EngineScaler.tick` wiring, runtime pool membership
(`EngineManager.set_pool_sockets` + `Scheduler.sync_pool`) and the
`/api/engines/pool` endpoints."""

from __future__ import annotations

import asyncio

import pytest

from app.config import EngineConfig
from app.db import open_db
from app.services import engines as engines_mod
from app.services.engine_scaler import CEILING_RETRY_S, EngineScaler, next_desired
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import Scheduler
from app.services.vram import VramUsage
from tests.fake_engine import FakeEngine, make_transport
from tests.test_scheduler import _wait_until, insert_doc, make_chunk, write_doc_files
from tests.test_vram import FakeVramReader
from tests.dbwrite import write

KW = dict(eligible=True, pressure=False, free_mb=10_000.0, reserve_mb=4096.0, per_engine_mb=1600.0, up_hold_s=20.0)


def step(current, running, want, cap=24, now=0.0, up_since=None, **over):
    return next_desired(current=current, running=running, want=want, cap=cap, now=now, up_since=up_since, **{**KW, **over})


# -- pure math ---------------------------------------------------------------


def test_scale_up_waits_for_the_hold_then_one_engine_at_a_time():
    d, since = step(1, 1, want=5, now=100.0)
    assert (d, since) == (1, 100.0)  # spare VRAM seen, timer starts
    d, since = step(1, 1, want=5, now=110.0, up_since=since)
    assert (d, since) == (1, 100.0)  # not long enough yet
    d, since = step(1, 1, want=5, now=121.0, up_since=since)
    assert (d, since) == (2, 121.0)  # +1, hold restarts
    d, since = step(2, 2, want=5, now=125.0, up_since=since)
    assert d == 2  # next one only after another hold


def test_scale_up_timer_resets_when_vram_is_not_spare_or_change_pending():
    assert step(1, 1, want=3, now=50.0, up_since=10.0, free_mb=5000.0) == (1, None)  # < reserve + per_engine
    assert step(2, 1, want=3, now=50.0, up_since=10.0) == (2, None)  # desktop still spawning


def test_scale_up_needs_headroom_for_a_working_engine_not_just_an_idle_one():
    # spare 1904 MB: fits one idle engine (1600) but not 1.5x that
    assert step(1, 1, want=3, now=50.0, free_mb=6000.0) == (1, None)
    assert step(1, 1, want=3, now=50.0, free_mb=6000.0, up_margin=1.0) == (1, 50.0)


def test_no_growth_during_cool_down():
    assert step(1, 1, want=3, now=50.0, up_since=10.0, blocked_until=100.0) == (1, None)
    assert step(1, 1, want=3, now=100.0, blocked_until=100.0) == (1, 100.0)  # over: timer starts


def test_pressure_scales_down_one_per_tick_but_never_below_one():
    assert step(4, 4, want=4, pressure=True, free_mb=100.0) == (3, None)
    assert step(3, 4, want=4, pressure=True) == (2, None)  # from the lower of desired/running
    assert step(1, 1, want=4, pressure=True) == (1, None)


def test_demand_drop_goes_straight_to_want_and_never_below_one():
    assert step(6, 6, want=2) == (2, None)
    assert step(3, 3, want=0) == (1, None)


def test_not_eligible_is_one_and_limit_clamps():
    assert step(5, 5, want=5, eligible=False) == (1, None)
    assert step(1, 1, want=50, cap=2, now=0.0, up_since=-100.0) == (2, 0.0)
    assert step(30, 30, want=50, cap=99)[0] == 24  # hard cap
    assert step(4, 4, want=9, cap=3)[0] == 3  # limit lowered live


# -- tick wiring --------------------------------------------------------------


class FakeSched:
    downloads_paused = False

    def __init__(self, queued=0, playing=False, stuck=0):
        self.queued, self.playing, self.stuck = queued, playing, stuck
        self._queue = self

    async def docs_for_engine(self, engine_id):
        return [{"id": f"d{i}", "background_synthesis": 1} for i in range(self.queued)]

    async def is_stuck(self, doc):
        # the last `stuck` queued books have only failed parts left
        return int(doc["id"][1:]) >= self.queued - self.stuck

    def is_playing(self, doc_id):
        return False

    def playing_doc_id(self):
        return "p" if self.playing else None

    async def front_book(self):
        return None

    async def current_book(self):
        return None  # these docs aren't in the db: the scaler stays on Kokoro


async def _scaler(
    tmp_path, *, queued, usage, device="cuda", playing=False, limit=None, sockets=1, host_load=None,
    available_memory=None, ram_mb=None,
):
    db = await open_db(tmp_path / "s.sqlite")
    if limit is not None:
        await write(db, "UPDATE settings SET parallel_prepare = ?", (limit,))
    eng = FakeEngine("kokoro", "http://kotoba", coresident=True, device=device, vram_used_mb=1600)
    cfg = EngineConfig(
        id="kokoro", display_name="K", url="http://kotoba", replica_urls=["http://kotoba"] * (sockets - 1),
        uds_paths=[f"/r/engine{'' if i == 0 else '-%d' % (i + 1)}.sock" for i in range(sockets)],
        ram_mb=ram_mb or {},
    )
    mgr = EngineManager(EventBus(), [cfg], transport=make_transport([eng]), vram_reader=FakeVramReader(usage))
    mgr.vram_reserve_mb = 4096
    clock = {"t": 0.0}
    scaler = EngineScaler(
        mgr, FakeSched(queued, playing), db, mgr.bus, up_hold_s=20.0, clock=lambda: clock["t"], host_load=host_load,
        available_memory=available_memory,
    )
    return db, mgr, scaler, clock


async def test_tick_grows_one_engine_per_hold_then_pressure_gives_it_back(tmp_path):
    reader_usage = VramUsage(used_mb=2000, total_mb=16000)
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=6, usage=reader_usage)
    try:
        await scaler.tick()
        assert scaler.desired == 1 and scaler.snapshot()["auto_available"]
        clock["t"] = 25.0
        await scaler.tick()
        assert scaler.desired == 2  # api's pool is still 1: no further growth until applied
        clock["t"] = 60.0
        await scaler.tick()
        assert scaler.desired == 2
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])  # desktop applied it
        clock["t"] = 61.0
        await scaler.tick()
        clock["t"] = 90.0
        await scaler.tick()
        assert scaler.desired == 3
        # a game takes the VRAM: free (1000) < reserve (4096)
        mgr.vram_reader.usage = VramUsage(used_mb=15000, total_mb=16000)
        await scaler.tick()
        assert scaler.desired == 2
        await scaler.tick()
        assert scaler.desired == 1
        await scaler.tick()
        assert scaler.desired == 1 and scaler.snapshot()["reason"] == "low_vram"
    finally:
        await scaler.stop()
        await mgr.stop()
        await db.close()


async def test_tick_does_not_flap_after_losing_an_engine_to_pressure(tmp_path):
    """+1, the new engine pushes free VRAM under the reserve, -1: the pool
    must not grow again 20 s later. It waits out a cool-down, and a second
    flap doubles it."""
    from app.services import engine_scaler as es

    db, mgr, scaler, clock = await _scaler(tmp_path, queued=6, usage=VramUsage(2000, 16000))
    try:
        await scaler.tick()
        clock["t"] = 25.0
        await scaler.tick()
        assert scaler.desired == 2
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        mgr.vram_reader.usage = VramUsage(used_mb=13000, total_mb=16000)  # 3000 free < 4096 reserve
        clock["t"] = 30.0
        await scaler.tick()
        assert scaler.desired == 1
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock"])
        mgr.vram_reader.usage = VramUsage(used_mb=2000, total_mb=16000)  # room again
        for t in (60.0, 100.0, 200.0):
            clock["t"] = t
            await scaler.tick()
            assert scaler.desired == 1  # cooling down, not flapping back up
        assert scaler._cooldown_s == es.BASE_COOLDOWN_S * 2  # added then lost within the flap window
        clock["t"] = 30.0 + scaler._cooldown_s + 1
        await scaler.tick()  # cool-down over: the hold timer starts
        clock["t"] += 21.0
        await scaler.tick()
        assert scaler.desired == 2
    finally:
        await scaler.stop()
        await mgr.stop()
        await db.close()


async def test_tick_limit_setting_clamps_and_applies_live(tmp_path):
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=6, usage=VramUsage(2000, 16000), sockets=4, limit=2)
    try:
        await scaler.tick()
        assert scaler.desired == 2 and scaler.snapshot()["limit"] == 2
        await write(db, "UPDATE settings SET parallel_prepare = NULL")
        await scaler.tick()
        assert scaler.snapshot()["limit"] == 24
    finally:
        await scaler.stop()
        await mgr.stop()
        await db.close()


async def test_tick_one_queued_book_wants_every_engine_and_playing_alone_wants_one(tmp_path):
    """One book at a time, all engines on it (ADR 36): a single queued book
    wants the whole engines-per-book limit; only playing wants one."""
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=1, usage=VramUsage(2000, 16000), sockets=3, limit=3)
    try:
        await scaler.tick()
        assert scaler._want == 3 and scaler.desired == 3
    finally:
        await mgr.stop()
        await db.close()

    db, mgr, scaler, clock = await _scaler(tmp_path, queued=0, usage=VramUsage(2000, 16000), sockets=3, playing=True)
    try:
        await scaler.tick()
        assert scaler._want == 1 and scaler.desired == 1
    finally:
        await mgr.stop()
        await db.close()


async def test_tick_never_scales_on_cpu_or_without_vram(tmp_path):

    db, mgr, scaler, _ = await _scaler(tmp_path, queued=5, usage=None, sockets=3)
    try:
        await scaler.tick()
        snap = scaler.snapshot()
        assert scaler.desired == 1 and not snap["auto_available"] and snap["reason"] == "no_vram_info"
    finally:
        await mgr.stop()
        await db.close()

    db, mgr, scaler, _ = await _scaler(tmp_path, queued=5, usage=VramUsage(2000, 16000), sockets=3, device="cpu")
    try:
        for inst in mgr._pool(mgr.configs["kokoro"]):
            inst.cache = {"device": "cpu"}
        await scaler.tick()
        assert scaler.desired == 1 and scaler.snapshot()["reason"] == "cpu"
    finally:
        await mgr.stop()
        await db.close()


async def test_downloads_paused_gives_one(tmp_path):
    db, mgr, scaler, _ = await _scaler(tmp_path, queued=5, usage=VramUsage(2000, 16000), sockets=3)
    try:
        scaler.scheduler.downloads_paused = True
        scaler.desired = 3
        await scaler.tick()
        assert scaler.desired == 1 and scaler.snapshot()["reason"] == "downloads_paused"
    finally:
        await mgr.stop()
        await db.close()


# -- runtime pool membership ------------------------------------------------------


async def _pool_sched(tmp_path):
    db = await open_db(tmp_path / "p.sqlite")
    eng = FakeEngine("kokoro", "http://kotoba", coresident=True)
    cfg = EngineConfig(id="kokoro", display_name="K", url="http://kotoba", uds_paths=["/r/engine.sock"])
    bus = EventBus()
    mgr = EngineManager(bus, [cfg], transport=make_transport([eng]))
    sched = Scheduler(db, bus, mgr)
    return db, mgr, sched, eng, cfg


async def test_set_pool_sockets_adds_and_removes_and_keeps_instance_zero(tmp_path):
    db, mgr, sched, eng, cfg = await _pool_sched(tmp_path)
    try:
        added, removed = await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock", "/r/engine-3.sock"])
        assert [i.instance_id for i in added] == ["kokoro#1", "kokoro#2"] and removed == []
        added, removed = await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-3.sock"])
        assert [i.instance_id for i in removed] == ["kokoro#1"] and added == []
        pool = mgr._pool(cfg)
        assert [(i.instance_id, i.uds) for i in pool] == [("kokoro", "/r/engine.sock"), ("kokoro#2", "/r/engine-3.sock")]
        added, _ = await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-3.sock", "/r/engine-4.sock"])
        assert [i.instance_id for i in added] == ["kokoro#1"]  # lowest free index
        for bad in (["/r/engine-2.sock"], [], ["/r/engine.sock", "/r/engine.sock"]):
            with pytest.raises(ValueError):
                await mgr.set_pool_sockets("kokoro", bad)
        with pytest.raises(ValueError):
            await mgr.set_pool_sockets("kokoro", ["/r/engine.sock"] + [f"/r/e{i}.sock" for i in range(24)])
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_an_extra_removed_while_it_is_asked_leaves_nothing_to_the_next(tmp_path, monkeypatch):
    """The next one gets the same number, and can hold something else."""
    db, mgr, sched, eng, cfg = await _pool_sched(tmp_path)
    asked, answer = asyncio.Event(), asyncio.Event()
    fetch = mgr._fetch_instance_status

    async def slow(instance, cfg):
        status = await fetch(instance, cfg)
        asked.set()
        await answer.wait()
        return {**status, "warm": True, "loaded": True, "device": "cuda", "vram_used_mb": 700.0}

    monkeypatch.setattr(mgr, "_http", lambda inst: mgr._client)
    monkeypatch.setattr(mgr, "_fetch_instance_status", slow)
    try:
        (extra,), _ = await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        expected = mgr._expected_for("kokoro#1")
        asking = asyncio.create_task(mgr._refresh_instance_and_remerge(extra, cfg))
        await asked.wait()
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock"])
        answer.set()
        await asking
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        assert mgr._expected_for("kokoro#1") == expected != 700
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_sync_pool_starts_loops_that_claim_books_and_removal_releases_them(tmp_path, data_dir, monkeypatch):
    from app.services import scheduler as scheduler_mod

    # One chunk per instance, so doc-a's two chunks must land on two of them.
    monkeypatch.setattr(scheduler_mod, "ENGINE_CONCURRENCY", {"kokoro": 1})
    for n in ("a", "b"):
        write_doc_files(f"doc-{n}", [make_chunk(i, block_id=n, text="Hello there friend") for i in range(2)])
    db, mgr, sched, eng, cfg = await _pool_sched(tmp_path)
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)
        gate = asyncio.Event()  # keeps every chunk "in flight" so the claims stay put

        async def stuck(*a, **k):
            await gate.wait()

        mgr.synthesize_instance = stuck
        await sched.start()
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock", "/r/engine-3.sock"])
        await sched.sync_pool("kokoro", [])
        assert set(sched._background_tasks) == {"kokoro#1", "kokoro#2"}
        # One book at a time (ADR 36): both of doc-a's chunks go out, to two
        # different instances, and doc-b waits its turn.
        def in_flight():
            return {iid: {k[:2] for k in r} for iid, r in sched._reserved.items() if r}

        assert await _wait_until(lambda: sum(len(v) for v in in_flight().values()) == 2)
        flights = in_flight()
        assert len(flights) == 2 and all(len(v) == 1 for v in flights.values())
        assert {k[0] for v in flights.values() for k in v} == {"doc-a"}
        assert "doc-b" not in sched._claimed_docs

        _, removed = await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        await sched.sync_pool("kokoro", [i.instance_id for i in removed])
        assert set(sched._background_tasks) == {"kokoro#1"}
        assert all("kokoro#2" not in owners for owners in sched._claimed_docs.values())
        assert "kokoro#2" in sched._retired_instances
        # the retired instance's chunk goes back to pending and a live
        # instance picks it up
        assert await _wait_until(lambda: sum(len(v) for v in in_flight().values()) == 2)
        assert "kokoro#2" not in in_flight()
        cur = await db.execute("SELECT COUNT(*) AS n FROM chunk_audio WHERE status = 'failed'")
        assert (await cur.fetchone())["n"] == 0
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_cancelled_job_on_a_retired_instance_goes_back_to_pending_without_an_attempt(tmp_path, data_dir):
    write_doc_files("doc-a", [make_chunk(0, text="Hello there friend")])
    db, mgr, sched, eng, cfg = await _pool_sched(tmp_path)
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        started = asyncio.Event()

        async def stuck(*a, **k):
            started.set()
            await asyncio.sleep(3600)

        mgr.synthesize_instance = stuck
        async def noop(*a, **k):
            return None
        mgr.acquire_instance = noop
        job = await sched._next_job("kokoro#1", set(), assigned_doc_id="doc-a")
        assert job is not None
        task = asyncio.create_task(sched._run_job("kokoro#1", job, set()))
        await asyncio.wait_for(started.wait(), 5)
        sched._retired_instances.add("kokoro#1")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        cur = await db.execute("SELECT status, attempts FROM chunk_audio")
        row = await cur.fetchone()
        assert (row["status"], row["attempts"]) == ("pending", 0)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_pool_shrinking_to_one_hands_the_reserved_claim_back(tmp_path, data_dir):
    write_doc_files("doc-a", [make_chunk(0, text="Hello there friend")])
    db, mgr, sched, eng, cfg = await _pool_sched(tmp_path)
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        sched._claimed_docs["doc-a"] = "kokoro"
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        await sched.start()
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock"])
        await sched.sync_pool("kokoro", ["kokoro#1"])  # as the endpoint does: its loop ends
        # whole-queue path (pool of 1) must be able to see the doc again
        sched._claimed_docs.pop("doc-a", None)
        # (its running loop can take the part before this does)
        job = await sched._next_job("kokoro", set())
        taken = {key[0] for keys in sched._reserved.values() for key in keys}
        assert "doc-a" in taken or (job is not None and job["doc"]["id"] == "doc-a")
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# -- endpoints ----------------------------------------------------------------------


async def test_pool_endpoints(client):
    r = await client.get("/api/engines/pool")
    assert r.status_code == 200
    body = r.json()
    assert {"desired", "running", "limit", "per_engine_mb", "vram_free_mb", "reserve_mb", "auto_available"} <= set(body)
    assert body["running"] == 1 and body["limit"] == 24
    # no unix sockets in the test environment: not a socket pool
    r = await client.put("/api/engines/kokoro/pool", json={"sockets": ["/r/engine.sock"]})
    assert r.status_code == 409
    assert (await client.put("/api/engines/nope/pool", json={"sockets": ["/r/e.sock"]})).status_code == 404
    assert (await client.put("/api/engines/kokoro/pool", json={"sockets": ["rel.sock"]})).status_code == 400
    assert (await client.put("/api/engines/kokoro/pool", json={"sockets": []})).status_code == 422


async def test_put_pool_updates_membership_and_reports_it(client):
    mgr = client.app.state.engines
    cfg = mgr.configs["kokoro"]
    cfg.uds_paths = ["/r/engine.sock"]
    mgr._pool(cfg)[0].uds = "/r/engine.sock"
    r = await client.put("/api/engines/kokoro/pool", json={"sockets": ["/r/engine.sock", "/r/engine-2.sock"]})
    assert r.status_code == 200 and r.json()["running"] == 2
    assert (await client.get("/api/engines/pool")).json()["sockets"] == ["/r/engine.sock", "/r/engine-2.sock"]
    client.app.state.scaler.desired = 3
    assert (await client.get("/api/engines/processes")).json() == {
        "engines": ["kokoro"], "counts": {"kokoro": 3}, "sockets": {"kokoro": ["/r/engine.sock", "/r/engine-2.sock"]},
    }
    r = await client.put("/api/engines/kokoro/pool", json={"sockets": ["/r/engine.sock"]})
    assert r.json()["running"] == 1


async def test_processes_leaves_out_sockets_of_engines_reached_over_tcp(client):
    body = (await client.get("/api/engines/processes")).json()
    assert body["counts"] == {"kokoro": 1} and body["sockets"] == {}


async def test_counts_grow_only_the_scalers_engine(client):
    scaler = client.app.state.scaler
    scaler.engine_id, scaler.desired = "kitten", 4
    assert scaler.counts(["kokoro", "kitten"]) == {"kokoro": 1, "kitten": 4}
    assert scaler.counts(["kokoro"]) == {"kokoro": 1}, "a parked engine isn't asked for"


async def test_count_want_ignores_books_with_only_failed_parts(tmp_path):
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=5, usage=VramUsage(used_mb=2000, total_mb=16000))
    try:
        scaler.scheduler.stuck = 3
        assert await scaler._count_want(4) == 4  # two books still have work
        scaler.scheduler.stuck = 5
        assert await scaler._count_want(4) == 1  # nothing left to prepare
    finally:
        await db.close()


# -- no history (#342) ---------------------------------------------------------


def test_old_pool_history_files_are_removed(tmp_path):
    from app.services.engine_scaler import remove_old_history

    for name in ("engine_pool_history.json", "engine_pool_history_kitten.json", "library.db"):
        (tmp_path / name).write_text("{}")
    remove_old_history(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["library.db"]
    remove_old_history(tmp_path / "missing")  # no data dir yet: nothing to do


async def test_a_lone_engines_grown_cache_does_not_price_the_next_engine(tmp_path):
    # Seen live: one engine, a book queued, 9.3 GB free over a 4 GB reserve,
    # but the engine's cache had grown to 9.8 GB, so "one more engine" was
    # priced at 9.8 GB and the pool never grew. A fresh engine is ~1.6 GB.
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=3, usage=VramUsage(used_mb=11_143, total_mb=20_464))
    inst = scaler._pool()[0]
    try:
        inst.cache = {"loaded": True, "vram_used_mb": 1600.0}
        await scaler.tick()  # first sighting: the fresh size
        inst.cache = {"loaded": True, "vram_used_mb": 9855.0}  # busy: cache at its peak
        assert scaler._per_engine_mb() == 1600.0
        clock["t"] = 1.0
        await scaler.tick()
        clock["t"] = 25.0
        await scaler.tick()
        assert scaler.desired == 2
    finally:
        await scaler.stop()
        await mgr.stop()
        await db.close()


async def test_per_engine_mb_is_the_smallest_loaded_engine(tmp_path):
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=3, usage=VramUsage(2000, 16000), sockets=2)
    a, b = scaler._pool()
    try:
        a.cache = {"loaded": True, "vram_used_mb": 3000.0}
        b.cache = {"loaded": True, "vram_used_mb": 2000.0}
        await scaler.tick()
        assert scaler._per_engine_mb() == 2000.0
        b.cache = {"loaded": True, "vram_used_mb": 1500.0}  # trimmed its cache
        assert scaler._per_engine_mb() == 1500.0
    finally:
        await scaler.stop()
        await mgr.stop()
        await db.close()


async def test_tick_follows_the_engine_of_the_first_waiting_book_and_caps_it_by_cpu(tmp_path, monkeypatch):
    """The pool grows the engine the queue's first book is prepared with, not
    always Kokoro; an aligned engine is limited to cpu_count / cpu_per_engine."""
    import app.services.engine_scaler as scaler_mod

    monkeypatch.setattr(scaler_mod.os, "cpu_count", lambda: 7)
    db = await open_db(tmp_path / "s.sqlite")
    engines = [
        FakeEngine("kokoro", "http://kotoba", coresident=True, device="cuda", vram_used_mb=1600),
        FakeEngine("kitten", "http://kotoba-kitten", coresident=True, device="cuda", vram_used_mb=1200),
    ]
    cfgs = [
        EngineConfig(id="kokoro", display_name="K", url="http://kotoba", uds_paths=["/r/engine.sock"]),
        EngineConfig(
            id="kitten", display_name="Kitten", url="http://kotoba-kitten", uds_paths=["/r/engine-kitten.sock"],
            cpu_per_engine=3,
        ),
    ]
    mgr = EngineManager(EventBus(), cfgs, transport=make_transport(engines), vram_reader=FakeVramReader(VramUsage(2000, 16000)))
    mgr.vram_reserve_mb = 4096

    class Sched(FakeSched):
        async def docs_for_engine(self, engine_id):
            cur = await db.execute("SELECT * FROM documents WHERE engine_id = ? AND background_synthesis = 1", (engine_id,))
            return await cur.fetchall()

        async def is_stuck(self, doc):
            return False

        async def current_book(self):
            cur = await db.execute(
                "SELECT * FROM documents WHERE background_synthesis = 1 ORDER BY queue_position LIMIT 1"
            )
            return await cur.fetchone()

    scaler = EngineScaler(mgr, Sched(), db, mgr.bus, up_hold_s=20.0, clock=lambda: 0.0)
    try:
        await insert_doc(db, "dk", "kitten", "en_grace", queue_position=0)
        await insert_doc(db, "dc", "kokoro", "af_heart", queue_position=1)
        await scaler.tick()
        snap = scaler.snapshot()
        assert snap["engine_id"] == "kitten" and snap["sockets"] == ["/r/engine-kitten.sock"]
        assert snap["limit"] == 2  # 7 cores // 3 per engine
        assert scaler._want == 2

        # Kitten's book is done: the next waiting book is on Kokoro, which has no CPU limit.
        await write(db, "UPDATE documents SET background_synthesis = 0 WHERE id = 'dk'")
        await scaler.tick()
        snap = scaler.snapshot()
        assert snap["engine_id"] == "kokoro" and snap["limit"] == 24 and snap["desired"] == 1
    finally:
        await mgr.stop()
        await db.close()


class FakeHost:
    available = True

    def __init__(self):
        self.gpu = 0.0

    def sample(self):
        from app.services.host_load import Load

        return Load(cpu_cores=0.5, gpu_share=self.gpu, top="eu4" if self.gpu else None)


async def test_a_game_on_the_graphics_card_holds_the_pool_at_one_engine_until_it_stops(tmp_path):
    """Kotoba kept the GPU at 98% with three Zonos engines while EU4 ran and
    the game crawled. Two busy samples in a row hold the pool at 1 (reason
    `busy`, with the program's name); 90 s without one lets it grow again.
    A single spike holds nothing."""
    from app.services import engine_scaler as es

    host = FakeHost()
    db, mgr, scaler, clock = await _scaler(
        # 4.5 GB free: above the 4 GB reserve, too little to grow past 3
        tmp_path, queued=6, usage=VramUsage(used_mb=11500, total_mb=16000), sockets=3, host_load=host
    )
    try:
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock", "/r/engine-3.sock"])
        scaler.desired = 3

        async def at(t):
            clock["t"] = t
            await scaler.tick()

        await at(0.0)  # baseline sample
        host.gpu = 0.20
        await at(es.HOST_SAMPLE_S)  # one spike: nothing yet
        assert scaler.desired == 3
        host.gpu = 0.0
        await at(2 * es.HOST_SAMPLE_S)
        host.gpu = 0.08
        await at(3 * es.HOST_SAMPLE_S)
        assert scaler.desired == 3
        await at(4 * es.HOST_SAMPLE_S)  # second busy sample in a row
        snap = scaler.snapshot()
        assert scaler.desired == 1
        assert snap["reason"] == "busy" and snap["busy_with"] == "eu4" and not snap["auto_available"]

        host.gpu = 0.0  # the game closed
        t = 5 * es.HOST_SAMPLE_S
        await at(t)
        await at(t + es.HOST_QUIET_S - 1)
        assert scaler.snapshot()["reason"] == "busy", "not free again before HOST_QUIET_S"
        await at(t + es.HOST_QUIET_S + es.HOST_SAMPLE_S)
        snap = scaler.snapshot()
        assert snap["reason"] == "available" and snap["busy_with"] is None
    finally:
        await mgr.stop()
        await db.close()


class MeasuredSched(FakeSched):
    """FakeSched whose engines make audio at `speed[running size]` audio
    seconds per second."""

    def __init__(self, speed, **kw):
        super().__init__(**kw)
        self.speed, self.made = speed, 0.0

    def audio_seconds_made(self, engine_id):
        return self.made


async def test_tick_stops_growing_where_another_engine_no_longer_makes_more_audio(tmp_path):
    """VRAM had room for more, but past 3 engines the GPU was saturated:
    the 4th added 4% (Kitten measured 7% for its 5th at twice the CPU
    load). The pool measures each size, grows only from a measured one,
    steps back to 3 and stays there (reason `saturated`) until
    CEILING_RETRY_S, then tries again."""

    db, mgr, scaler, clock = await _scaler(tmp_path, queued=6, usage=VramUsage(used_mb=2000, total_mb=24000), sockets=6)
    sched = MeasuredSched({1: 10.0, 2: 18.0, 3: 24.0, 4: 25.0, 5: 25.5}, queued=6)
    scaler.scheduler = sched
    scaler._reset_throughput()
    socks = [f"/r/engine{'' if i == 0 else '-%d' % (i + 1)}.sock" for i in range(6)]
    try:
        await mgr.set_pool_sockets("kokoro", socks[:1])
        seen = set()
        t = 0.0
        while t < 1500.0:
            running = len(scaler._pool())
            clock["t"] = t
            await scaler.tick()
            if scaler.desired != running:  # the desktop applies it
                await mgr.set_pool_sockets("kokoro", socks[: scaler.desired])
            seen.add(scaler.desired)
            t += 3.0
            sched.made += sched.speed[len(scaler._pool())] * 3.0
        snap = scaler.snapshot()
        assert scaler.desired == 3 and snap["ceiling"] == 3 and snap["reason"] == "saturated"
        assert 4 in seen and 5 not in seen, "tried 4, never grew past it"

        retry = scaler._ceiling_until
        while t < retry + 3.0:
            clock["t"] = t
            await scaler.tick()
            t += 3.0
        assert scaler.snapshot()["ceiling"] is None, "tries again after CEILING_RETRY_S"
    finally:
        await mgr.stop()
        await db.close()


async def test_a_fixed_count_runs_exactly_that_many_engines_at_once(tmp_path):
    """"Engines per book" set to a number: exactly that many while a book is
    waiting, started at once, whatever the free video memory or a game says;
    1 with nothing queued or downloads paused. Empty is the automatic pool."""
    host = FakeHost()
    host.gpu = 0.5  # a game is running the whole time
    # 1 GB free, under the 4 GB reserve: the automatic pool would shrink
    db, mgr, scaler, clock = await _scaler(
        tmp_path, queued=1, usage=VramUsage(used_mb=15000, total_mb=16000), limit=3, host_load=host
    )
    try:
        for t in (0.0, 10.0, 20.0, 30.0):
            clock["t"] = t
            await scaler.tick()
            snap = scaler.snapshot()
            assert scaler.desired == 3 and snap["reason"] == "fixed" and snap["limit"] == 3

        scaler.scheduler.queued = 0  # the book is done
        await scaler.tick()
        assert scaler.desired == 1 and scaler.snapshot()["reason"] == "fixed"

        scaler.scheduler.queued = 1
        scaler.scheduler.downloads_paused = True
        await scaler.tick()
        assert scaler.desired == 1 and scaler.snapshot()["reason"] == "downloads_paused"

        scaler.scheduler.downloads_paused = False
        await write(db, "UPDATE settings SET parallel_prepare = NULL")  # back to automatic
        await scaler.tick()
        assert scaler.snapshot()["reason"] != "fixed"
        assert scaler.desired < 3  # the automatic rules apply again (no room here)
    finally:
        await scaler.stop()
        await mgr.stop()
        await db.close()


async def test_replica_removed_mid_synthesize_surfaces_the_real_error():
    """The desktop scaler can stop a replica while a chunk is synthesizing
    on it: `set_pool_sockets` drops its bookkeeping, then the request fails
    with the closed connection. That error must come through, not a
    KeyError from the in-flight counter."""
    import httpx

    started, release = asyncio.Event(), asyncio.Event()

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.path.endswith("/synthesize"):
                started.set()
                await release.wait()
                raise httpx.ReadError("connection closed", request=request)
            return httpx.Response(404)

    cfg = EngineConfig(
        id="kokoro", display_name="K", url="http://kotoba", replica_urls=["http://kotoba"],
        uds_paths=["/r/engine.sock", "/r/engine-2.sock"],
    )
    mgr = EngineManager(EventBus(), [cfg], transport=Transport())
    second = [i for i in mgr._pool(mgr.configs["kokoro"]) if i.uds == "/r/engine-2.sock"][0]
    task = asyncio.create_task(mgr.synthesize_instance(second.instance_id, "Hello there.", "v1"))
    await started.wait()
    await mgr.set_pool_sockets("kokoro", ["/r/engine.sock"])
    release.set()
    with pytest.raises(httpx.ReadError):
        await task


# -- RAM (#247) -----------------------------------------------------------------

GB = 1024 * 1024 * 1024


def test_growth_also_needs_ram_for_one_more_engine_plus_the_margin():
    from app.services.engine_scaler import RAM_MARGIN_MB

    # Lots of VRAM, but RAM for the margin and less than 1.5 engines: no growth.
    assert step(1, 1, want=5, now=50.0, ram_free_mb=RAM_MARGIN_MB + 2000.0, ram_per_engine_mb=1600.0) == (1, None)
    # Room for 1.5 engines past the margin: the hold starts.
    assert step(1, 1, want=5, now=50.0, ram_free_mb=RAM_MARGIN_MB + 2400.0, ram_per_engine_mb=1600.0) == (1, 50.0)
    # RAM unknown: VRAM alone decides, as before.
    assert step(1, 1, want=5, now=50.0, ram_free_mb=None, ram_per_engine_mb=1600.0) == (1, 50.0)


def test_ram_fits_counts_the_running_engines_and_never_says_zero():
    from app.services.engine_scaler import RAM_MARGIN_MB, ram_fits

    assert ram_fits(1, RAM_MARGIN_MB + 3 * 1600.0 + 10, 1600.0) == 4
    assert ram_fits(3, 100.0, 1600.0) == 3  # what runs is already in the figure
    assert ram_fits(1, 0.0, 1600.0) == 1
    assert ram_fits(1, None, 1600.0) is None


async def test_low_ram_with_lots_of_vram_keeps_one_engine_and_says_why(tmp_path):
    """A 24 GB card with 2 GB used and a 16 GB computer with 3 GB
    available: VRAM has room for a dozen engines, RAM for none."""
    db, mgr, scaler, clock = await _scaler(
        tmp_path, queued=6, usage=VramUsage(used_mb=2000, total_mb=24000), available_memory=lambda: 3 * GB
    )
    try:
        for t in (0.0, 30.0, 60.0, 120.0, 600.0):
            clock["t"] = t
            await scaler.tick()
            assert scaler.desired == 1
        snap = scaler.snapshot()
        assert snap["reason"] == "low_ram" and snap["auto_available"]
        assert snap["ram_free_mb"] == 3072 and snap["ram_per_engine_mb"] == 1600 and snap["ram_fits"] == 1
    finally:
        await mgr.stop()
        await db.close()


async def test_the_voice_on_the_cpu_does_not_price_the_next_engine_in_ram(tmp_path):
    """On the CPU it holds 600 MB, on the graphics card 1.6 GB."""
    db, mgr, scaler, _ = await _scaler(
        tmp_path, queued=1, usage=VramUsage(used_mb=2000, total_mb=24000), ram_mb={"gpu": 1600}
    )
    try:
        inst = mgr._pool(mgr.configs["kokoro"])[0]
        inst.cache = {"loaded": True, "device": "cpu", "cpu_first": True, "ram_private_mb": 600.0}
        assert scaler._ram_per_engine_mb() == 1600
        inst.cache = {"loaded": True, "device": "cuda", "ram_private_mb": 1700.0}
        assert scaler._ram_per_engine_mb() == 1700
        inst.cache = {"loaded": True, "device": "cpu", "ram_private_mb": 600.0}
        assert scaler._ram_per_engine_mb() == 600, "it stays there, and so does the next"
    finally:
        await mgr.stop()
        await db.close()


async def test_the_pool_grows_only_as_far_as_ram_allows(tmp_path):
    from app.services.engine_scaler import RAM_MARGIN_MB

    # RAM for 1.5 more engines past the margin: one more, then no further.
    mem = {"mb": RAM_MARGIN_MB + 1.5 * 1600 + 50}
    db, mgr, scaler, clock = await _scaler(
        tmp_path, queued=6, usage=VramUsage(used_mb=2000, total_mb=24000),
        available_memory=lambda: int(mem["mb"] * 1024 * 1024),
    )
    try:
        await scaler.tick()
        clock["t"] = 25.0
        await scaler.tick()
        assert scaler.desired == 2
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        mem["mb"] -= 1600  # the new engine took its RAM
        for t in (30.0, 60.0, 90.0, 200.0):
            clock["t"] = t
            await scaler.tick()
        assert scaler.desired == 2
        assert scaler.snapshot()["reason"] == "low_ram"
    finally:
        await mgr.stop()
        await db.close()


async def test_low_memory_gives_engines_back_one_per_tick_never_below_one(tmp_path):
    from app.services.engine_scaler import RAM_LOW_MB

    mem = {"mb": RAM_LOW_MB - 100}
    db, mgr, scaler, clock = await _scaler(
        tmp_path, queued=6, usage=VramUsage(used_mb=2000, total_mb=24000), sockets=3,
        available_memory=lambda: int(mem["mb"] * 1024 * 1024),
    )
    try:
        scaler.desired = 3
        await scaler.tick()
        assert scaler.desired == 2 and scaler.snapshot()["reason"] == "low_ram"
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock", "/r/engine-2.sock"])
        clock["t"] = 3.0
        await scaler.tick()
        assert scaler.desired == 1
        await mgr.set_pool_sockets("kokoro", ["/r/engine.sock"])
        for t in (6.0, 9.0, 12.0):
            clock["t"] = t
            await scaler.tick()
            assert scaler.desired == 1  # never below one
        # memory back: still the cool-down before growing again
        mem["mb"] = 30_000
        clock["t"] = 40.0
        await scaler.tick()
        assert scaler.desired == 1
    finally:
        await mgr.stop()
        await db.close()


async def test_ram_per_engine_is_what_loaded_engines_report_else_engines_yaml(tmp_path):
    db, mgr, scaler, clock = await _scaler(
        tmp_path, queued=1, usage=VramUsage(used_mb=2000, total_mb=24000), sockets=2, ram_mb={"gpu": 2100},
    )
    try:
        assert scaler._ram_per_engine_mb() == 2100.0  # nothing loaded: engines.yaml
        a, b = scaler._pool()
        a.cache = {"loaded": True, "vram_used_mb": 1000.0, "ram_private_mb": 1500.0}
        b.cache = {"loaded": True, "vram_used_mb": 1000.0, "ram_private_mb": 1750.0}
        assert scaler._ram_per_engine_mb() == 1750.0  # the most a loaded one holds
        b.cache = {"loaded": False, "ram_private_mb": 300.0}
        assert scaler._ram_per_engine_mb() == 1500.0
    finally:
        await mgr.stop()
        await db.close()


async def test_engine_health_carries_ram_private_mb_into_the_instance_cache(tmp_path):
    from app.services.engines import EngineManager as EM

    eng = FakeEngine("kokoro", "http://kotoba", coresident=True, vram_used_mb=1000, ram_private_mb=1536.0)
    eng.do_load()
    cfg = EngineConfig(id="kokoro", display_name="K", url="http://kotoba")
    mgr = EM(EventBus(), [cfg], transport=make_transport([eng]), vram_reader=FakeVramReader(VramUsage(used_mb=0, total_mb=8000)))
    try:
        inst = mgr._pool(cfg)[0]
        cache = await mgr._refresh_instance(inst, cfg)
        assert cache["ram_private_mb"] == 1536.0
    finally:
        await mgr.stop()


async def test_a_fixed_count_is_not_limited_but_says_how_many_fit(tmp_path):
    from app.services.engine_scaler import RAM_MARGIN_MB

    db, mgr, scaler, clock = await _scaler(
        tmp_path, queued=1, usage=VramUsage(used_mb=2000, total_mb=24000), limit=6,
        available_memory=lambda: int((RAM_MARGIN_MB + 2 * 1600 + 10) * 1024 * 1024),
    )
    try:
        await scaler.tick()
        snap = scaler.snapshot()
        assert snap["desired"] == 6 and snap["reason"] == "fixed"
        assert snap["ram_fits"] == 3  # the one running + two more
    finally:
        await mgr.stop()
        await db.close()


async def test_per_engine_mb_only_counts_engines_on_the_graphics_card(tmp_path):
    """Kokoro's first process starts on the CPU (ADR 56): what it holds there, or
    halfway to the card, is not what one more engine needs."""
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=3, usage=VramUsage(2000, 16000))
    inst = scaler._pool()[0]
    try:
        inst.cache = {"loaded": True, "device": "cpu", "vram_used_mb": 300.0}
        await scaler.tick()
        assert scaler._per_engine_mb() == mgr._expected_for("kokoro")
        inst.cache = {"loaded": True, "device": "cuda", "vram_used_mb": 1600.0}
        await scaler.tick()
        assert scaler._per_engine_mb() == 1600.0
    finally:
        await scaler.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("limit", [None, 3])
async def test_no_extra_engines_on_a_card_that_took_the_voice_down(tmp_path, monkeypatch, limit):
    """They would load straight onto it. Also not with "Engines per book" set:
    each that dies is replaced at once."""
    monkeypatch.setattr(engines_mod, "GPU_RETRY_S", 0.0)
    first = FakeEngine("kokoro", "http://one", coresident=True, vram_used_mb=1600, cpu_first=True)
    other = FakeEngine("kitten", "http://two", coresident=True, vram_used_mb=1600)
    db = await open_db(tmp_path / "s.sqlite")
    if limit is not None:
        await write(db, "UPDATE settings SET parallel_prepare = ?", (limit,))
    configs = [EngineConfig(id=e.engine_id, display_name="E", url=e.base_url, replica_urls=[]) for e in (first, other)]
    mgr = EngineManager(
        EventBus(), configs, transport=make_transport([first, other]),
        vram_reader=FakeVramReader(VramUsage(used_mb=2000, total_mb=30000)), vram_reserve_mb=4096,
    )
    clock = {"t": 0.0}
    scaler = EngineScaler(mgr, FakeSched(1), db, mgr.bus, up_hold_s=20.0, clock=lambda: clock["t"])

    async def wanted(running: int = 1) -> int:
        """What it asks for in the end."""
        monkeypatch.setattr(scaler, "_pool", lambda: mgr._pool(mgr.configs[scaler.engine_id]) * running)
        for _ in range(10):
            clock["t"] += 10.0
            await scaler.tick()
        return scaler.counts([scaler.engine_id])[scaler.engine_id]

    try:
        await mgr.acquire("kokoro")
        assert await wanted() > 1, "on the CPU, but nothing is wrong with the card"
        await mgr.synthesize("kokoro", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: first.gpu_calls == 1 and bool(mgr._to_gpu))
        assert (await mgr.fresh_status("kokoro"))["device"] == "cuda" and not mgr._to_gpu
        first.restart()  # died of the card
        await mgr.fresh_status("kokoro")
        assert await wanted(running=3) == 1, "also those that run already go"
        assert await wanted() == 1
        assert scaler.snapshot()["reason"] == "crashed" and not scaler.snapshot()["auto_available"]

        scaler._switch_engine("kitten")
        assert await wanted() > 1, "another voice has nothing to do with it"
        scaler._switch_engine("kokoro")
        assert await wanted() == 1

        # Half an hour later: the first one tries the card before extras go there.
        mgr._gpu_crashed_until["kokoro"] -= engines_mod.GPU_CRASH_RETRY_S
        mgr._gpu_tried["kokoro"] -= engines_mod.GPU_CRASH_RETRY_S
        assert await wanted() == 1
        await mgr.acquire("kokoro")
        await mgr.synthesize("kokoro", "Hello there.", "v1", 1.0)
        await _wait_until(lambda: first.gpu_calls == 2)
        assert await wanted() > 1
    finally:
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("limit", [None, 3])
async def test_no_extra_engines_while_the_first_waits_for_room_on_the_card(tmp_path, monkeypatch, limit):
    """Its books wait then. Extras would only take memory, and ask for room
    that isn't there again and again."""
    first = FakeEngine("kokoro", "http://one", coresident=True, vram_used_mb=1600, cpu_first=True)
    db = await open_db(tmp_path / "s.sqlite")
    if limit is not None:
        await write(db, "UPDATE settings SET parallel_prepare = ?", (limit,))
    reader = FakeVramReader(VramUsage(used_mb=25500, total_mb=30000))
    mgr = EngineManager(
        EventBus(), [EngineConfig(id="kokoro", display_name="K", url="http://one", replica_urls=[])],
        transport=make_transport([first]), vram_reader=reader, vram_reserve_mb=4096,
    )
    clock = {"t": 0.0}
    scaler = EngineScaler(mgr, FakeSched(1), db, mgr.bus, up_hold_s=20.0, clock=lambda: clock["t"])

    async def wanted() -> int:
        for _ in range(10):
            clock["t"] += 10.0
            await scaler.tick()
        return scaler.counts(["kokoro"])["kokoro"]

    try:
        await mgr.fresh_status("kokoro")
        assert mgr.books_wait("kokoro") and not mgr.vram_pressure
        assert await wanted() == 1 and scaler.snapshot()["reason"] == "low_vram"
        reader.usage = VramUsage(used_mb=2000, total_mb=30000)
        await mgr._vram_tick()
        assert not mgr.books_wait("kokoro")
        assert await wanted() > 1
        # On the card, a full one doesn't stop the number the user chose.
        await mgr.acquire("kokoro")
        await mgr._move_to_gpu(mgr.configs["kokoro"], mgr._primary(mgr.configs["kokoro"]))
        await mgr.fresh_status("kokoro")
        mgr.vram_pressure = True
        assert mgr.books_wait("kokoro") and scaler._no_extras() is None
    finally:
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("asked, room, fit", [(2, 2600, 1), (3, 3600, 2), (4, 4200, 2)])
async def test_a_fixed_count_that_does_not_fit_while_it_speaks_gets_fewer_engines(tmp_path, asked, room, fit):
    """They fit at rest. All at once, the books stopped and started without end."""
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=1, usage=None, limit=asked, sockets=asked)
    cfg = mgr.configs["kokoro"]
    budget = 20000.0 - 4096.0
    others = budget - room
    holds = 1000.0

    class Reader(FakeVramReader):
        def read(self):
            return VramUsage(used_mb=others + len(mgr._pool(cfg)) * holds, total_mb=20000.0)

    mgr.vram_reader = Reader(None)

    async def refresh(instance, _cfg):
        instance.cache = {"loaded": True, "warm": True, "device": "cuda", "vram_used_mb": holds, "availability": "ready"}
        instance.vram_mb = holds
        return instance.cache

    mgr._refresh_instance_and_remerge = refresh  # type: ignore[method-assign]
    pauses = 0

    async def run(ticks: int) -> None:
        nonlocal holds, pauses
        for _ in range(ticks):
            clock["t"] += 3.0
            speaks, was = not mgr.vram_pressure, mgr.vram_pressure
            holds = 2400.0 if speaks else 1000.0
            for i in mgr._pool(cfg):
                mgr._inflight_synth[i.instance_id] = int(speaks)
                await refresh(i, cfg)
            await mgr._vram_tick()
            pauses += mgr.vram_pressure and not was
            await scaler.tick()
            socks = [f"/r/engine{'' if n == 0 else '-%d' % (n + 1)}.sock" for n in range(scaler.desired)]
            await mgr.set_pool_sockets("kokoro", socks)  # the desktop app

    try:
        for i in mgr._pool(cfg):
            mgr._expected_vram_mb[i.instance_id] = 1000.0
        await run(20)
        assert scaler.desired == fit and scaler.snapshot()["reason"] == "low_vram"
        assert pauses == asked - fit and not mgr.vram_pressure
        await run(100)
        assert pauses == asked - fit, "it stays at what fits"

        await write(db, "UPDATE settings SET parallel_prepare = ?", (asked + 1,))
        await scaler.tick()
        assert scaler.desired == asked + 1, "another number is tried"
        await write(db, "UPDATE settings SET parallel_prepare = ?", (asked,))
        await run(20)
        assert scaler.desired == fit
        others -= 5000  # an app closed
        clock["t"] += CEILING_RETRY_S
        await run(5)
        assert scaler.desired == asked and scaler.snapshot()["reason"] == "fixed"
    finally:
        await mgr.stop()
        await db.close()


async def test_a_game_does_not_take_engines_from_a_fixed_count(tmp_path):
    db, mgr, scaler, clock = await _scaler(
        tmp_path, queued=1, usage=VramUsage(used_mb=2000, total_mb=20000), limit=3, sockets=3
    )
    try:
        await mgr.acquire("kokoro")
        mgr.vram_reader.usage = VramUsage(used_mb=19000, total_mb=20000)
        for i in mgr._pool(mgr.configs["kokoro"]):
            await mgr._refresh_instance(i, mgr.configs["kokoro"])
            mgr._inflight_synth[i.instance_id] = 1
        await mgr._vram_tick()
        assert mgr.vram_pressure
        await scaler.tick()
        assert scaler.desired == 3
    finally:
        await mgr.stop()
        await db.close()


class _BusyCard:
    """Engines that hold 1000 MB each at rest and 2400 while they speak, on a
    card where Kotoba may use 15904, next to `others`."""

    BUDGET = 20000.0 - 4096.0

    def __init__(self, mgr, scaler, clock) -> None:
        self.mgr, self.scaler, self.clock = mgr, scaler, clock
        self.cfg, self.others, self.pauses = mgr.configs["kokoro"], 0.0, 0
        self.off: set[str] = set()  # unloaded by the governor
        card = self

        class Reader(FakeVramReader):
            def read(self):
                held = sum(card.holds(i) for i in mgr._pool(card.cfg))
                return VramUsage(used_mb=card.others + held, total_mb=20000.0)

        mgr.vram_reader = Reader(None)

        async def refresh(instance, _cfg):
            held = self.holds(instance)
            instance.cache = {
                "loaded": bool(held), "warm": bool(held), "device": "cuda", "vram_used_mb": held,
                "availability": "ready" if held else "idle",
            }
            instance.vram_mb = held
            return instance.cache

        async def unload(instance, _cfg, **_kw):
            self.off.add(instance.instance_id)
            await refresh(instance, _cfg)

        mgr._refresh_instance_and_remerge = refresh
        mgr._unload_instance_and_wait = unload

    def holds(self, instance) -> float:
        if instance.instance_id in self.off:
            return 0.0
        return 2400.0 if self.mgr._inflight_synth.get(instance.instance_id) else 1000.0

    async def run(self, seconds: float, others=None, *, applied: bool = True) -> None:
        """`others(s)`: what other apps use, `s` seconds from now."""
        for tick in range(int(seconds / 3)):
            self.clock["t"] += 3.0
            if others is not None:
                self.others = others(tick * 3.0)
            was = self.mgr.vram_pressure
            for i in self.mgr._pool(self.cfg):
                self.mgr._expected_vram_mb.setdefault(i.instance_id, 1000.0)
                if not was and self.mgr.vram_reader.read().used_mb + 1000 <= self.BUDGET:
                    self.off.discard(i.instance_id)  # its next part loads it
                self.mgr._inflight_synth[i.instance_id] = int(not was and i.instance_id not in self.off)
                await self.mgr._refresh_instance_and_remerge(i, self.cfg)
            await self.mgr._vram_tick()
            self.pauses += self.mgr.vram_pressure and not was
            await self.scaler.tick()
            if applied:  # by the desktop app
                socks = [f"/r/engine{'' if n == 0 else '-%d' % (n + 1)}.sock" for n in range(self.scaler.desired)]
                await self.mgr.set_pool_sockets("kokoro", socks)


@pytest.mark.parametrize("later", [0, 7200])
async def test_a_number_chosen_now_forgets_what_did_not_fit_under_automatic(tmp_path, later):
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=1, usage=None, sockets=2)
    card = _BusyCard(mgr, scaler, clock)
    try:
        card.others = card.BUDGET - 2600
        await card.run(3, applied=False)
        assert mgr.outgrew_card and mgr.vram_pressure
        card.others = 0.0
        if later:
            await card.run(9, applied=False)
            clock["t"] += later
        await write(db, "UPDATE settings SET parallel_prepare = 4")
        await card.run(30)
        assert scaler.desired == 4 and scaler.snapshot()["reason"] == "fixed"
    finally:
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("engines", [2, 3])
@pytest.mark.parametrize("ramp_s", [6, 15, 30, 60])
async def test_a_game_that_fills_the_card_slowly_takes_an_engine_only_while_it_runs(tmp_path, engines, ramp_s):
    """A look while it is only just over the limit can't tell it from what the
    engines themselves take."""
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=1, usage=None, limit=engines, sockets=engines)
    card = _BusyCard(mgr, scaler, clock)
    little = card.BUDGET - engines * 2400 - 1000
    try:
        await card.run(60, lambda _s: little)
        assert scaler.desired == engines and not card.pauses
        await card.run(300, lambda s: little + 10000 * min(s / ramp_s, 1))
        assert mgr.vram_pressure
        await card.run(3 + scaler.up_hold_s + 6, lambda _s: little)
        assert scaler.desired == engines and scaler.snapshot()["reason"] == "fixed"
    finally:
        await mgr.stop()
        await db.close()


async def test_an_app_that_comes_and_goes_does_not_stop_and_start_the_engines(tmp_path):
    """They come back early once; after that the half hour counts."""
    db, mgr, scaler, clock = await _scaler(tmp_path, queued=1, usage=None, limit=3, sockets=3)
    card = _BusyCard(mgr, scaler, clock)
    sizes = [3]
    try:
        for _ in range(8):
            for others in (card.BUDGET - 4000, card.BUDGET - 8000):
                for _ in range(15):
                    await card.run(6, lambda _s, o=others: o)
                    if scaler.desired != sizes[-1]:
                        sizes.append(scaler.desired)
        assert sizes == [3, 2, 3, 2] and card.pauses == 2
        clock["t"] += CEILING_RETRY_S
        await card.run(60)
        assert scaler.desired == 3
    finally:
        await mgr.stop()
        await db.close()
