"""From the CPU to the graphics card while it speaks (ADR 56).

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/common/tests/test_cpu_first.py
"""

from __future__ import annotations

import os
import sys
import threading
import time
import types
import weakref

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common import server  # noqa: E402
from common.server import create_app  # noqa: E402

from test_two_phase_synth import _FakeBackend  # noqa: E402


class _CpuFirst(_FakeBackend):
    def __init__(self, fails=False) -> None:
        super().__init__()
        self.first, self.fails = True, fails
        self.go = threading.Event()
        self.gpu_loads = self.unloads = 0

    def cpu_first(self) -> bool:
        return self.first

    def load_gpu(self):
        self.first = False
        self.gpu_loads += 1
        self.go.wait(10)
        if self.fails:
            raise RuntimeError("no memory")

        def switch() -> None:
            self.device = "cuda"

        return switch

    def unload(self) -> None:
        self.unloads += 1


def _until(check) -> None:
    end = time.monotonic() + 10
    while not check():
        assert time.monotonic() < end
        time.sleep(0.01)


def _loaded(backend):
    c = TestClient(create_app(backend), base_url="http://127.0.0.1")
    health = lambda: c.get("/health").json()  # noqa: E731
    c.post("/load")
    _until(lambda: health()["warm"])
    return c, health


TEXT = {"text": "x" * 40, "voice": "v1"}


def _speaks(c) -> bool:
    # Silence, so the server refuses it: but only after the forward pass.
    return "no audible audio" in c.post("/synthesize", json=TEXT).text


def test_it_speaks_while_the_graphics_card_loads():
    b = _CpuFirst()
    c, health = _loaded(b)
    assert (health()["device"], health()["cpu_first"]) == ("cpu", True)
    c.post("/gpu")
    c.post("/gpu")  # twice is once
    assert _speaks(c)
    assert (health()["device"], health()["status"]) == ("cpu", "ready")
    b.go.set()
    _until(lambda: health()["device"] == "cuda")
    assert health()["cpu_first"] is False and b.gpu_loads == 1
    c.post("/gpu")
    assert b.gpu_loads == 1


def test_it_stays_on_the_cpu_when_the_graphics_card_fails():
    b = _CpuFirst(fails=True)
    c, health = _loaded(b)
    b.go.set()
    c.post("/gpu")
    _until(lambda: b.gpu_loads == 1)
    assert _speaks(c)
    assert (health()["device"], health()["status"], health()["error"]) == ("cpu", "ready", None)


def test_an_unload_waits_for_the_move():
    b = _CpuFirst()
    c, health = _loaded(b)
    c.post("/gpu")
    _until(lambda: b.gpu_loads == 1)
    c.post("/unload")
    assert b.unloads == 0 and health()["loaded"]
    b.go.set()
    _until(lambda: not health()["loaded"])
    assert b.unloads == 1


def test_nothing_to_move_before_it_is_loaded_or_for_other_engines():
    b = _CpuFirst()
    TestClient(create_app(b), base_url="http://127.0.0.1").post("/gpu")
    assert b.gpu_loads == 0
    c, health = _loaded(_FakeBackend())
    c.post("/gpu")
    assert health()["status"] == "ready" and health()["cpu_first"] is False


def test_a_start_on_the_cpu_leaves_torch_alone(monkeypatch):
    asked = []
    monkeypatch.setattr(server.rocm, "use_standard_attention", lambda: asked.append(1))
    b = _CpuFirst()
    c, health = _loaded(b)
    assert asked == [], "it imports torch, which takes seconds"
    b.go.set()
    c.post("/gpu")
    _until(lambda: health()["device"] == "cuda")
    assert asked == [1]
    _loaded(_FakeBackend())
    assert asked == [1, 1]


def test_a_failed_move_gives_the_video_memory_back(monkeypatch):
    class Model:
        pass

    held = []

    class Cuda:
        emptied: list[bool] = []

        def is_available(self):
            return True

        def memory_reserved(self):
            return 0

        def empty_cache(self):
            # PyTorch can only give back what nothing refers to any more.
            self.emptied.append(held[0]() is None)

    class Fails(_CpuFirst):
        def load_gpu(self):
            model = Model()
            model.itself = model  # type: ignore[attr-defined] -- modules have such circles
            held.append(weakref.ref(model))
            return super().load_gpu()

    monkeypatch.setattr(server.rocm, "use_standard_attention", lambda: None)
    # pytest keeps what is logged, and with the traceback the model.
    monkeypatch.setattr(server.logger, "warning", lambda *a, **k: None)
    b = Fails(fails=True)
    c, health = _loaded(b)
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=Cuda()))
    b.go.set()
    c.post("/gpu")
    _until(lambda: Cuda.emptied)
    assert Cuda.emptied == [True]
    assert (health()["device"], health()["status"]) == ("cpu", "ready")


@pytest.mark.parametrize("fails", ["load", "first words"])
def test_a_load_that_fails_lets_go_of_the_model(monkeypatch, fails):
    """The api counts it as not loaded, and gives its memory to another voice."""
    held, seen = [], []

    class Model:
        pass

    class Broken(_CpuFirst):
        def load(self, progress_cb):
            self.first = False
            self.model = model = Model()
            model.itself = model  # type: ignore[attr-defined] -- modules have such circles
            held.append(weakref.ref(model))
            if fails == "load":
                raise RuntimeError("HIP out of memory")

        def synth(self, *args, **kwargs):
            model = self.model  # noqa: F841 -- in the traceback too
            raise RuntimeError("HIP out of memory")

        def unload(self):
            self.model = None

    def release():
        seen.append((held[0]() is None, health()["status"]))

    monkeypatch.setattr(server.rocm, "use_standard_attention", lambda: None)
    monkeypatch.setattr(server.vram, "release_cached", release)
    # pytest keeps what is logged, and with the traceback the model.
    monkeypatch.setattr(server.logger, "exception", lambda *a, **k: None)
    c = TestClient(create_app(Broken()), base_url="http://127.0.0.1")
    health = lambda: c.get("/health").json()  # noqa: E731
    c.post("/load")
    _until(lambda: health()["status"] != "loading")
    assert seen == [(True, "loading")]
    assert (health()["status"], health()["loaded"], health()["error"]) == ("error", False, "HIP out of memory")


def test_a_move_that_failed_can_be_tried_again(monkeypatch):
    class Full(_CpuFirst):
        def load_gpu(self):
            try:
                return super().load_gpu()
            except RuntimeError:
                self.first = True  # it may pass
                raise

    b = Full(fails=True)
    c, health = _loaded(b)
    importing = threading.Event()
    monkeypatch.setattr(server.rocm, "use_standard_attention", lambda: importing.wait(10))
    c.post("/gpu")
    assert health()["moving"] is True, "also before the backend knows"
    importing.set()
    b.go.set()
    _until(lambda: not health()["moving"])
    assert health()["cpu_first"] is True
    assert (health()["device"], health()["status"]) == ("cpu", "ready")
    b.fails = False
    c.post("/gpu")
    _until(lambda: health()["device"] == "cuda")
    assert b.gpu_loads == 2


def test_health_says_cpu_as_soon_as_it_starts_there_again():
    """With the graphics card as its device, the api waits for room on it."""

    class Again(_CpuFirst):
        def cpu_first(self) -> bool:
            self.device = "cpu"  # a minute after it couldn't start there
            return True

    b = Again()
    b.device = "cuda"
    health = TestClient(create_app(b), base_url="http://127.0.0.1").get("/health").json()
    assert (health["cpu_first"], health["device"]) == (True, "cpu")


def test_a_failed_start_on_the_cpu_goes_no_further_by_itself():
    """The api makes room on the graphics card before it asks again. Also when
    only the first words fail."""

    class Broken(_CpuFirst):
        def synth(self, *args, **kwargs):
            if self.first:
                raise RuntimeError("a damaged file")
            return super().synth(*args, **kwargs)

        def cpu_start_failed(self) -> bool:
            was, self.first = self.first, False
            return was

    b = Broken()
    c = TestClient(create_app(b), base_url="http://127.0.0.1")
    health = lambda: c.get("/health").json()  # noqa: E731
    c.post("/load")
    _until(lambda: not health()["cpu_first"] and health()["status"] != "loading")
    assert (health()["status"], health()["loaded"], health()["error"]) == ("idle", False, None)
    c.post("/load")
    _until(lambda: health()["warm"])
