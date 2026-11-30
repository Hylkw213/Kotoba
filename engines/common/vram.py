"""How much video memory this engine process really holds.

`/health`'s `vram_used_mb` feeds the api's VRAM budget and its engine pool
scaler (`apps/api/app/services/engine_scaler.py`), which subtracts the
engines' own numbers from the card's total use to get "what other apps
use". It used to be `torch.cuda.memory_allocated()`: live tensors only,
about 1.3 GB for Kokoro, while the process really held 2.5-4.7 GB
(PyTorch's caching allocator keeps freed blocks, plus the HIP/CUDA context
and kernels). The scaler then thought each engine needed half of what it
did, kept adding one that didn't fit, and counted the rest as other apps.

So: the kernel's own per-process accounting when it has one (DRM fdinfo,
`drm-memory-vram`, amdgpu and others on Linux), which includes everything;
otherwise `torch.cuda.memory_reserved()`, which at least counts the cache.
"""

from __future__ import annotations

import os
from pathlib import Path

_UNITS = {"": 1, "B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}


def fdinfo_vram_bytes(proc: Path = Path("/proc/self")) -> int | None:
    """VRAM this process holds per its DRM fdinfo, summed once per DRM
    client (several fds can share one), or None if no fd reports it."""
    total, seen = 0, set()
    try:
        fds = os.listdir(proc / "fdinfo")
    except OSError:
        return None
    for fd in fds:
        try:
            text = (proc / "fdinfo" / fd).read_text()
        except OSError:
            continue  # closed meanwhile, or not readable
        fields = {}
        for line in text.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip()] = value.strip()
        client = fields.get("drm-client-id")
        vram = fields.get("drm-memory-vram")
        if client is None or vram is None or client in seen:
            continue
        seen.add(client)
        number, _, unit = vram.partition(" ")
        try:
            total += int(number) * _UNITS[unit.strip()]
        except (ValueError, KeyError):
            continue
    return total if seen else None


def vram_used_mb() -> float | None:
    """This process's VRAM in MB, or None on CPU / when unknown."""
    try:
        import torch

        if not torch.cuda.is_available():
            return None
    except Exception:  # noqa: BLE001
        return None
    measured = fdinfo_vram_bytes()
    if measured:
        return measured / (1024 * 1024)
    try:
        return torch.cuda.memory_reserved() / (1024 * 1024)
    except Exception:  # noqa: BLE001
        return None


def release_cached() -> None:
    """Give PyTorch's cached-but-unused blocks back to the driver, so an
    idle engine holds what its model needs rather than its biggest chunk's
    peak (one engine had grown to 4.7 GB this way)."""
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass
