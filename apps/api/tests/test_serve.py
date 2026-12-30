"""app.serve: binds a loopback port itself, reports it, and serves on it."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import httpx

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


def test_serve_on_a_unix_socket(tmp_path):
    """The desktop app on Linux and its window's first request."""
    sock = tmp_path / "api.sock"
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(API_DIR), "KOTOBA_API_TOKEN": "t"}
    proc = subprocess.Popen([sys.executable, "-m", "app.serve", "--uds", str(sock)], cwd=API_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock)), base_url="http://localhost") as client:
            deadline = time.time() + 60
            while True:
                try:
                    assert client.get("/api/health").status_code == 200
                    break
                except httpx.TransportError:
                    if time.time() > deadline or proc.poll() is not None:
                        raise
                    time.sleep(0.1)
    finally:
        proc.terminate()
        proc.wait(timeout=20)


def test_a_start_that_fails_says_so(tmp_path):
    """The desktop app then shows why, instead of waiting."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "app.sqlite").write_bytes(b"not a database, whatever its name says" * 50)
    env = {**os.environ, "DATA_DIR": str(data), "PYTHONPATH": str(API_DIR), "KOTOBA_API_TOKEN": "t"}
    done = subprocess.run([sys.executable, "-m", "app.serve", "--uds", str(tmp_path / "api.sock")], cwd=API_DIR, env=env, capture_output=True, timeout=60)
    assert done.returncode == 3


def _early(tmp_path, env, parent="import signal, subprocess, sys; signal.signal(signal.SIGINT, signal.SIG_IGN); print(subprocess.call(sys.argv[1:]))"):
    """`--wait` under a stand-in for Electron, with SIGINT ignored as the
    launcher's shell has it; returns that and the socket."""
    sock = tmp_path / "early.sock"
    electron = subprocess.Popen([sys.executable, "-c", parent, sys.executable, "-m", "app.serve", "--wait", str(sock)], cwd=API_DIR, env=env, stdout=subprocess.PIPE, text=True)
    deadline = time.time() + 60
    while not sock.exists():
        assert time.time() < deadline and electron.poll() is None
        time.sleep(0.02)
    return electron, sock


def test_started_early_it_runs_what_the_app_says(tmp_path):
    """The environment and the arguments come over the socket; output goes back."""
    data, uds = tmp_path / "data", tmp_path / "api.sock"
    electron, sock = _early(tmp_path, {**os.environ, "PYTHONPATH": str(API_DIR), "DATA_DIR": "/nowhere"})
    app = socket.socket(socket.AF_UNIX)
    app.settimeout(60)
    try:
        app.connect(str(sock))
        env = {**os.environ, "DATA_DIR": str(data), "PYTHONPATH": str(API_DIR), "KOTOBA_API_TOKEN": "t"}
        app.sendall(json.dumps({"args": ["--uds", str(uds)], "env": env}).encode() + b"\n")
        output = b""
        while b"Application startup complete" not in output:
            chunk = app.recv(4096)
            assert chunk, output.decode()
            output += chunk
        assert (data / "app.sqlite").exists()
        assert not sock.exists()
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(uds)), base_url="http://localhost") as client:
            for _ in range(100):
                with contextlib.suppress(httpx.TransportError):
                    assert client.get("/api/docs").status_code == 401  # the token is in use
                    assert client.get("/api/docs", headers={"Authorization": "Bearer t"}).status_code == 200
                    assert client.post("/api/shutdown", headers={"Authorization": "Bearer t"}).status_code == 202
                    break
                time.sleep(0.05)
        # Uvicorn ends itself with the signal once all is stopped, as in a
        # start that wasn't early.
        assert electron.communicate(timeout=30)[0].strip() == str(-signal.SIGINT)
    finally:
        app.close()
        electron.kill()


def test_started_early_and_not_needed_it_goes_away(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(API_DIR), "DATA_DIR": str(tmp_path / "data")}
    electron, sock = _early(tmp_path, env)
    with socket.socket(socket.AF_UNIX) as app:
        app.connect(str(sock))
    assert electron.communicate(timeout=30)[0].strip() == "0"
    # Electron ended without a word.
    electron, sock = _early(tmp_path, env, parent="import subprocess, sys, time; subprocess.Popen(sys.argv[1:]); time.sleep(1)")
    assert electron.wait(timeout=30) == 0
    deadline = time.time() + 30
    while sock.exists():
        assert time.time() < deadline
        time.sleep(0.1)
    assert not (tmp_path / "data").exists()


def test_what_is_loaded_early_doesnt_read_the_environment():
    """These do when they are imported, and the app's isn't there yet."""
    code = "from app.serve import preload; import sys; preload(); print([m for m in ('app.main', 'huggingface_hub', 'nltk', 'torch', 'onnxruntime', 'numpy') if m in sys.modules])"
    done = subprocess.run([sys.executable, "-c", code], cwd=API_DIR, capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr
