"""app.serve: binds a loopback port itself, reports it, and serves on it."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

API_DIR = Path(__file__).resolve().parent.parent


def test_serve_reports_the_port_it_bound_and_answers_there(tmp_path):
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(API_DIR), "KOTOBA_API_TOKEN": "t"}
    proc = subprocess.Popen([sys.executable, "-m", "app.serve", "--host", "127.0.0.1"], cwd=API_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        line = proc.stdout.readline()
        assert line.startswith("KOTOBA_LISTENING port=")
        port = int(line.split("=", 1)[1])
        assert port > 0
        deadline = time.time() + 60
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                    assert r.status == 200
                    break
            except OSError:
                if time.time() > deadline or proc.poll() is not None:
                    raise
                time.sleep(0.3)
    finally:
        proc.terminate()
        proc.wait(timeout=20)
