"""How many workers `pytest -n auto` gets, when several runs share a computer.

One run alone gets a worker per core. Several at once (agents that each test
their own worktree) took that many each, with a book reader of about 1 GB
behind every worker, until the computer was out of memory. So a run says how
many workers it has, and the next one gets what still fits. When not even one
fits it waits a while first.

A run's claim is a file it keeps locked: the lock goes with the process, however
that ends. The conftest.py of apps/api and packages/textpipe import the hooks.
Only `auto` is decided here; `-n 3` stays 3, and counts for the others."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: a worker per core, as without this
    fcntl = None

# One api test worker with its book readers, at its largest.
WORKER_BYTES = 2_200_000_000
# Left for everything else.
SPARE_BYTES = 1_500_000_000
WAIT_S = 240.0

_claim = None  # this run's own file, locked while it is open


def _memory() -> tuple[int, int] | None:
    """(all, free) memory in bytes."""
    try:
        text = Path("/proc/meminfo").read_text()
        return tuple(int(re.search(rf"^{k}:\s*(\d+) kB", text, re.M)[1]) * 1024 for k in ("MemTotal", "MemAvailable"))
    except (OSError, TypeError):
        return None


def _folder() -> Path:
    d = Path(tempfile.gettempdir()) / f"kotoba-test-runs-{os.getuid()}"
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def _others(folder: Path) -> int:
    """The workers of the other runs. Removes what ended runs left."""
    total = 0
    for f in folder.glob("*.run"):
        with f.open() as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                total += int(fh.read() or 1)
            else:
                f.unlink()
    return total


def fitting(cores: int, total: int, free: int, others: int) -> int:
    """Workers that fit, 0 when none does. What the others have claimed counts
    in full: they may only just have started."""
    room = min(free, total - others * WORKER_BYTES) - SPARE_BYTES
    return max(0, min(cores, room // WORKER_BYTES))


def claim(want: int | None, folder: Path | None = None, cores: int | None = None, wait_s: float = WAIT_S) -> int:
    """Claims `want` workers, or with None as many as fit; returns how many."""
    global _claim
    cores = cores or len(os.sched_getaffinity(0))
    folder = folder or _folder()
    until = time.monotonic() + wait_s
    told = False
    while True:
        with (folder / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            others, memory = _others(folder), _memory()
            n = want or (fitting(cores, *memory, others) if memory else cores)
            # Alone there is nobody to wait for.
            if n or not others or time.monotonic() >= until:
                n = n or 1
                fh = (folder / f"{os.getpid()}.run").open("w")
                fcntl.flock(fh, fcntl.LOCK_EX)
                fh.write(str(n))
                fh.flush()
                _claim = fh
                return n
        if not told:
            print(f"other test runs use the memory: waiting for room (at most {wait_s:.0f}s)", file=sys.stderr, flush=True)
            told = True
        time.sleep(2)


def pytest_xdist_auto_num_workers(config):
    if fcntl is None or os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"):
        return None  # xdist decides
    return claim(None)


def pytest_configure(config):
    if fcntl is None or _claim is not None or hasattr(config, "workerinput"):
        return
    n = getattr(config.option, "numprocesses", None)
    claim(n if isinstance(n, int) and n > 0 else 1)
