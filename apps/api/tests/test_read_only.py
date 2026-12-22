"""A data folder Kotoba can't write to (#244).

With a read-only data folder (a read-only mount, a disk Linux remounted
read-only after an error, another user's folder) Kotoba started as if all
were well. Then the scheduler retried a failing database write in a tight
loop, logging a traceback each time (about 1 MB a second), because even
recording the failure failed. Every test here fakes the error; nothing is
really made read-only except one folder's mode."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import sqlite3

import httpx
import pytest

from app.config import EngineConfig
from app.db import open_db
from app.services import audio_store, disk_space
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import Scheduler
from tests.fake_engine import FakeEngine
from tests.test_scheduler import insert_doc, make_chunk, write_doc_files

READONLY = "attempt to write a readonly database"


@pytest.fixture(autouse=True)
def _fresh_disk_state():
    disk_space.reset()
    yield
    disk_space.reset()


@pytest.mark.parametrize(
    "exc, not_writable, full",
    [
        (sqlite3.OperationalError(READONLY), True, False),
        (sqlite3.OperationalError("database or disk is full"), False, True),
        (sqlite3.OperationalError("no such table: nope"), False, False),
        (OSError(errno.EROFS, "Read-only file system"), True, False),
        (OSError(errno.EACCES, "Permission denied"), True, False),
        (OSError(errno.ENOSPC, "No space left on device"), False, True),
        (ValueError("nope"), False, False),
    ],
)
def test_storage_errors_are_told_apart(exc, not_writable, full):
    assert disk_space.is_not_writable(exc) is not_writable
    assert disk_space.is_disk_full(exc) is full
    assert disk_space.is_storage_error(exc) is (not_writable or full)


async def test_a_folder_that_cant_be_written_is_said_so():
    await disk_space.report_not_writable()
    state = disk_space.current()
    assert state is not None and state.kind == "not_writable"
    assert state.message.startswith("Kotoba can't write to its data folder")
    await disk_space.report_ok()
    assert disk_space.current() is None


# -- the scheduler: no tight loop when even recording a failure fails --------


async def test_a_read_only_database_doesnt_make_the_scheduler_loop(data_dir, tmp_path, monkeypatch, caplog):
    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    mgr = EngineManager(bus, [cfg], transport=httpx.MockTransport(engine.handle))
    sched = Scheduler(db, bus, mgr)
    chunks = [make_chunk(i, text=f"Hello there friend {i}") for i in range(3)]
    write_doc_files("doc-1", chunks)

    async def read_only(*_args, **_kwargs):
        raise sqlite3.OperationalError(READONLY)

    runs = 0
    real_run_job = sched._run_job

    async def counting_run_job(*args, **kwargs):
        nonlocal runs
        runs += 1
        return await real_run_job(*args, **kwargs)

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        monkeypatch.setattr(audio_store, "set_status", read_only)
        monkeypatch.setattr(sched, "_run_job", counting_run_job)
        caplog.set_level(logging.WARNING)
        await sched.start()
        await asyncio.sleep(1.5)
        # One try per instance slot, then a wait of `STORAGE_RETRY_S`; it
        # used to be hundreds a second.
        assert runs <= 4, runs
        assert sched._dispatcher.hold_remaining("kokoro") > 0
        tracebacks = [r for r in caplog.records if r.exc_info]
        assert len(tracebacks) <= 1, [r.getMessage() for r in tracebacks]
        state = disk_space.current()
        assert state is not None and state.kind == "not_writable"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


def test_a_failure_that_repeats_is_logged_once_a_minute(caplog):
    from app.services.scheduler.instance_loop import RepeatLog

    log = RepeatLog(every_s=60.0)
    caplog.set_level(logging.WARNING)
    exc = sqlite3.OperationalError(READONLY)
    t = 1000.0
    for i in range(500):
        log.failed(exc, now=t + i * 0.01)
    assert len(caplog.records) == 1 and caplog.records[0].exc_info
    log.failed(exc, now=t + 61)
    assert len(caplog.records) == 2
    assert "500 more times" in caplog.records[1].getMessage()
    assert caplog.records[1].exc_info is None


# -- at start, and over HTTP ---------------------------------------------------


async def test_the_start_check_finds_a_read_only_database(tmp_path):
    db_path = tmp_path / "data" / "kotoba.sqlite"
    db = await open_db(db_path)
    try:
        assert await disk_space.check_writable(db, tmp_path / "data") is None
        assert disk_space.current() is None
    finally:
        await db.close()
    if os.name == "nt" or os.geteuid() == 0:
        return
    for p in tmp_path.joinpath("data").iterdir():
        p.chmod(0o444)
    db = await open_db(db_path)
    try:
        problem = await disk_space.check_writable(db, tmp_path / "data")
        assert problem is not None and READONLY in problem
        state = disk_space.current()
        assert state is not None and state.kind == "not_writable"
    finally:
        await db.close()
        for p in tmp_path.joinpath("data").iterdir():
            p.chmod(0o644)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a folder mode that is enforced")
async def test_the_start_check_finds_a_folder_that_cant_be_written(tmp_path):
    data = tmp_path / "data"
    db = await open_db(data / "kotoba.sqlite")
    data.chmod(0o555)
    try:
        problem = await disk_space.check_writable(db, data)
        assert problem is not None
        assert disk_space.current() is not None
    finally:
        data.chmod(0o755)
        await db.close()


async def test_a_write_to_a_read_only_database_is_a_507_saying_so(client, monkeypatch):
    from app.services import generation

    async def read_only(*_args, **_kwargs):
        raise sqlite3.OperationalError(READONLY)

    monkeypatch.setattr(generation, "set_paused", read_only)
    r = await client.put("/api/generation/paused", json={"paused": True})
    assert r.status_code == 507, r.text
    assert r.json()["detail"].startswith("Kotoba can't write to its data folder"), r.text
    state = (await client.get("/api/generation")).json()["disk_full"]
    assert state["kind"] == "not_writable", state


async def test_other_database_errors_are_still_500s(client, monkeypatch):
    from app.services import generation

    async def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("no such table: nope")

    monkeypatch.setattr(generation, "set_paused", broken)
    with pytest.raises(sqlite3.OperationalError):
        await client.put("/api/generation/paused", json={"paused": True})

