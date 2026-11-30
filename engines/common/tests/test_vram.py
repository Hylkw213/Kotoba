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
