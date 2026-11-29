from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

REPO_ROOT = Path(__file__).resolve().parents[3]
SAMPLES_DIR = REPO_ROOT / "samples"
OUTLINE_PDF = SAMPLES_DIR / "outline.pdf"
PAPER_PDF = SAMPLES_DIR / "paper.pdf"


@pytest.fixture(autouse=True)
def _hermetic_vram_sysfs(request, monkeypatch):
    """Never read the real /sys/class/drm: a busy host GPU would make the
    VRAM governor refuse loads in unrelated tests. Pin a nonexistent card so
    `VramReader.read()` returns None (governor disabled). test_vram.py
    exercises the reader itself and passes explicit cards / drm roots."""
    if request.module.__name__.rsplit(".", 1)[-1] == "test_vram":
        monkeypatch.delenv("GPU_SYSFS_CARD", raising=False)
    else:
        monkeypatch.setenv("GPU_SYSFS_CARD", "card-nonexistent")


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("DATA_DIR", str(d))
    return d


@pytest_asyncio.fixture
async def client(data_dir):
    """An httpx.AsyncClient wired to the app over ASGITransport, with the
    app's lifespan (DB open/migrate, process pool, engine poller) driven
    manually since ASGITransport doesn't run lifespan events on its own.
    """
    from app.main import app

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            ac.app = app  # exposed for read_sse below (needs the raw ASGI callable)
            yield ac


async def read_sse(
    app,
    path: str,
    *,
    max_events: int | None = None,
    stop_events: set[str] | None = None,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
) -> tuple[int | None, list[tuple[str, str]]]:
    """Drives `app` directly as an ASGI callable to read a (possibly
    never-ending) SSE stream, collecting `(event, data)` pairs.

    Why not `httpx.AsyncClient`/`ASGITransport` or `TestClient`: both
    buffer a request's *entire* response body internally before handing
    back a `Response` object (`ASGITransport.handle_async_request` does a
    single `await self.app(scope, receive, send)` and only returns once
    that resolves) — which never happens for a SSE stream that's meant to
    stay open indefinitely. Driving the ASGI callable ourselves lets us
    read messages as they're `send()`-flushed and cancel the app task once
    we've seen enough, which is exactly what a real client disconnecting
    would do.
    """
    path, _, query = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        # The security middleware (ADR 0029) requires a loopback Host.
        "headers": [(b"host", b"127.0.0.1")]
        + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "server": ("test", 80),
        "client": ("test", 123),
        "root_path": "",
    }
    sent: asyncio.Queue = asyncio.Queue()
    request_done = False

    async def receive():
        nonlocal request_done
        if request_done:
            await asyncio.sleep(3600)
        request_done = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        await sent.put(message)

    task = asyncio.create_task(app(scope, receive, send))
    status: int | None = None
    events: list[tuple[str, str]] = []
    try:
        while True:
            message = await asyncio.wait_for(sent.get(), timeout=timeout)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                text = message.get("body", b"").decode("utf-8")
                current_event = None
                for line in text.splitlines():
                    if line.startswith("event:"):
                        current_event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:") and current_event is not None:
                        events.append((current_event, line.split(":", 1)[1].strip()))
                if max_events is not None and len(events) >= max_events:
                    break
                if stop_events is not None and any(e in stop_events for e, _ in events):
                    break
    finally:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    return status, events
