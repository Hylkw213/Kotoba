"""`common.vram`: per-process VRAM from DRM fdinfo.

    uv run --python 3.12 --with pytest pytest engines/common/tests/test_vram.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.vram import fdinfo_vram_bytes  # noqa: E402


def _proc(tmp_path, files: dict[str, str]):
    d = tmp_path / "fdinfo"
    d.mkdir()
    for name, text in files.items():
        (d / name).write_text(text)
    return tmp_path


def test_sums_each_drm_client_once(tmp_path):
    proc = _proc(tmp_path, {
        "0": "pos:\t0\nflags:\t02\n",  # not a DRM fd
        "5": "drm-driver:\tamdgpu\ndrm-client-id:\t7\ndrm-memory-vram:\t1048576 KiB\n",
        "6": "drm-driver:\tamdgpu\ndrm-client-id:\t7\ndrm-memory-vram:\t1048576 KiB\n",  # same client
        "9": "drm-driver:\tamdgpu\ndrm-client-id:\t8\ndrm-memory-vram:\t512 MiB\n",
    })
    assert fdinfo_vram_bytes(proc) == (1024 + 512) * 1024 * 1024


def test_plain_bytes_and_unknown_units(tmp_path):
    proc = _proc(tmp_path, {
        "3": "drm-client-id:\t1\ndrm-memory-vram:\t4096\n",
        "4": "drm-client-id:\t2\ndrm-memory-vram:\t1 TiB\n",  # unknown unit: skipped
    })
    assert fdinfo_vram_bytes(proc) == 4096


def test_none_without_drm_clients(tmp_path):
    assert fdinfo_vram_bytes(_proc(tmp_path, {"0": "pos:\t0\n"})) is None
    assert fdinfo_vram_bytes(tmp_path / "missing") is None


class _FakeCuda:
    def __init__(self, reserved_mb, allocated_mb):
        self.reserved = reserved_mb * 1024 * 1024
        self.allocated = allocated_mb * 1024 * 1024
        self.emptied = 0

    def is_available(self):
        return True

    def memory_reserved(self):
        return self.reserved

    def memory_allocated(self):
        return self.allocated

    def empty_cache(self):
        self.emptied += 1


def _fake_torch(monkeypatch, cuda):
    import types

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=cuda))


def test_release_cached_over_only_past_the_limit(monkeypatch):
    from common.vram import release_cached_over

    cuda = _FakeCuda(reserved_mb=3000, allocated_mb=1500)  # 1500 MB cached
    _fake_torch(monkeypatch, cuda)
    assert release_cached_over(1536) is False and cuda.emptied == 0
    cuda.reserved = 8500 * 1024 * 1024  # a lone engine's cache grew to its peak
    assert release_cached_over(1536) is True and cuda.emptied == 1


def test_release_cached_over_is_a_no_op_without_a_gpu(monkeypatch):
    from common.vram import release_cached_over

    cuda = _FakeCuda(9000, 0)
    cuda.is_available = lambda: False
    _fake_torch(monkeypatch, cuda)
    assert release_cached_over(1) is False and cuda.emptied == 0


def test_whether_the_card_can_be_used_is_unknown_until_torch_is_there(monkeypatch):
    import types

    from common.vram import gpu_usable

    monkeypatch.delenv("ENGINE_DEVICE", raising=False)
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    assert gpu_usable() is None and "torch" not in sys.modules
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace())  # being imported
    assert gpu_usable() is None
    cuda = _FakeCuda(0, 0)
    _fake_torch(monkeypatch, cuda)
    assert gpu_usable() is True
    cuda.is_available = lambda: False
    assert gpu_usable() is False
    cuda.is_available = lambda: True
    monkeypatch.setenv("ENGINE_DEVICE", "cpu")
    assert gpu_usable() is False
