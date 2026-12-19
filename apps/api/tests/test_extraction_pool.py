"""The extraction worker pool gives its memory back (#109): it closes after
a while without work, comes back for the next import, and is sized to the
computer."""

from __future__ import annotations

import asyncio
import os
import time

import pytest

from app.services import extraction, host_load


@pytest.fixture
async def pool(monkeypatch):
    """An initialized, not yet started pool with a short idle time."""
    extraction.shutdown_pool()
    monkeypatch.setattr(extraction, "_pool", None)  # conftest keeps one between tests
    monkeypatch.setattr(extraction, "POOL_IDLE_S", 0.2)
    extraction.init_pool()
    yield
    started, extraction._pool = extraction._pool, None
    if started is not None:
        started.shutdown(wait=False, cancel_futures=True)
    extraction.shutdown_pool()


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
    with extraction._in_use():  # as an import does; starting the Manager can outlast the idle time
        worker = await extraction.run_in_pool(os.getpid)
        manager = (await asyncio.to_thread(extraction.get_manager))._process.pid
    assert await _gone(worker) and await _gone(manager)
    assert extraction._pool is None and extraction._manager is None

    assert await extraction.run_in_pool(os.getpid) != worker
    queue = (await asyncio.to_thread(extraction.get_manager)).Queue()
    queue.put(1)
    assert queue.get() == 1


async def test_work_arriving_while_the_pool_closes_gets_a_new_one(pool):
    first = await extraction.run_in_pool(os.getpid)
    old = extraction.get_pool()
    extraction._retire_pool(extraction._usage)  # as the timer does; the worker is still exiting
    assert await extraction.run_in_pool(os.getpid) != first
    assert extraction.get_pool() is not old


async def test_the_pool_stays_while_anything_runs_or_waits(pool):
    with extraction._in_use():  # e.g. a book waiting for a slot
        first = await extraction.run_in_pool(os.getpid)
        await asyncio.sleep(0.5)  # well past the idle time
        assert await extraction.run_in_pool(os.getpid) == first
    # Work within the idle time starts the countdown over.
    for _ in range(4):
        await asyncio.sleep(0.1)
        assert await extraction.run_in_pool(os.getpid) == first


async def test_pool_and_slots_follow_the_worker_count(pool, monkeypatch):
    for workers in (2, 4):
        monkeypatch.setattr(extraction, "_choose_workers", lambda n=workers: n)
        monkeypatch.setattr(extraction, "_choose_spare", lambda workers: 1)
        assert extraction.get_pool()._max_workers == workers + 1
        assert (extraction.get_slots().count, extraction.get_slots().extra) == (workers, 1)
        extraction._retire_pool(extraction._usage)


@pytest.mark.parametrize("cores, free_gb, workers", [
    (8, 32, 4), (8, 5, 2), (8, 1, 1), (2, 32, 2), (8, None, 4), (None, None, 1),
])
def test_worker_count(monkeypatch, cores, free_gb, workers):
    monkeypatch.setattr(os, "cpu_count", lambda: cores)
    monkeypatch.setattr(host_load, "available_memory", lambda: free_gb and free_gb * 10**9)
    assert extraction._choose_workers() == workers


@pytest.mark.parametrize("free_gb, workers, spare", [(32, 4, 2), (8, 3, 2), (4, 1, 1), (2, 1, 0), (1, 1, 0), (None, 4, 1)])
def test_spare_workers_need_free_memory(monkeypatch, free_gb, workers, spare):
    monkeypatch.setattr(host_load, "available_memory", lambda: free_gb and free_gb * 10**9)
    assert extraction._choose_spare(workers) == spare


async def test_one_spare_worker_is_started_ahead(pool, monkeypatch):
    monkeypatch.setattr(extraction, "_choose_spare", lambda workers: 1)
    monkeypatch.setattr(extraction, "_load_models", os.getpid)
    with extraction._in_use():
        extraction._warm_spare()
        first = extraction._warming
        extraction._warm_spare()
        assert extraction._warming is first
        await first
        assert len(extraction.get_pool()._processes) == 1


def test_available_memory(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       100 kB\nMemAvailable:    42 kB\n")
    assert host_load.available_memory(str(meminfo)) == 42 * 1024
    assert host_load.available_memory(str(tmp_path / "missing")) is None
