"""`app/startup.py`: what is started is stopped again, also when the start
fails halfway."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import pytest

from app import startup
from app.main import app
from app.services import audio_store, shutdown
from tests.dbwrite import write



@pytest.mark.parametrize("fails", ["_start_engines", "_start_scheduler", "_go_on_with_work", "_start_upkeep"])
async def test_a_failed_start_stops_what_was_running(data_dir, monkeypatch, fails):
    stopped = []

    def spy(cls, name):
        real = getattr(cls, name)

        async def call(self):
            stopped.append(cls.__name__)
            await real(self)
        monkeypatch.setattr(cls, name, call)

    from app.db import Database

    spy(Database, "close")
    spy(startup.EngineManager, "stop")
    spy(startup.Scheduler, "stop")

    async def boom(*_):
        raise RuntimeError("no")

    monkeypatch.setattr(startup, fails, boom)
    with pytest.raises(RuntimeError, match="no"):
        async with app.router.lifespan_context(app):
            pytest.fail("it started")
    order = ["Scheduler", "EngineManager", "Database"]
    assert stopped == order[{"_start_engines": 2, "_start_scheduler": 1}.get(fails, 0):]
    assert shutdown.is_shutting_down()



def test_a_failed_start_ends_the_process(tmp_path):
    """The database's threads kept it alive for good: a window that never opens."""
    code = """
import asyncio
from app import startup
from app.main import app
async def boom(*_): raise RuntimeError("no engines today")
startup.EngineManager.start = boom
async def go():
    async with app.router.lifespan_context(app): pass
asyncio.run(go())
"""
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
        env={**os.environ, "DATA_DIR": str(tmp_path)},
    )
    assert done.returncode == 1 and "no engines today" in done.stderr


async def test_the_sound_quality_is_known_before_anything_makes_audio(data_dir, monkeypatch):
    async with app.router.lifespan_context(app):
        await write(app.state.db, "UPDATE settings SET opus_bitrate_kbps = 48 WHERE id = 1")
    monkeypatch.setattr(audio_store, "_opus_bitrate", None)
    seen = []
    real = startup.Scheduler.start

    async def start(self):
        seen.append(audio_store.current_opus_bitrate())
        await real(self)

    monkeypatch.setattr(startup.Scheduler, "start", start)
    async with app.router.lifespan_context(app):
        pass
    assert seen == ["48k"]


async def test_nothing_writes_to_the_database_after_it_closed(data_dir):
    from app.services.background import start_task

    ended = []

    async def saves(db):
        try:
            await asyncio.sleep(60)
        finally:
            ended.append((await (await db.execute("SELECT 1")).fetchone())[0])

    async with app.router.lifespan_context(app):
        start_task(saves(app.state.db))
        await asyncio.sleep(0)
    assert ended == [1]
