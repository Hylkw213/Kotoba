"""A voice model whose first words fail on the graphics card lets go of it, or
its memory there stays taken while the api counts it as not loaded.

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/common/tests/test_failed_load.py
"""

from __future__ import annotations

import os
import sys
import time
import types
import weakref

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common import align, hf_download, server  # noqa: E402
from common.server import create_app  # noqa: E402

from test_voice_model_engines import kitten, voxcpm, zonos  # noqa: E402

ENGINES = {"kitten": kitten, "zonos": zonos, "voxcpm": voxcpm}


@pytest.fixture
def card(monkeypatch, tmp_path):
    """The three engines with a stand-in for torch and for their models.
    `models`: weak references to those that were loaded. `freed`: whether the
    last one was gone, each time the card's cache was emptied."""
    card = types.SimpleNamespace(models=[], freed=[])

    class Model:
        config = {"voices": {"en": [{"name": "Grace", "key": "grace", "description": "x (female)"}]}}

        def __init__(self, *_args, **_kwargs) -> None:
            self.itself = self  # as in a real one: only the garbage collector frees it
            card.models.append(weakref.ref(self))

        def to(self, _device):
            return self

        def eval(self):
            return self

    def load_kitten(self, _progress):
        self.device = "cuda"
        return Model()

    torch = types.ModuleType("torch")
    torch.float32, torch.version = "f32", types.SimpleNamespace(hip=None)
    torch.cuda = types.SimpleNamespace(
        is_available=lambda: True, memory_reserved=lambda: 0, memory_allocated=lambda: 0,
        empty_cache=lambda: card.freed.append(not card.models or card.models[-1]() is None),
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(
        sys.modules, "transformers",
        types.SimpleNamespace(AutoModel=types.SimpleNamespace(from_pretrained=Model)),
    )
    monkeypatch.setenv("ENGINE_DEVICE", "cuda")
    monkeypatch.setattr(server.rocm, "use_standard_attention", lambda: None)
    monkeypatch.setattr(server.logger, "exception", lambda *_args: None)  # pytest would keep the traceback
    monkeypatch.setattr(align, "preload", lambda: None)
    monkeypatch.setattr(hf_download, "snapshot", lambda *_args, **_kwargs: str(tmp_path))
    monkeypatch.setattr(voxcpm, "_import_voxcpm", lambda: types.SimpleNamespace(from_pretrained=Model))
    monkeypatch.setattr(kitten, "install_espeak_cli", lambda: None)
    monkeypatch.setattr(kitten.Backend, "_load_gpu", load_kitten)
    monkeypatch.setattr(kitten.Backend, "voices", lambda self: [])
    return card


def _load(client: TestClient) -> dict:
    client.post("/load")
    end = time.monotonic() + 10
    while (health := client.get("/health").json())["status"] == "loading":
        assert time.monotonic() < end
        time.sleep(0.01)
    return health


@pytest.mark.parametrize("engine", list(ENGINES))
def test_failed_first_words_let_go_of_the_model(card, monkeypatch, engine):
    backend, fails = ENGINES[engine].Backend, [True]

    def synth(self, *_args, **_kwargs):
        model = self._model  # noqa: F841 -- in the traceback, as with a real one
        if fails:
            raise RuntimeError("HIP out of memory")

    monkeypatch.setattr(backend, "synth", synth)
    client = TestClient(create_app(backend()), base_url="http://127.0.0.1")

    health = _load(client)
    assert (health["status"], health["loaded"], health["error"]) == ("error", False, "HIP out of memory")
    assert card.models[0]() is None and card.freed[-1]

    fails.clear()
    health = _load(client)
    assert (health["status"], health["loaded"], health["device"]) == ("ready", True, "cuda")
