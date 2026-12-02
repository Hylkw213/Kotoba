"""`common.cpu_memory`: an engine's CPU memory is bounded from the start.

    uv run --python 3.12 --with pytest pytest engines/common/tests/test_cpu_memory.py
"""

from __future__ import annotations

import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common import cpu_memory  # noqa: E402

ENGINES = os.path.join(os.path.dirname(__file__), "..", "..")


def test_sets_the_kernel_cache_capacity():
    env: dict[str, str] = {}
    cpu_memory.limit(env)
    assert env["ONEDNN_PRIMITIVE_CACHE_CAPACITY"] == str(cpu_memory.CAPACITY)


def test_a_value_already_set_wins():
    env = {"ONEDNN_PRIMITIVE_CACHE_CAPACITY": "1024"}
    cpu_memory.limit(env)
    assert env["ONEDNN_PRIMITIVE_CACHE_CAPACITY"] == "1024"


def test_trim_runs():
    cpu_memory.trim()  # no glibc: a no-op; with it: must not raise


def test_importing_the_entrypoint_limits_both():
    """Many threads each allocating and freeing: with the entrypoint's
    limits, they share at most ARENAS heaps (each non-main glibc heap is
    one 64 MB-aligned mapping)."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("ONEDNN_PRIMITIVE_CACHE_CAPACITY", "MALLOC_ARENA_MAX")}
    env["PYTHONPATH"] = ENGINES
    code = r"""
import os, threading, common.run
def work():
    for _ in range(200):
        b = [bytearray(100_000) for _ in range(20)]
        del b
ts = [threading.Thread(target=work) for _ in range(16)]
[t.start() for t in ts]; [t.join() for t in ts]
heaps = 0
for line in open("/proc/self/maps"):
    addr, perm, off, dev, inode, *rest = line.split()
    lo, hi = (int(x, 16) for x in addr.split("-"))
    if inode == "0" and not rest and lo % (64 << 20) == 0 and hi - lo <= 64 << 20:
        heaps += 1
print(os.environ["ONEDNN_PRIMITIVE_CACHE_CAPACITY"], heaps)
"""
    out = subprocess.run([sys.executable, "-c", code], env=env,
                         capture_output=True, text=True, check=True)
    cap, heaps = out.stdout.split()
    assert cap == str(cpu_memory.CAPACITY)
    if sys.platform.startswith("linux") and cpu_memory._glibc() is not None:
        assert int(heaps) <= cpu_memory.ARENAS
