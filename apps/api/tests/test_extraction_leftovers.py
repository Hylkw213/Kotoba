"""A killed api takes its extraction processes with it (#119)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

_API = Path(__file__).resolve().parents[1]
_SCRIPT = """
import asyncio, os, sys, time
from pathlib import Path
from app.services import extraction, import_preview, extraction_pool
async def main():
    extraction_pool.init_pool()
    manager = extraction_pool.get_manager()
    worker = await extraction_pool.run_in_pool(os.getpid)
    try:
        await import_preview._read(Path("missing.epub"), Path("."))
    except Exception:
        pass
    print(manager._process.pid, worker, *import_preview._pool._processes, flush=True)
    time.sleep(60)
if __name__ == "__main__":
    asyncio.run(main())
"""


def _alive(pid: int) -> bool:
    try:
        # A zombie (nobody reaps it in a container) has ended too.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_workers_and_manager_end_when_the_api_is_killed(tmp_path):
    script = tmp_path / "run_api.py"
    script.write_text(_SCRIPT)
    proc = subprocess.Popen(
        [sys.executable, str(script)], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(_API)}
    )
    try:
        pids = [int(p) for p in proc.stdout.readline().split()]
        assert len(pids) == 3 and all(_alive(p) for p in pids)
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait()
    deadline = time.monotonic() + 10
    while any(_alive(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    left = [p for p in pids if _alive(p)]
    for p in left:
        os.kill(p, signal.SIGKILL)
    assert left == []
