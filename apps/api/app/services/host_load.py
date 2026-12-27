"""How busy OTHER programs keep this computer: the engine pool's "is someone
playing a game?" signal (engine_scaler.py holds the pool at one engine
while they are).

Linux only, from `/proc`; elsewhere `sample()` returns None and the pool
behaves as before.

- CPU: each process's user+system time (`/proc/<pid>/stat`), in cores.
- Graphics card: each DRM client's `drm-engine-gfx`/`drm-engine-compute`
  busy time (`/proc/<pid>/fdinfo/<fd>` of fds open on `/dev/dri/*`, the
  kernel's per-client GPU accounting that amdgpu, i915/xe, nouveau and
  others report), as a share of wall time. A game or a video editor shows
  up here; Kotoba's own ROCm/CUDA engines mostly don't (compute goes
  through /dev/kfd or the vendor driver), and are excluded anyway.

The desktop compositor / display server (`COMPOSITORS`) is excluded too:
it draws every frame, Kotoba's own window included, and on a Hyprland
desktop with blur and animations sits near 4% on its own (#332), which
would hold the pool at one engine for good.

Kotoba's own processes are excluded: the descendants of the desktop app's
main process (`KOTOBA_DESKTOP_PID`, set by apps/desktop/src/procs.js), or
of this process when that isn't set.

Every value is the average since the previous `sample()`; the first call
only takes a baseline and returns None.
"""

from __future__ import annotations

import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

_CLIENT_RE = re.compile(r"^drm-client-id:\s*(\d+)", re.M)
_ENGINE_RE = re.compile(r"^drm-engine-(gfx|compute):\s*(\d+)\s*ns", re.M)

# Process names (`comm`, at most 15 characters) of desktop compositors and
# display servers: always on the card, never the game the pool makes room for.
COMPOSITORS = frozenset({
    "Hyprland", "sway", "kwin_wayland", "kwin_x11", "gnome-shell", "mutter",
    "Xorg", "Xwayland", "X", "weston", "wayfire", "niri", "river", "labwc",
    "cosmic-comp", "picom", "compiz", "xfwm4", "marco", "cinnamon", "budgie-wm",
    "kwin",
})


@dataclass(frozen=True)
class Load:
    cpu_cores: float  # other programs' CPU use, in cores
    gpu_share: float  # other programs' graphics-card busy time, 0..1+
    top: str | None  # the program using the most, by its process name; None: nothing did anything


class HostLoad:
    def __init__(self, proc: str = "/proc", root_pid: int | None = None, clock=time.monotonic) -> None:
        self.proc = Path(proc)
        if root_pid is None:
            env = os.environ.get("KOTOBA_DESKTOP_PID", "")
            root_pid = int(env) if env.isdigit() else os.getpid()
        self.root_pid = root_pid
        self._clock = clock
        self._tick_hz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        self._prev: tuple[float, dict[int, float], dict[tuple[int, str], float]] | None = None
        self.available = (self.proc / "self" / "stat").exists()

    def _read(self) -> tuple[dict[int, float], dict[tuple[int, str], float], dict[int, str]]:
        """(cpu seconds per foreign pid, gpu seconds per foreign (pid,
        client), name per pid)."""
        parent: dict[int, int] = {}
        cpu: dict[int, float] = {}
        names: dict[int, str] = {}
        for entry in os.scandir(self.proc):
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                raw = (self.proc / entry.name / "stat").read_text()
            except OSError:
                continue
            # "pid (comm) state ppid ...": comm may contain spaces/parens.
            close = raw.rfind(")")
            fields = raw[close + 2 :].split()
            if len(fields) < 13:
                continue
            names[pid] = raw[raw.find("(") + 1 : close]
            parent[pid] = int(fields[1])
            cpu[pid] = (int(fields[11]) + int(fields[12])) / self._tick_hz
        ours = self._descendants(parent)
        foreign_cpu = {pid: s for pid, s in cpu.items() if pid not in ours}
        gpu: dict[tuple[int, str], float] = {}
        seen: set[str] = set()
        for pid in foreign_cpu:
            if names[pid] in COMPOSITORS:
                continue
            fd_dir = self.proc / str(pid) / "fd"
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue
            for fd in fds:
                try:
                    if not os.readlink(fd_dir / fd).startswith("/dev/dri/"):
                        continue
                    info = (self.proc / str(pid) / "fdinfo" / fd).read_text()
                except OSError:
                    continue
                m = _CLIENT_RE.search(info)
                if not m or m.group(1) in seen:  # one client can sit behind several fds
                    continue
                seen.add(m.group(1))
                gpu[(pid, m.group(1))] = sum(int(ns) for _, ns in _ENGINE_RE.findall(info)) / 1e9
        return foreign_cpu, gpu, names

    def _descendants(self, parent: dict[int, int]) -> set[int]:
        children: dict[int, list[int]] = {}
        for pid, ppid in parent.items():
            children.setdefault(ppid, []).append(pid)
        ours, todo = set(), [self.root_pid]
        while todo:
            pid = todo.pop()
            if pid in ours:
                continue
            ours.add(pid)
            todo.extend(children.get(pid, ()))
        return ours

    def sample(self) -> Load | None:
        if not self.available:
            return None
        cpu, gpu, names = self._read()
        now = self._clock()
        prev, self._prev = self._prev, (now, cpu, gpu)
        if prev is None:
            return None
        then, pcpu, pgpu = prev
        dt = now - then
        if dt <= 0:
            return None
        # Only processes/clients seen both times: a new one's lifetime total
        # isn't use since the last sample.
        cpu_d = {pid: max(s - pcpu[pid], 0.0) / dt for pid, s in cpu.items() if pid in pcpu}
        gpu_d = {key: max(s - pgpu[key], 0.0) / dt for key, s in gpu.items() if key in pgpu}
        per_pid: dict[int, float] = {}
        for (pid, _), share in gpu_d.items():
            per_pid[pid] = per_pid.get(pid, 0.0) + share
        top_gpu = max(per_pid, key=per_pid.__getitem__, default=None)
        # Nobody, when nothing used any: else it is whichever /proc lists first.
        top_cpu = max((pid for pid, used in cpu_d.items() if used > 0), key=cpu_d.__getitem__, default=None)
        gpu_share = sum(per_pid.values())
        top = top_gpu if top_gpu is not None and per_pid[top_gpu] >= 0.01 else top_cpu
        return Load(cpu_cores=sum(cpu_d.values()), gpu_share=gpu_share, top=names.get(top) if top else None)


def available_memory(meminfo: str = "/proc/meminfo") -> int | None:
    """Bytes programs can still use without swapping; None when unknown.
    Unlike the rest of this module, also on Windows."""
    if sys.platform == "win32":
        import ctypes

        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in (
                    "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                    "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual",
                )
            ]

        status = MemoryStatusEx(dwLength=ctypes.sizeof(MemoryStatusEx))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.ullAvailPhys)
    try:
        m = re.search(r"^MemAvailable:\s*(\d+) kB", Path(meminfo).read_text(), re.M)
    except OSError:
        return None
    return int(m[1]) * 1024 if m else None
