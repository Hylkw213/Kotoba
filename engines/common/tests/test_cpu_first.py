"""From the CPU to the graphics card while it speaks (ADR 56).

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/common/tests/test_cpu_first.py
"""

from __future__ import annotations

import os
import sys
import threading
import time

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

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
