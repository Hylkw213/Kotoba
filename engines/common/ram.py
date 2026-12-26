"""This engine process's own RAM, for `/health`'s `ram_private_mb`.

The api's automatic engine pool (apps/api/app/services/engine_scaler.py)
prices one more engine by it: a GPU engine holds much more RAM than its
VRAM (Kokoro on ROCm: about 1.5 GB private for 1 GB of VRAM), and a pool
sized by VRAM alone could run a 16 GB computer out of memory (#247).

Private memory (`Private_Clean` + `Private_Dirty` of
`/proc/self/smaps_rollup`) is what another engine process adds: the
shared libraries' pages are shared with the engines already running.
Linux only; elsewhere None, and the api uses `ram_mb` from engines.yaml.
"""

from __future__ import annotations

import re

_PRIVATE_RE = re.compile(r"^Private_(?:Clean|Dirty):\s*(\d+) kB", re.M)


def ram_private_mb(path: str = "/proc/self/smaps_rollup") -> float | None:
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    found = _PRIVATE_RE.findall(text)
    if not found:
        return None
    return round(sum(int(kb) for kb in found) / 1024, 1)
