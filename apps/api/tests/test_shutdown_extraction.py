"""Closing the app while it reads a book: the desktop signals the api's whole
process group, so the extraction workers die too. The book isn't damaged."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

API = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform == "win32", reason="no process groups")
@pytest.mark.parametrize("delay_s", [0.2, 1.5])
def test_closing_while_a_book_is_read_does_not_fail_it(tmp_path, delay_s):
    sock = tmp_path / "s"
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "KOTOBA_ENGINES": "kokoro"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--uds", str(sock)],
        cwd=API, env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock)), base_url="http://127.0.0.1") as c:
            for _ in range(150):
                try:
                    if c.get("/api/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.2)
            text = "The king walked back to the old house by the river.\n\n" * 60_000
            assert c.post("/api/docs", files={"file": ("long.txt", text.encode())}, timeout=30).status_code < 300
            for _ in range(100):
                if _status(tmp_path)[0] == "extracting":
                    break
                time.sleep(0.05)
            time.sleep(delay_s)
        _signal_group(proc.pid, signal.SIGTERM)
        proc.wait(20)
    finally:
        if proc.poll() is None:
            _signal_group(proc.pid, signal.SIGKILL)
            proc.wait()
    assert _status(tmp_path) == ("extracting", None)  # read again at the next start


def _signal_group(pgid: int, sig: int) -> None:
    """`os.killpg`, also where a sandbox refuses that (EPERM) but allows
    signalling one process: there the api and its workers stayed behind after
    the test, with over 1 GB each."""
    try:
        os.killpg(pgid, sig)
        return
    except PermissionError:
        pass
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            if int(stat.read_text().rsplit(")", 1)[1].split()[2]) == pgid:
                os.kill(int(stat.parent.name), sig)
        except (OSError, IndexError):
            continue  # gone meanwhile


def _status(tmp_path: Path) -> tuple[str, str | None]:
    db = sqlite3.connect(tmp_path / "data" / "app.sqlite")
    try:
        return db.execute("SELECT status, error FROM documents").fetchone()
    finally:
        db.close()
