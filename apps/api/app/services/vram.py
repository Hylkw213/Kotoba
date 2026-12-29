"""`VramReader` — whole-GPU VRAM usage from host sysfs, for the VRAM
governor in `app/services/engines.py::EngineManager` (see that module's
docstring for the governor's admission/shedding policy).

Reads `/sys/class/drm/card*/device/mem_info_vram_{used,total}` — AMDGPU
(ROCm) exposes these for the WHOLE card, not just what any one process
allocated, which is exactly what the governor needs: it has to see VRAM
used by the desktop compositor, games, and any other process sharing the
card, not just this app's own engine containers. Verified (2026-09-15):
even a plain, non-privileged `docker run` container can read these files
without any extra bind mount or `--privileged` — Docker's default sysfs
exposure is enough — so `docker-compose.yml`'s `api` service needs no
special volume/device entry for this (see the "VRAM budget" section of
README.md).

Card selection: an explicit `card` (or the `GPU_SYSFS_CARD` env var, e.g.
`"card1"`) pins one card; otherwise the `/sys/class/drm/card*` with the most
memory wins. An integrated AMD GPU has these files too (512 MB of its own is
typical) and can be `card0`, in an order that changes between starts of the
computer; the engines run on the discrete card. If nothing readable turns up at
all (no such sysfs path — not on Linux, no GPU, or a permissions/bind-mount
problem), `read()` falls back to NVIDIA (below), and if that fails too it
returns `None` and `EngineManager` disables the whole governor with a
single logged warning (never on every 3s tick) rather than raising.

NVIDIA: the proprietary driver has no `mem_info_vram_*` files, so when no
AMD card is found the reader asks NVML (`libnvidia-ml.so.1`, installed
with the driver) through ctypes for device 0's used/total -- like sysfs,
whole-card numbers, and an in-process call, so it's as cheap per tick.
UNTESTED on real NVIDIA hardware (the desktop app's `cuda` flavor, see
the README); a machine with several NVIDIA cards only sees the first.
"""

from __future__ import annotations

import ctypes
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from app.config import get_gpu_sysfs_card

logger = logging.getLogger(__name__)

DRM_ROOT = Path("/sys/class/drm")


@dataclass(frozen=True)
class VramUsage:
    used_mb: float
    total_mb: float


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class NvmlReader:
    """Device 0's memory via NVML. `read()` returns `(used_bytes,
    total_bytes)` or `None`; any failure to load or initialise the library
    (no NVIDIA driver, nouveau, a container without it) makes it `None`
    for good, after one attempt."""

    def __init__(self, lib_name: str = "libnvidia-ml.so.1") -> None:
        self._lib_name = lib_name
        self._handle: ctypes.c_void_p | None = None
        self._lib: ctypes.CDLL | None = None
        self._failed = False

    def _init(self) -> bool:
        if self._lib is not None:
            return True
        if self._failed:
            return False
        try:
            lib = ctypes.CDLL(self._lib_name)
            if lib.nvmlInit_v2() != 0:
                raise OSError("nvmlInit_v2 failed")
            handle = ctypes.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(ctypes.c_uint(0), ctypes.byref(handle)) != 0:
                raise OSError("no NVIDIA device 0")
        except (OSError, AttributeError):
            self._failed = True
            return False
        self._lib, self._handle = lib, handle
        return True

    def read(self) -> tuple[int, int] | None:
        if not self._init() or self._lib is None:
            return None
        mem = _NvmlMemory()
        if self._lib.nvmlDeviceGetMemoryInfo(self._handle, ctypes.byref(mem)) != 0:
            return None
        return int(mem.used), int(mem.total)


class NoVram:
    """Engines on the CPU: what other apps do with the graphics card is none
    of their business, so there is nothing to read and the governor is off."""

    card: str | None = None

    def read(self) -> VramUsage | None:
        return None


class VramReader:
    def __init__(
        self, card: str | None = None, drm_root: Path = DRM_ROOT, nvml: NvmlReader | None = None
    ) -> None:
        """`card` overrides `GPU_SYSFS_CARD`/auto-detection when given
        explicitly (mainly for tests); `drm_root` is overridable too, so
        tests can point this at a fabricated directory tree instead of the
        real `/sys/class/drm` — no monkeypatching of module-level state
        needed."""
        self._card = card or os.environ.get("GPU_SYSFS_CARD") or None
        self._drm_root = drm_root
        self._resolved_card: str | None = None
        self._warned = False
        # Only consulted when no AMD card is found (and no card is pinned).
        self._nvml = nvml if nvml is not None else NvmlReader()

    def _candidate_cards(self) -> list[str]:
        if self._card:
            return [self._card]
        if not self._drm_root.is_dir():
            return []
        try:
            return sorted(p.name for p in self._drm_root.iterdir() if p.name.startswith("card") and p.is_dir())
        except OSError:
            return []

    def _find_card(self) -> str | None:
        if self._resolved_card is not None:
            return self._resolved_card
        found: list[tuple[int, str]] = []
        for name in self._candidate_cards():
            try:
                total = int((self._drm_root / name / "device" / "mem_info_vram_total").read_text().strip())
            except (OSError, ValueError):
                continue
            found.append((total, name))
        if found:
            # Equal ones: the first, as ROCm numbers them too.
            self._resolved_card = max(found, key=lambda c: c[0])[1]
        return self._resolved_card

    def read(self) -> VramUsage | None:
        """Returns the card's current (used_mb, total_mb), or `None` if
        the governor should be disabled (see the module docstring). Safe
        to call every governor tick — cheap sysfs reads, no subprocess."""
        card = self._find_card()
        if card is None and not self._card:
            nv = self._nvml.read()
            if nv is not None:
                used_bytes, total_bytes = nv
                return VramUsage(used_mb=used_bytes / (1024 * 1024), total_mb=total_bytes / (1024 * 1024))
        if card is None:
            if not self._warned:
                logger.warning(
                    "GPU sysfs VRAM info not found under %s (looked for %s), "
                    "and no NVIDIA GPU via NVML -- VRAM governor disabled",
                    self._drm_root,
                    f"card={self._card!r}" if self._card else "any card with mem_info_vram_total",
                )
                self._warned = True
            return None
        base = self._drm_root / card / "device"
        try:
            used_bytes = int((base / "mem_info_vram_used").read_text().strip())
            total_bytes = int((base / "mem_info_vram_total").read_text().strip())
        except (OSError, ValueError) as exc:
            if not self._warned:
                logger.warning(
                    "could not read VRAM sysfs files under %s: %s -- VRAM governor disabled", base, exc
                )
                self._warned = True
            return None
        return VramUsage(used_mb=used_bytes / (1024 * 1024), total_mb=total_bytes / (1024 * 1024))

    @property
    def card(self) -> str | None:
        """The resolved card name (e.g. `"card1"`), or `None` if none has
        been found yet/ever. Mainly for logging/diagnostics."""
        return self._find_card()


def default_vram_reader() -> VramReader | NoVram:
    # Only when the desktop app says so: the api of the compose stack isn't
    # told what its engines run on.
    if (os.environ.get("KOTOBA_DEVICE") or "").lower() == "cpu":
        return NoVram()
    return VramReader(card=get_gpu_sysfs_card())
