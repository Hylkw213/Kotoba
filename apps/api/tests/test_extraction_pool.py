"""The extraction worker pool gives its memory back (#109): it closes after
a while without work, comes back for the next import, and is sized to the
computer."""

from __future__ import annotations

import asyncio
import os
import time

import pytest

from app.services import host_load, extraction_pool


@pytest.fixture
async def pool(monkeypatch):
    """An initialized, not yet started pool with a short idle time."""
    extraction_pool.shutdown_pool()
    monkeypatch.setattr(extraction_pool, "_pool", None)  # conftest keeps one between tests
    monkeypatch.setattr(extraction_pool, "POOL_IDLE_S", 0.2)
    extraction_pool.init_pool()
    yield
    started, extraction_pool._pool = extraction_pool._pool, None
    if started is not None:
        started.shutdown(wait=False, cancel_futures=True)
    extraction_pool.shutdown_pool()


async def _gone(pid: int, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        await asyncio.sleep(0.05)
    return False


async def test_idle_workers_and_manager_exit_and_come_back(pool):
    with extraction_pool.in_use():  # as an import does; starting the Manager can outlast the idle time
        worker = await extraction_pool.run_in_pool(os.getpid)
        manager = (await asyncio.to_thread(extraction_pool.get_manager))._process.pid
    assert await _gone(worker) and await _gone(manager)
    assert extraction_pool._pool is None and extraction_pool._manager is None

    assert await extraction_pool.run_in_pool(os.getpid) != worker
    queue = (await asyncio.to_thread(extraction_pool.get_manager)).Queue()
    queue.put(1)
    assert queue.get() == 1


async def test_work_arriving_while_the_pool_closes_gets_a_new_one(pool):
    first = await extraction_pool.run_in_pool(os.getpid)
    old = extraction_pool.get_pool()
    extraction_pool._retire_pool(extraction_pool._usage)  # as the timer does; the worker is still exiting
    assert await extraction_pool.run_in_pool(os.getpid) != first
    assert extraction_pool.get_pool() is not old


async def test_the_pool_stays_while_anything_runs_or_waits(pool):
    with extraction_pool.in_use():  # e.g. a book waiting for a slot
        first = await extraction_pool.run_in_pool(os.getpid)
        await asyncio.sleep(0.5)  # well past the idle time
        assert await extraction_pool.run_in_pool(os.getpid) == first
    # Work within the idle time starts the countdown over.
    for _ in range(4):
        await asyncio.sleep(0.1)
        assert await extraction_pool.run_in_pool(os.getpid) == first


async def test_pool_and_slots_follow_the_worker_count(pool, monkeypatch):
    for workers in (2, 4):
        monkeypatch.setattr(extraction_pool, "_choose_workers", lambda n=workers: n)
        monkeypatch.setattr(extraction_pool, "_choose_spare", lambda workers: 1)
        assert extraction_pool.get_pool()._max_workers == workers + 1
        assert (extraction_pool.get_slots().count, extraction_pool.get_slots().extra) == (workers, 1)
        extraction_pool._retire_pool(extraction_pool._usage)


@pytest.mark.parametrize("cores, free_gb, workers", [
    (8, 32, 4), (8, 5, 2), (8, 1, 1), (2, 32, 2), (8, None, 4), (None, None, 1),
])
def test_worker_count(monkeypatch, cores, free_gb, workers):
    monkeypatch.setattr(os, "cpu_count", lambda: cores)
    monkeypatch.setattr(host_load, "available_memory", lambda: free_gb and free_gb * 10**9)
    assert extraction_pool._choose_workers() == workers


@pytest.mark.parametrize("free_gb, workers, spare", [(32, 4, 2), (8, 3, 2), (4, 1, 1), (2, 1, 0), (1, 1, 0), (None, 4, 1)])
def test_spare_workers_need_free_memory(monkeypatch, free_gb, workers, spare):
    monkeypatch.setattr(host_load, "available_memory", lambda: free_gb and free_gb * 10**9)
    assert extraction_pool._choose_spare(workers) == spare


@pytest.mark.parametrize("free_gb, starting, room", [(3, 0, True), (2, 0, False), (3, 1, False), (4, 1, True), (None, 3, True)])
def test_room_for_another_worker(monkeypatch, free_gb, starting, room):
    monkeypatch.setattr(extraction_pool, "_pool", None)
    monkeypatch.setattr(host_load, "available_memory", lambda: free_gb and free_gb * 10**9)
    assert extraction_pool._room_for(1, starting) is room


async def test_one_spare_worker_is_started_ahead(pool, monkeypatch):
    monkeypatch.setattr(extraction_pool, "_choose_spare", lambda workers: 1)
    monkeypatch.setattr(extraction_pool, "_load_models", os.getpid)
    with extraction_pool.in_use():
        extraction_pool.warm_spare()
        first = extraction_pool._warming
        extraction_pool.warm_spare()
        assert extraction_pool._warming is first
        await first
        assert len(extraction_pool.get_pool()._processes) == 1


def test_available_memory(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       100 kB\nMemAvailable:    42 kB\n")
    assert host_load.available_memory(str(meminfo)) == 42 * 1024
    assert host_load.available_memory(str(tmp_path / "missing")) is None
