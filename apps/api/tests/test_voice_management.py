"""`/api/engines/{id}/voices/...` install/delete/blend proxy routes."""

from __future__ import annotations

import base64
import io
import json
import shutil
import struct
import subprocess
import wave

import httpx
import pytest

from app.services.engines import EngineUnreachableError, EngineVramWaitError
from app.config import EngineConfig
from tests.fake_engine import FakeEngine
from tests.test_engines_router import _stop_background_poller
from tests.dbwrite import write

requires_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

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
    await write(
        client.app.state.db,
        "UPDATE settings SET default_engine_id = ?, default_voice_id = ? WHERE id = 1", (ENGINE_ID, voice_id)
    )


async def _add_doc(client, doc_id, voice_id, deleted_at=None):
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, created_at, engine_id, voice_id, deleted_at)"
        " VALUES (?, 't', 'f.pdf', '2026-01-01T00:00:00', ?, ?, ?)",
        (doc_id, ENGINE_ID, voice_id, deleted_at),
    )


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


@pytest.mark.parametrize("weight", ["NaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("path", ["/voices/blends", "/voices/blends/try"])
async def test_blend_weight_not_finite_422(client, path, weight):
    eng = _swap(client)
    # json= can't send NaN (httpx writes strict JSON), so send the text as is.
    body = '{"name": "Mix", "components": [{"voice": "af_heart", "weight": %s}, {"voice": "af_bella", "weight": 1}]}' % weight
    r = await client.post(f"/api/engines/{ENGINE_ID}{path}", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 422
    assert not any(c[1].startswith("/voices/blends") for c in eng.calls)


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
    await write(client.app.state.db, "UPDATE documents SET deleted_at = '2026-01-02' WHERE id IN ('d1','d2')")
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_blend_1")
    assert r.status_code == 204
    assert ("DELETE", "/voices/af_blend_1") in eng.calls


@pytest.mark.parametrize("where", ["parts", "pending", "loose"])
async def test_delete_blend_used_by_a_stretch_409_but_trashed_ignored(client, where):
    """#216: a stretch of a book in a blend (mixed voices), made or still to
    make, counts as a use of it too."""
    from app.config import get_docs_dir

    eng = _swap(client)
    await _set_default(client, "af_heart")
    state = {"parts": {}, "pending": {}, "loose": []}
    if where == "loose":
        state["loose"] = [["hash", ENGINE_ID, "af_blend_1"]]
    else:
        state[where] = {"c1": [ENGINE_ID, "af_blend_1"]}
    for doc_id in ("d1", "d2"):
        await _add_doc(client, doc_id, "af_heart")
        mix = get_docs_dir() / doc_id / "audio" / "mix.json"
        mix.parent.mkdir(parents=True, exist_ok=True)
        mix.write_text(json.dumps(state))
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_blend_1")
    assert r.status_code == 409 and r.json()["detail"].startswith("This voice is used by parts of 2 books.")
    await write(client.app.state.db, "UPDATE documents SET deleted_at = '2026-01-02' WHERE id = 'd2'")
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_blend_1")
    assert r.status_code == 409 and r.json()["detail"].startswith("This voice is used by part of a book.")
    assert not eng.calls
    await write(client.app.state.db, "UPDATE documents SET deleted_at = '2026-01-02' WHERE id = 'd1'")
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/af_blend_1")
    assert r.status_code == 204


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


async def test_design_take_loads_the_engine_and_saving_lists_the_voice(client):
    eng = _swap(client)
    seen = []

    def handler(request):
        path = request.url.path
        if request.method == "POST" and path.startswith("/voices/designs"):
            body = json.loads(request.content)
            seen.append((path, body, eng.fake.loaded))
            if path.endswith("/takes"):
                return httpx.Response(200, json={"take_id": "t1", "audio_wav_b64": "", "sample_rate": 48000, "duration_s": 1})
            v = {"id": "en-US_design-1", "name": body["name"], "made": "design", "removable": True}
            eng.fake.voices.append(v)
            return httpx.Response(201, json=v)
        return eng.handler(request)

    mgr = client.app.state.engines
    mgr._client = mgr._client.__class__(transport=httpx.MockTransport(handler))
    url = f"/api/engines/{ENGINE_ID}/voices/designs"
    r = await client.post(f"{url}/takes", json={"description": "old man", "language": "en-US"})
    assert r.status_code == 200 and r.json()["take_id"] == "t1"
    assert seen[0] == ("/voices/designs/takes", {"description": "old man", "language": "en-US"}, True)
    r = await client.post(url, json={"take_id": "t1", "name": "Opa"})
    assert r.status_code == 201
    listed = (await client.get("/api/engines")).json()[0]["voices"]
    assert next(v for v in listed if v["id"] == "en-US_design-1")["made"] == "design"
    # A book reads with it: not deletable.
    await _add_doc(client, "d1", "en-US_design-1")
    r = await client.delete(f"/api/engines/{ENGINE_ID}/voices/en-US_design-1")
    assert r.status_code == 409 and "This voice is used by a book" in r.json()["detail"]


async def test_design_take_rejects_bad_input_and_an_unreachable_engine(client):
    eng = _swap(client)
    url = f"/api/engines/{ENGINE_ID}/voices/designs/takes"
    assert (await client.post(url, json={"description": "x", "language": "en-US"})).status_code == 422
    eng.fake.unreachable = True
    r = await client.post(url, json={"description": "old man", "language": "en-US"})
    assert r.status_code == 503


@requires_ffmpeg
async def test_clone_sends_the_engine_a_short_mono_wav(client, tmp_path):
    eng = _swap(client)
    seen = []

    def handler(request):
        if request.url.path == "/voices/clones":
            seen.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "nl_clone-1", "name": "Me"})
        return eng.handler(request)

    mgr = client.app.state.engines
    mgr._client = mgr._client.__class__(transport=httpx.MockTransport(handler))
    url = f"/api/engines/{ENGINE_ID}/voices/clones"
    # 2 s of silence, then 25 s of sound, in stereo, with the index at the end.
    clip = tmp_path / "memo.m4a"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=300:duration=25", "-af", "adelay=2000:all=1",
         "-ac", "2", str(clip)], check=True,
    )  # fmt: skip
    data = {"name": "Me", "language": "nl"}
    r = await client.post(url, data=data, files={"file": ("memo.m4a", clip.read_bytes())})
    assert r.status_code == 201 and r.json()["id"] == "nl_clone-1"
    assert (seen[0]["name"], seen[0]["language"]) == ("Me", "nl")
    with wave.open(io.BytesIO(base64.b64decode(seen[0]["audio_wav_b64"]))) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getnframes() / w.getframerate()) == (1, 2, 20)
        assert max(abs(x) for (x,) in struct.iter_unpack("<h", w.readframes(2400))) > 1000  # no silence first
    r = await client.post(url, data=data, files={"file": ("notes.txt", b"not audio")})
    assert r.status_code == 400 and "No sound" in r.json()["detail"]
    assert (await client.post(url, data={"name": "", "language": "nl"}, files={"file": ("a", b"a")})).status_code == 422


async def test_pace_is_passed_on_and_checked(client):
    eng = _swap(client)
    url = f"/api/engines/{ENGINE_ID}/voices/paces"
    assert (await client.post(url, json={"name": "x", "voice": "af_heart", "pace": "warp"})).status_code == 422
    eng.fail = (400, "can't change the pace in Korean")
    r = await client.post(url, json={"name": "x", "voice": "ko_Minjun", "pace": "slow"})
    assert r.status_code == 400 and "Korean" in r.json()["detail"]
    assert ("POST", "/voices/paces") in eng.calls


async def test_trying_a_blend_returns_audio_and_saves_nothing(client):
    eng = _swap(client)
    sent = []

    def handler(request):
        if request.url.path == "/voices/blends":
            sent.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "af_try_1", "name": "Try", "language": "en-US"})
        if request.url.path == "/synthesize":
            sent.append(json.loads(request.content)["voice"])
        return eng.handler(request)

    mgr = client.app.state.engines
    mgr._client = mgr._client.__class__(transport=httpx.MockTransport(handler))
    parts = [{"voice": "af_heart", "weight": 1.0}, {"voice": "af_bella", "weight": 2.0}]
    r = await client.post(f"/api/engines/{ENGINE_ID}/voices/blends/try", json={"components": parts})
    assert r.status_code == 200 and r.json()["audio_wav_b64"]
    assert sent == [{"name": "", "components": parts, "try_out": True}, "af_try_1"]


@pytest.mark.parametrize(
    ("error", "status", "text"),
    [
        (EngineVramWaitError("waiting for VRAM (need 1034 MB, 0 MB free)"), 503, "video memory"),
        (EngineUnreachableError("engine 'kokoro' busy/loading"), 503, "Try again in a moment"),
        (httpx.ReadTimeout("slow"), 503, "Try again in a moment"),
    ],
)
async def test_a_sample_that_fails_says_what_to_do(client, monkeypatch, error, status, text):
    _swap(client)
    mgr = client.app.state.engines
    calls = []

    async def acquire(engine_id):
        calls.append(engine_id)
        raise error

    monkeypatch.setattr(mgr, "acquire", acquire)
    parts = [{"voice": "af_heart", "weight": 1.0}, {"voice": "af_bella", "weight": 2.0}]
    for r in (
        await client.post(f"/api/engines/{ENGINE_ID}/voices/blends/try", json={"components": parts}),
        await client.get(f"/api/engines/{ENGINE_ID}/voices/af_heart/preview.opus"),
    ):
        assert r.status_code == status and text in r.json()["detail"], r.text
    assert len(calls) == (2 if status == 503 and "video" in text else 4)


async def test_a_sample_is_made_again_when_a_book_took_the_card(client, monkeypatch):
    _swap(client)
    mgr = client.app.state.engines
    real, calls = mgr.synthesize, []

    async def synthesize(*args):
        calls.append(args)
        if len(calls) == 1:
            raise EngineUnreachableError("engine 'kokoro' busy/loading: not loaded")
        return await real(*args)

    monkeypatch.setattr(mgr, "synthesize", synthesize)
    r = await client.get(f"/api/engines/{ENGINE_ID}/voices/af_heart/preview.opus")
    assert r.status_code == 200 and len(calls) == 2
