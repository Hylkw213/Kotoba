"""SSE: uploading a doc and subscribing to its event stream yields
`extract.done` (or, if extraction fails on this machine, `extract.failed`,
surfaced so the test failure is legible).

See `tests/conftest.py::read_sse` for why these drive the ASGI app
directly instead of going through `httpx.AsyncClient`/`TestClient`: both
buffer the whole response before returning, which never happens for a
stream that's meant to stay open indefinitely.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.conftest import OUTLINE_PDF, read_sse


async def test_doc_events_stream_yields_extract_done(client):
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    status, events = await read_sse(
        client.app,
        f"/api/docs/{doc_id}/events",
        stop_events={"extract.done", "extract.failed"},
        timeout=30.0,
    )

    seen = [e for e, _ in events]
    assert status == 200
    assert "extract.done" in seen, events


async def test_global_events_stream_connects(client):
    # The stream sends nothing until an event is published, so read it
    # concurrently with a publisher that retries until the subscriber is up.
    from app.services.events import GLOBAL_TOPIC

    async def publish_until_cancelled():
        while True:
            await client.app.state.bus.publish(GLOBAL_TOPIC, "ping", {"n": 1})
            await asyncio.sleep(0.05)

    publisher = asyncio.create_task(publish_until_cancelled())
    try:
        status, events = await read_sse(client.app, "/api/events", stop_events={"ping"}, timeout=5.0)
    finally:
        publisher.cancel()
    assert status == 200
    # engine.status etc. may legitimately arrive before our ping.
    assert "ping" in [name for name, _ in events]


async def test_full_queue_never_drops_terminal_events():
    from app.services.events import EventBus

    bus = EventBus()
    sub = await bus.subscribe("t")
    await bus.publish("t", "extract.done", {"n": 0})
    for i in range(sub.queue.maxsize + 20):
        await bus.publish("t", "extract.progress", {"n": i})
    await bus.publish("t", "export.done", {})
    names = []
    while not sub.queue.empty():
        names.append(sub.queue.get_nowait()[0])
    assert len(names) == sub.queue.maxsize
    assert names[0] == "extract.done"
    assert names[-1] == "export.done"


async def test_a_stream_ends_when_the_api_shuts_down():
    """Or quitting with the window open waits ten seconds, then kills the api."""
    from app.services import shutdown
    from app.services.events import EventBus, sse_stream

    bus = EventBus()
    try:
        stream = sse_stream(bus, "*")
        # Something at once: the headers leave with it, so a window that
        # reconnects knows it is back.
        assert await asyncio.wait_for(anext(stream), 1) == ": connected\n\n"
        waiting = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.05)
        shutdown.mark_shutting_down()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(waiting, 1)
        with pytest.raises(StopAsyncIteration):  # one opened after it
            late = sse_stream(bus, "*")
            await asyncio.wait_for(anext(late), 1)
            await asyncio.wait_for(anext(late), 1)
        assert not bus._subscribers and not shutdown._on_shutdown
    finally:
        shutdown.reset()
