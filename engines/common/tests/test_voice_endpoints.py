"""Server endpoint tests for voice management with a fake backend.

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/common/tests/test_voice_endpoints.py
"""

from __future__ import annotations

import os
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.backend import EngineBackend, VoiceManagementError  # noqa: E402
from common.schemas import InfoResponse, Voice  # noqa: E402
from common.server import create_app  # noqa: E402


def _info(manage: bool) -> InfoResponse:
    return InfoResponse(
        engine_id="fake", display_name="Fake", version="0", license="MIT", max_chars=300,
        supports_speed=True, timing_source="none", coresident=True,
        sample_rate=24000, supports_voice_management=manage, supports_blends=manage,
    )


class _Plain(EngineBackend):
    engine_id = "fake"

    def info(self): return _info(False)
    def voices(self): return [Voice(id="a", name="A")]
    def load(self, cb): pass
    def unload(self): pass
    def synth(self, *a, **k): raise NotImplementedError


class _Managing(_Plain):
    def info(self): return _info(True)

    def install_voice(self, vid):
        if vid == "bad":
            raise VoiceManagementError(502, "download failed")
        return Voice(id=vid, name=vid, installed=True)

    def delete_voice(self, vid):
        raise VoiceManagementError(409, "protected")

    def create_blend(self, name, components, try_out=False):
        return Voice(id="af_blend_00", name=name, blend=components, removable=True)


def test_defaults_501_and_old_voice_shape():
    c = TestClient(create_app(_Plain()), base_url="http://127.0.0.1")
    assert c.get("/info").json()["supports_voice_management"] is False
    v = c.get("/voices").json()[0]
    assert v["installed"] is True and v["blend"] is None and v["removable"] is False
    assert c.post("/voices/a/install").status_code == 501
    assert c.delete("/voices/a").status_code == 501
    r = c.post("/voices/blends", json={"name": "n", "components": []})
    assert r.status_code == 501


def test_endpoints_map_status_codes():
    c = TestClient(create_app(_Managing()), base_url="http://127.0.0.1")
    assert c.post("/voices/x/install").json()["installed"] is True
    r = c.post("/voices/bad/install")
    assert (r.status_code, r.json()["detail"]) == (502, "download failed")
    assert c.delete("/voices/x").status_code == 409
    r = c.post("/voices/blends", json={"name": "Mix", "components": [
        {"voice": "a", "weight": 1}, {"voice": "b", "weight": 2}]})
    assert r.status_code == 201 and r.json()["blend"][1]["weight"] == 2


def test_align_times_audio_made_before(monkeypatch):
    import numpy as np

    from common import align
    from common.audio import pcm16_to_wav_b64

    body = {"text": "Hallo daar", "language": "nl", "audio_wav_b64": pcm16_to_wav_b64(np.zeros(24000, np.int16), 24000)}
    monkeypatch.setattr(align, "is_here", lambda: False)
    assert TestClient(create_app(_Plain()), base_url="http://127.0.0.1").post("/align", json=body).status_code == 501

    class Aligned(_Plain):
        def info(self): return _info(False).model_copy(update={"timing_source": "aligned"})

    monkeypatch.setattr(align, "recognize", lambda *_: [])
    c = TestClient(create_app(Aligned()), base_url="http://127.0.0.1")
    assert [w["w"] for w in c.post("/align", json=body).json()["words"]] == ["Hallo", "daar"]
    assert c.post("/align", json={**body, "audio_wav_b64": "x"}).status_code == 400
