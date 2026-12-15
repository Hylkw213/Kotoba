"""Fixtures for chaos tests that need the whole app talking to an engine:
the HTTP fake engine (`fake_engine_server.py`) runs in a background thread
on a free port and the app is pointed at it through `ENGINE_URL_KOKORO`,
the same way the desktop app configures a real engine."""

from __future__ import annotations

import asyncio
import threading
import time

import httpx
import pytest
import pytest_asyncio
import uvicorn


@pytest.fixture
def live_engine(monkeypatch):
    from tests.chaos import fake_engine_server

    monkeypatch.setattr(fake_engine_server, "DELAY_S", 0.15)
    # fresh state per test (the module-level engine is shared)
    fake_engine_server.engine.synth_calls.clear()
    config = uvicorn.Config(fake_engine_server.app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not (server.started and server.servers):
        assert time.monotonic() < deadline, "fake engine server didn't start"
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    monkeypatch.setenv("KOTOBA_ENGINES", "kokoro")
    monkeypatch.setenv("ENGINE_URL_KOKORO", f"http://127.0.0.1:{port}")
    yield fake_engine_server.engine
    server.should_exit = True
    thread.join(5)


@pytest_asyncio.fixture
async def chaos_client(data_dir, live_engine, monkeypatch):
    from app.services import scheduler as tunables

    for name, value in {"IDLE_POLL_S": 0.05, "ENGINE_BACKOFF_BASE_S": 0.05, "ENGINE_BACKOFF_CAP_S": 0.2,
                        "REARM_BASE_DELAY_S": 0.05, "REARM_CAP_DELAY_S": 0.2}.items():
        monkeypatch.setattr(tunables, name, value)
    from app.main import app

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", timeout=30) as ac:
            ac.app = app
            ac.engine = live_engine
            yield ac


async def wait_until(pred, timeout: float = 60.0, interval: float = 0.1):
    """Awaits the async predicate until it returns something truthy."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = await pred()
        if v:
            return v
        await asyncio.sleep(interval)
    return await pred()
