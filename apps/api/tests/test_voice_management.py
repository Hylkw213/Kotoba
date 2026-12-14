"""`/api/engines/{id}/voices/...` install/delete/blend proxy routes."""

from __future__ import annotations

import json

import httpx

from app.config import EngineConfig
from tests.fake_engine import FakeEngine
from tests.test_engines_router import _stop_background_poller

ENGINE_ID = "fake-vm-engine"
BASE = "http://fake-vm-engine:9000"


class VoiceEngine:
    """Wraps a FakeEngine, adding the voice-management routes."""

    def __init__(self) -> None:
        self.fake = FakeEngine(ENGINE_ID, BASE)
        self.fake.voices = [
            {"id": "af_heart", "name": "Heart", "language": "en-US", "gender": "female", "installed": True, "removable": False},
            {"id": "af_bella", "name": "Bella", "language": "en-US", "gender": "female", "installed": False},
            {"id": "af_blend_1", "name": "Mine", "language": "en-US", "gender": "female", "installed": True,
             "removable": True, "blend": [{"voice": "af_heart", "weight": 0.5}, {"voice": "af_bella", "weight": 0.5}]},
        ]
        self.calls: list[tuple[str, str]] = []
        self.fail: tuple[int, str] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if self.fake.unreachable:
            raise httpx.ConnectError("down", request=request)
        if method != "GET" and path.startswith("/voices"):
            self.calls.append((method, path))
            if self.fail:
                return httpx.Response(self.fail[0], json={"detail": self.fail[1]})
            parts = path.strip("/").split("/")
            if method == "POST" and parts[1] == "blends":
                body = json.loads(request.content)
                v = {"id": "af_blend_2", "name": body["name"], "language": "en-US", "gender": "female",
                     "installed": True, "removable": True, "blend": body["components"]}
                self.fake.voices.append(v)
                return httpx.Response(201, json=v)
            if method == "POST":
                v = next(v for v in self.fake.voices if v["id"] == parts[1])
                v["installed"] = True
                return httpx.Response(200, json=v)
            self.fake.voices = [v for v in self.fake.voices if v["id"] != parts[1]]
            return httpx.Response(204)
        return self.fake.handle(request)


def _swap(client) -> VoiceEngine:
    eng = VoiceEngine()
    mgr = client.app.state.engines
    _stop_background_poller(mgr)
    mgr._client = mgr._client.__class__(
        timeout=mgr._client.timeout, transport=httpx.MockTransport(eng.handler)
    )
    mgr.configs = {ENGINE_ID: EngineConfig(id=ENGINE_ID, display_name=ENGINE_ID, url=eng.fake.base_url, coresident=False)}
    mgr._cache = {}
    return eng


async def _set_default(client, voice_id):
    await client.app.state.db.execute(
        "UPDATE settings SET default_engine_id = ?, default_voice_id = ? WHERE id = 1", (ENGINE_ID, voice_id)
    )
    await client.app.state.db.commit()


async def _add_doc(client, doc_id, voice_id, deleted_at=None):
    db = client.app.state.db
    await db.execute(
        "INSERT INTO documents (id, title, filename, created_at, engine_id, voice_id, deleted_at)"
        " VALUES (?, 't', 'f.pdf', '2026-01-01T00:00:00', ?, ?, ?)",
        (doc_id, ENGINE_ID, voice_id, deleted_at),
    )
    await db.commit()


async def test_install_proxies_and_refreshes_cache(client):
    eng = _swap(client)
    await client.get("/api/engines")  # prime cache
    r = await client.post(f"/api/engines/{ENGINE_ID}/voices/af_bella/install")
    assert r.status_code == 200 and r.json()["installed"] is True
    assert ("POST", "/voices/af_bella/install") in eng.calls
    entry = (await client.get("/api/engines")).json()[0]
    bella = next(v for v in entry["voices"] if v["id"] == "af_bella")
    assert bella.get("installed", True) is True
    assert "supports_voice_management" in entry and "supports_blends" in entry


async def test_install_publishes_engine_status(client):
    _swap(client)
    mgr = client.app.state.engines
    await client.get("/api/engines")
    published = []
    orig = mgr.bus.publish

    async def spy(topic, event, payload):
        published.append(event)
        return await orig(topic, event, payload)

    mgr.bus.publish = spy
    await client.post(f"/api/engines/{ENGINE_ID}/voices/af_bella/install")
    # deleting a blend changes the voice list, so a status event must go out
    published.clear()
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_blend_1")
    assert r.status_code == 204
    assert "engine.status" in published


async def test_unknown_engine_404(client):
    _swap(client)
    assert (await client.post("/api/engines/nope/voices/x/install")).status_code == 404
    assert (await client.delete("/api/engines/nope/voices/x")).status_code == 404
    r = await client.post("/api/engines/nope/voices/blends", json={"name": "a", "components": []})
    assert r.status_code == 404


async def test_engine_errors_pass_through(client):
    eng = _swap(client)
    for status in (400, 404, 409, 501, 502):
        eng.fail = (status, f"boom {status}")
        r = await client.post(f"/api/engines/{ENGINE_ID}/voices/af_bella/install")
        assert r.status_code == status and r.json()["detail"] == f"boom {status}"


async def test_create_blend(client):
    eng = _swap(client)
    body = {"name": "Mix", "components": [{"voice": "af_heart", "weight": 1}, {"voice": "af_bella", "weight": 2}]}
    r = await client.post(f"/api/engines/{ENGINE_ID}/voices/blends", json=body)
    assert r.status_code == 201 and r.json()["name"] == "Mix"
    assert ("POST", "/voices/blends") in eng.calls
    ids = [v["id"] for v in (await client.get("/api/engines")).json()[0]["voices"]]
    assert "af_blend_2" in ids


async def test_create_blend_empty_name_rejected(client):
    _swap(client)
    r = await client.post(f"/api/engines/{ENGINE_ID}/voices/blends", json={"name": "", "components": []})
    assert r.status_code == 422


async def test_delete_default_voice_409(client):
    eng = _swap(client)
    await _set_default(client, "af_bella")
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_bella")
    assert r.status_code == 409 and "default" in r.json()["detail"]
    assert not eng.calls


async def test_delete_blend_used_by_book_409_but_trashed_ignored(client):
    eng = _swap(client)
    await _set_default(client, "af_heart")
    await _add_doc(client, "d1", "af_blend_1")
    await _add_doc(client, "d2", "af_blend_1")
    await _add_doc(client, "d3", "af_blend_1", deleted_at="2026-01-02T00:00:00")
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_blend_1")
    assert r.status_code == 409 and "2 books" in r.json()["detail"]
    assert not eng.calls
    await client.app.state.db.execute("UPDATE documents SET deleted_at = '2026-01-02' WHERE id IN ('d1','d2')")
    await client.app.state.db.commit()
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_blend_1")
    assert r.status_code == 204
    assert ("DELETE", "/voices/af_blend_1") in eng.calls


async def test_delete_preset_used_by_book_allowed(client):
    eng = _swap(client)
    await _set_default(client, "af_heart")
    await _add_doc(client, "d1", "af_bella")
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_bella")
    assert r.status_code == 204
    assert ("DELETE", "/voices/af_bella") in eng.calls


async def test_unreachable_engine_502(client):
    eng = _swap(client)
    eng.fake.set_unreachable(True)
    r = await client.post(f"/api/engines/{ENGINE_ID}/voices/af_bella/install")
    assert r.status_code == 502


async def test_voice_ids_cant_break_or_escape_the_engine_path(client):
    """docs/chaos-findings-2026-12-14.md F-10: a control character in a voice
    id made httpx raise InvalidURL (a 500); `?`, `#` or `..` could reach
    another engine route. Control characters are a 404, the rest is quoted."""
    eng = _swap(client)
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/a%08b")
    assert r.status_code == 404, r.text
    eng.fail = (404, "unknown voice")
    r = await client.post(f"/api/engines/{ENGINE_ID}/voices/..%3Funload/install")
    assert r.status_code == 404, r.text
    # One path segment, `?` included: not `/voices/..` with a query string.
    assert ("POST", "/voices/..?unload/install") in eng.calls
