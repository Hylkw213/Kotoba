"""The drives of this computer that are mounted, to keep audio on
(`services/audio_locations.py`).

One entry per drive, not per mount: a btrfs disk is often mounted at `/`,
`/home` and more, each with a `st_dev` of its own, and all of them share the
same space."""

from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

_MOUNTS = Path("/proc/self/mountinfo")
# Read-only by nature, or not for files of the user's.
_NOT_FOR_FILES = {"squashfs", "iso9660", "udf", "erofs", "devtmpfs"}
_SYSTEM = ("/boot", "/efi", "/recovery", "/snap", "/var/lib", "/nix", "/etc", "/dev", "/proc", "/sys")


@dataclass(frozen=True)
class Mount:
    path: str
    device: str
    fs: str
    writable: bool


@dataclass(frozen=True)
class Drive:
    path: str
    name: str
    free_bytes: int
    total_bytes: int


def mounts() -> list[Mount]:
    """Linux only; empty elsewhere."""
    try:
        lines = _MOUNTS.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        before, _, after = line.partition(" - ")
        left, right = before.split(" "), after.split(" ")
        if len(left) < 6 or len(right) < 3:
            continue
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), left[4])
        ro = "ro" in left[5].split(",") or "ro" in right[2].split(",")
        # A zfs pool is one drive with many file systems: `tank/home`.
        device = right[1].split("/")[0] if right[0] == "zfs" else right[1]
        out.append(Mount(path, device, right[0], not ro))
    return out


def drive_of(path: str | Path, among: list[Mount] | None = None) -> str:
    """Equal for two paths on the same drive."""
    real = os.path.realpath(path)
    at = [m for m in (mounts() if among is None else among) if real == m.path or real.startswith(m.path.rstrip("/") + "/")]
    if at:
        deepest = max(len(m.path) for m in at)
        mount = [m for m in at if len(m.path) == deepest][-1]  # the last one lies on top
        if mount.device.startswith("/dev/") or mount.fs == "zfs":
            return mount.device
    return str(os.stat(real).st_dev)


def drives() -> list[Drive]:
    """Blocking. Without drives of which nothing is known (not answering)."""
    found = _windows() if sys.platform == "win32" else _linux()
    out = []
    for path in found:
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            continue  # an empty card reader
        if usage.total > 0:
            out.append(Drive(str(path), path.drive or path.name or str(path), usage.free, usage.total))
    return out


def _windows() -> list[Path]:
    """Not network drives, which a junction can't lead to, or DVDs."""
    if sys.platform != "win32":
        return []
    import ctypes

    removable, fixed, ram = 2, 3, 6
    return [Path(p) for p in os.listdrives() if ctypes.windll.kernel32.GetDriveTypeW(p) in (removable, fixed, ram)]


def _linux() -> list[Path]:
    best: dict[str, Mount] = {}
    for m in mounts():
        if not (m.device.startswith("/dev/") or m.fs == "zfs") or m.device.startswith("/dev/loop"):
            continue
        if not m.writable or m.fs in _NOT_FOR_FILES or not os.path.isdir(m.path):
            continue
        if any(m.path == s or m.path.startswith(s + "/") for s in _SYSTEM):
            continue
        if m.device not in best or _rank(m) < _rank(best[m.device]):
            best[m.device] = m
    return [Path(m.path) for m in best.values()]


def _rank(m: Mount) -> tuple[bool, int]:
    """The mount to show a drive by: one the user can write to, then the
    shortest."""
    return not os.access(m.path, os.W_OK), len(m.path)
