"""SSE: uploading a doc and subscribing to its event stream yields
`extract.done` (or, if extraction fails on this machine, `extract.failed`,
surfaced so the test failure is legible).

See `tests/conftest.py::read_sse` for why these drive the ASGI app
directly instead of going through `httpx.AsyncClient`/`TestClient`: both
buffer the whole response before returning, which never happens for a
stream that's meant to stay open indefinitely.
"""

from __future__ import annotations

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
    status, _events = await read_sse(client.app, "/api/events", max_events=0, timeout=2.0)
    assert status == 200
