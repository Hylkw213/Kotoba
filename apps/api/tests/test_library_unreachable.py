"""A library folder on a network share that stops answering (#251): every
call on it runs off the event loop with a timeout (`services/library_io.py`),
so a hung share fails the sync with a plain 503 instead of freezing the api,
a dropped one (ENOTCONN) gives the same instead of a 500, the startup sync
gives up without holding up the app, and sync resumes when the folder
answers again."""

from __future__ import annotations

import asyncio
import errno
import pathlib
import threading
import time
from pathlib import Path

import httpx
import pytest

from app.services import documents as documents_service
from app.services import library_io, library_scan, library_sync
from tests.dbwrite import write
from tests.test_library import (
    LIBRARY_BOOK_IDS,
    _configure_library,
    _fake_run_extraction,
    _make_library,
    _wait_until_all_ready,
)

_real_is_dir = pathlib.Path.is_dir


@pytest.fixture
def share(tmp_path) -> Path:
    return _make_library(tmp_path / "share")


@pytest.fixture
def fake_extraction(monkeypatch):
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction)


@pytest.fixture
def fast_timeouts(monkeypatch):
    monkeypatch.setattr(library_io, "STALL_TIMEOUT_S", 0.3)
    monkeypatch.setattr(library_sync, "RETRY_INTERVAL_S", 0.1)


@pytest.fixture
def hang():
    """`hang.on(path)` makes a stat of `path` block until `hang.release()`
    (like a hung network mount); `hang.drop(path)` makes it fail with
    ENOTCONN (like a dropped one). Released at the end of the test, so no
    thread stays stuck."""

    class Share:
        def __init__(self) -> None:
            self.answer = threading.Event()
            self.hung: set[Path] = set()
            self.dropped: set[Path] = set()

        def on(self, path: Path) -> None:
            self.answer.clear()
            self.hung.add(path)

        def drop(self, path: Path) -> None:
            self.dropped.add(path)

        def release(self) -> None:
            self.hung.clear()
            self.dropped.clear()
            self.answer.set()

    s = Share()

    def is_dir(self, *args, **kwargs):
        if self in s.dropped:
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected", str(self))
        if self in s.hung:
            s.answer.wait()
        return _real_is_dir(self, *args, **kwargs)

    mp = pytest.MonkeyPatch()
    mp.setattr(pathlib.Path, "is_dir", is_dir)
    yield s
    s.release()
    mp.undo()
    deadline = time.monotonic() + 5
    while library_io.stuck_calls() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert library_io.stuck_calls() == 0


# ---- library_io.run --------------------------------------------------------


async def test_run_gives_up_on_a_call_that_hangs_without_blocking_the_loop(monkeypatch):
    monkeypatch.setattr(library_io, "STALL_TIMEOUT_S", 0.2)
    answer = threading.Event()
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    ticker = asyncio.create_task(tick())
    try:
        with pytest.raises(library_scan.LibraryUnreachable) as exc_info:
            await library_io.run("/mnt/nas/Books", answer.wait)
        assert exc_info.value.detail == "The library folder /mnt/nas/Books isn't answering (network share?)"
        assert ticks > 5  # the loop kept running meanwhile
        assert library_io.stuck_calls() == 1
    finally:
        ticker.cancel()
        answer.set()
    for _ in range(100):
        if not library_io.stuck_calls():
            break
        await asyncio.sleep(0.01)
    assert library_io.stuck_calls() == 0


async def test_run_lets_a_slow_job_go_on_while_it_shows_progress(monkeypatch):
    monkeypatch.setattr(library_io, "STALL_TIMEOUT_S", 0.2)

    def slow(*, progress):
        for _ in range(8):
            time.sleep(0.05)
            progress()
        return "done"

    assert await library_io.run("/books", slow, progress=True) == "done"


async def test_run_turns_a_dropped_share_into_unreachable_and_leaves_other_errors():
    def dropped():
        raise OSError(errno.ENOTCONN, "Transport endpoint is not connected")

    def missing():
        raise FileNotFoundError(errno.ENOENT, "No such file")

    with pytest.raises(library_scan.LibraryUnreachable):
        await library_io.run("/books", dropped)
    with pytest.raises(FileNotFoundError):
        await library_io.run("/books", missing)


async def test_run_fails_at_once_when_too_many_calls_are_stuck(monkeypatch):
    monkeypatch.setattr(library_io, "STALL_TIMEOUT_S", 0.05)
    monkeypatch.setattr(library_io, "MAX_STUCK", 2)
    answer = threading.Event()
    started = 0

    def stuck():
        nonlocal started
        started += 1
        answer.wait()

    try:
        for _ in range(2):
            with pytest.raises(library_scan.LibraryUnreachable):
                await library_io.run("/books", stuck)
        t0 = time.monotonic()
        with pytest.raises(library_scan.LibraryUnreachable):
            await library_io.run("/books", stuck)
        assert time.monotonic() - t0 < 0.05
        assert started == 2  # no third thread
    finally:
        answer.set()
    for _ in range(100):
        if not library_io.stuck_calls():
            break
        await asyncio.sleep(0.01)


# ---- POST /api/library/sync and GET /api/library/status ------------------------


async def test_sync_of_a_hung_share_is_a_503_and_the_api_keeps_answering(
    client, monkeypatch, share, tmp_path, fast_timeouts, hang, fake_extraction
):
    await _configure_library(client, monkeypatch, share, tmp_path)
    hang.on(share)

    sync = asyncio.create_task(client.post("/api/library/sync"))
    await asyncio.sleep(0.05)
    health = await asyncio.wait_for(client.get("/api/health"), timeout=2)
    assert health.status_code == 200
    assert not sync.done()

    r = await asyncio.wait_for(sync, timeout=5)
    assert r.status_code == 503
    assert r.json()["detail"] == f"The library folder {share} isn't answering (network share?)"
    status = (await client.get("/api/library/status")).json()
    assert status == {"reachable": False, "detail": r.json()["detail"]}
    await library_sync.stop_retry(client.app)


async def test_sync_of_a_dropped_share_is_a_503_not_a_500(
    client, monkeypatch, share, tmp_path, fast_timeouts, hang, fake_extraction
):
    await _configure_library(client, monkeypatch, share, tmp_path)
    hang.drop(share)

    r = await client.post("/api/library/sync")
    assert r.status_code == 503
    assert "isn't answering" in r.json()["detail"]
    await library_sync.stop_retry(client.app)


async def test_sync_resumes_when_the_share_answers_again(
    client, monkeypatch, share, tmp_path, fast_timeouts, hang, fake_extraction
):
    await _configure_library(client, monkeypatch, share, tmp_path)
    hang.drop(share)
    assert (await client.post("/api/library/sync")).status_code == 503
    assert (await client.get("/api/library/status")).json()["reachable"] is False

    hang.release()
    for _ in range(100):
        if (await client.get("/api/library/status")).json()["reachable"]:
            break
        await asyncio.sleep(0.02)
    assert (await client.get("/api/library/status")).json() == {"reachable": True, "detail": None}
    docs = await _wait_until_all_ready(client)
    assert {d["library_book_id"] for d in docs} == LIBRARY_BOOK_IDS


async def test_saving_a_hung_folder_in_settings_is_a_503(client, monkeypatch, share, tmp_path, fast_timeouts, hang):
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    hang.on(share)
    r = await asyncio.wait_for(client.put("/api/settings", json={"library_folder_path": str(share)}), timeout=5)
    assert r.status_code == 503
    assert "isn't answering" in r.json()["detail"]


# ---- startup ------------------------------------------------------------------


async def test_startup_does_not_wait_for_a_hung_library_folder(
    data_dir, monkeypatch, share, tmp_path, fast_timeouts, hang
):
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction)
    # Long enough that the startup sync is still waiting while we look.
    monkeypatch.setattr(library_io, "STALL_TIMEOUT_S", 1.0)

    from app.config import get_db_path
    from app.db import open_db

    seed_db = await open_db(get_db_path())
    await write(seed_db, "UPDATE settings SET library_folder_path = ? WHERE id = 1", (str(share),))
    await seed_db.close()
    hang.on(share)

    from app.main import app

    t0 = time.monotonic()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            health = await asyncio.wait_for(ac.get("/api/health"), timeout=2)
            assert health.status_code == 200
            assert time.monotonic() - t0 < 1.0  # didn't wait for the folder
            assert not app.state.library_sync_task.done()

            # The startup sync gives up, and says why.
            await asyncio.wait_for(app.state.library_sync_task, timeout=5)
            status = (await ac.get("/api/library/status")).json()
            assert status == {
                "reachable": False,
                "detail": f"The library folder {share} isn't answering (network share?)",
            }

            # And picks up once the share answers.
            hang.release()
            for _ in range(100):
                if (await ac.get("/api/library/status")).json()["reachable"]:
                    break
                await asyncio.sleep(0.02)
            assert (await ac.get("/api/library/status")).json()["reachable"] is True


async def test_startup_sync_says_it_gave_up_and_shutdown_stops_the_retry(
    data_dir, monkeypatch, share, tmp_path, fast_timeouts, hang, caplog
):
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction)

    from app.config import get_db_path
    from app.db import open_db

    seed_db = await open_db(get_db_path())
    await write(seed_db, "UPDATE settings SET library_folder_path = ? WHERE id = 1", (str(share),))
    await seed_db.close()
    hang.drop(share)

    from app.main import app

    with caplog.at_level("WARNING", logger="app.startup"):
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(app.state.library_sync_task, timeout=5)
            retry = app.state.library_retry_task
            assert not retry.done()
    assert retry.cancelled()
    gave_up = [r for r in caplog.records if r.name == "app.startup" and "gave up" in r.getMessage()]
    assert len(gave_up) == 1
    assert "isn't answering" in gave_up[0].getMessage()
    assert gave_up[0].exc_info is None  # a plain line, no traceback
