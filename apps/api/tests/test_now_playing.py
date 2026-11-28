"""`/api/phone/now-playing`: the phone reports playback, the web shows it."""

from __future__ import annotations

import asyncio
import json

from tests.conftest import read_sse

BODY = {
    "doc_id": "d1", "export_id": "e1", "title": "Book", "chapter_title": "Ch 1",
    "playing": True, "position_ms": 5000, "duration_ms": 60000, "speed": 1.25, "sentence_id": "b1:s3",
}


async def test_empty_by_default(client):
    r = await client.get("/api/phone/now-playing")
    assert r.status_code == 200 and r.json() is None


async def test_put_get_delete(client):
    r = await client.put("/api/phone/now-playing", json=BODY, headers={"X-Kotoba-Device-Name": "Pixel"})
    assert r.status_code == 200
    got = (await client.get("/api/phone/now-playing")).json()
    assert got["doc_id"] == "d1" and got["position_ms"] == 5000 and got["speed"] == 1.25
    assert got["device_name"] == "Pixel" and got["updated_at"]
    r = await client.delete("/api/phone/now-playing")
    assert r.status_code == 204
    assert (await client.get("/api/phone/now-playing")).json() is None


async def test_body_device_name_wins_over_header(client):
    await client.put(
        "/api/phone/now-playing",
        json={**BODY, "device_name": "  Hylkw's A72 "},
        headers={"X-Kotoba-Device-Name": "SM-A725F"},
    )
    assert (await client.get("/api/phone/now-playing")).json()["device_name"] == "Hylkw's A72"
    await client.put("/api/phone/now-playing", json={**BODY, "device_name": "x" * 300})
    assert len((await client.get("/api/phone/now-playing")).json()["device_name"]) == 100
    # blank body name falls back to the (url-encoded) header
    await client.put(
        "/api/phone/now-playing",
        json={**BODY, "device_name": " "},
        headers={"X-Kotoba-Device-Name": "SM%20A72"},
    )
    assert (await client.get("/api/phone/now-playing")).json()["device_name"] == "SM A72"


async def test_null_doc_clears_and_no_device_name(client):
    await client.put("/api/phone/now-playing", json=BODY)
    assert (await client.get("/api/phone/now-playing")).json()["device_name"] is None
    await client.put("/api/phone/now-playing", json={**BODY, "doc_id": None})
    assert (await client.get("/api/phone/now-playing")).json() is None


async def test_stale_playing_is_gone_but_paused_stays(client, monkeypatch):
    from app.routers import phone

    await client.put("/api/phone/now-playing", json=BODY)
    monkeypatch.setattr(phone, "STALE_PLAYING_S", -1.0)
    assert (await client.get("/api/phone/now-playing")).json() is None
    await client.put("/api/phone/now-playing", json={**BODY, "playing": False})
    assert (await client.get("/api/phone/now-playing")).json()["playing"] is False


async def test_validation(client):
    r = await client.put("/api/phone/now-playing", json={**BODY, "position_ms": -1})
    assert r.status_code == 422


async def test_changes_are_broadcast(client):
    async def mutate(method):
        await asyncio.sleep(0.5)
        await client.request(method, "/api/phone/now-playing", json=BODY if method == "PUT" else None)

    # Other global events (engine.status) may interleave, so stop on ours.
    task = asyncio.create_task(mutate("PUT"))
    status, events = await read_sse(client.app, "/api/events", stop_events={"now_playing"}, timeout=10.0)
    await task
    np = [json.loads(d) for e, d in events if e == "now_playing"]
    assert status == 200 and len(np) == 1 and np[0]["doc_id"] == "d1"

    task = asyncio.create_task(mutate("DELETE"))
    _, events = await read_sse(client.app, "/api/events", stop_events={"now_playing"}, timeout=10.0)
    await task
    np = [json.loads(d) for e, d in events if e == "now_playing"]
    assert np == [None]


# ---- Kotoba Connect (docs/kotoba-connect.md) ----


def _ev(events, name):
    return [json.loads(d) for e, d in events if e == name]


async def test_offset_s_roundtrip(client):
    await client.put("/api/phone/now-playing", json={**BODY, "offset_s": 3.2})
    assert (await client.get("/api/phone/now-playing")).json()["offset_s"] == 3.2
    await client.delete("/api/phone/now-playing")


async def test_desktop_now_playing_put_get_delete_and_event(client):
    assert (await client.get("/api/desktop/now-playing")).json() is None

    async def mutate():
        await asyncio.sleep(0.5)
        await client.put("/api/desktop/now-playing", json={**BODY, "offset_s": 1.5})

    task = asyncio.create_task(mutate())
    _, events = await read_sse(client.app, "/api/events", stop_events={"desktop_now_playing"}, timeout=10.0)
    await task
    got = _ev(events, "desktop_now_playing")
    assert got[0]["doc_id"] == "d1" and got[0]["offset_s"] == 1.5
    assert (await client.get("/api/desktop/now-playing")).json()["updated_at"]
    assert (await client.delete("/api/desktop/now-playing")).status_code == 204
    assert (await client.get("/api/desktop/now-playing")).json() is None


async def test_phone_command_409_when_not_connected(client):
    r = await client.post("/api/phone/command", json={"action": "pause"})
    assert r.status_code == 409 and r.json() == {"detail": "phone_not_connected"}
    assert (await client.get("/api/phone/remote-status")).json() == {"connected": False, "device_name": None}


async def test_desktop_command_is_broadcast(client):
    async def send():
        await asyncio.sleep(0.5)
        r = await client.post("/api/desktop/command", json={"action": "skip", "delta_ms": -15000})
        assert r.status_code == 202
        return r.json()["id"]

    task = asyncio.create_task(send())
    _, events = await read_sse(client.app, "/api/events", stop_events={"desktop_command"}, timeout=10.0)
    cid = await task
    cmd = _ev(events, "desktop_command")[0]
    assert cmd == {"action": "skip", "delta_ms": -15000, "id": cid}


async def test_command_validation(client):
    assert (await client.post("/api/desktop/command", json={"action": "explode"})).status_code == 422
    assert (await client.post("/api/desktop/command", json={"action": "chapter", "delta": 2})).status_code == 422


async def test_remote_stream_snapshot_commands_and_status(client):
    await client.put("/api/desktop/now-playing", json={**BODY, "doc_id": "dd"})

    async def drive():
        await asyncio.sleep(0.5)
        assert (await client.get("/api/phone/remote-status")).json() == {"connected": True, "device_name": "Pixel"}
        r = await client.post("/api/phone/command", json={"action": "seek", "position_ms": 9000})
        assert r.status_code == 202
        await client.put("/api/desktop/now-playing", json={**BODY, "doc_id": "d2"})
        return r.json()["id"]

    task = asyncio.create_task(drive())
    status, events = await read_sse(
        client.app, "/api/phone/remote", headers={"X-Kotoba-Device-Name": "Pixel"},
        stop_events={"command"}, timeout=10.0,
    )
    cid = await task
    assert status == 200
    snaps = _ev(events, "desktop_now_playing")
    assert snaps[0]["doc_id"] == "dd"
    assert _ev(events, "command") == [{"action": "seek", "position_ms": 9000, "id": cid}]
    # the stream is gone (read_sse cancelled it): disconnected again
    for _ in range(20):
        if not (await client.get("/api/phone/remote-status")).json()["connected"]:
            break
        await asyncio.sleep(0.1)
    assert (await client.get("/api/phone/remote-status")).json() == {"connected": False, "device_name": None}
    await client.delete("/api/desktop/now-playing")


async def test_remote_connect_and_disconnect_publish_phone_remote(client):
    release = asyncio.Event()

    async def remote():
        # Hold the stream open until released, then drop it (cancel).
        t = asyncio.create_task(read_sse(client.app, "/api/phone/remote", stop_events={"never"}, timeout=30.0))
        await release.wait()
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)

    async def start():
        await asyncio.sleep(0.5)
        return asyncio.create_task(remote())

    starter = asyncio.create_task(start())
    _, ev1 = await read_sse(client.app, "/api/events", stop_events={"phone_remote"}, timeout=10.0)
    assert _ev(ev1, "phone_remote")[0]["connected"] is True
    rtask = await starter

    async def drop():
        await asyncio.sleep(0.5)
        release.set()

    d = asyncio.create_task(drop())
    _, ev2 = await read_sse(client.app, "/api/events", stop_events={"phone_remote"}, timeout=10.0)
    await d
    await rtask
    assert _ev(ev2, "phone_remote")[0] == {"connected": False, "device_name": None}


async def test_remote_ping(client, monkeypatch):
    from app.routers import phone

    monkeypatch.setattr(phone, "PING_INTERVAL_S", 0.1)
    app = client.app
    chunks = []
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "headers": [(b"host", b"127.0.0.1")], "scheme": "http", "path": "/api/phone/remote",
        "raw_path": b"/api/phone/remote", "query_string": b"", "server": ("t", 80),
        "client": ("t", 1), "root_path": "",
    }
    q: asyncio.Queue = asyncio.Queue()

    async def receive():
        await asyncio.sleep(3600)

    task = asyncio.create_task(app(scope, receive, q.put))
    try:
        for _ in range(4):
            m = await asyncio.wait_for(q.get(), timeout=3)
            chunks.append(m.get("body", b"").decode())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert any(c.startswith(": ping") for c in chunks)


async def test_remote_status_name_prefers_query_then_now_playing(client):
    async def drive():
        await asyncio.sleep(0.5)
        assert (await client.get("/api/phone/remote-status")).json() == {
            "connected": True, "device_name": "Hylkw's A72"}
        r = await client.put("/api/phone/now-playing", json={**BODY, "doc_id": "d1", "device_name": "Renamed"})
        assert r.status_code == 200
        assert (await client.get("/api/phone/remote-status")).json()["device_name"] == "Renamed"
        await client.post("/api/phone/command", json={"action": "pause"})

    task = asyncio.create_task(drive())
    await read_sse(
        client.app, "/api/phone/remote?device_name=Hylkw%27s%20A72",
        headers={"X-Kotoba-Device-Name": "SM-A725F"}, stop_events={"command"}, timeout=10.0,
    )
    await task
    await client.delete("/api/phone/now-playing")
