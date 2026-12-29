"""Chaos level 3: kill and starve the real processes, then check that
Kotoba recovers on its own (docs/chaos-testing-plan.md).

Starts the api (`uvicorn`, a temp data dir) and the fake engine server
(`apps/api/tests/chaos/fake_engine_server.py`) as real processes on
127.0.0.1 ports, uploads books and queues them for generation, and then
for `--rounds` rounds waits a random moment and does one of:

    kill_api       SIGKILL the api (and its extraction workers), restart it
    term_api       SIGTERM the api (the desktop closing), restart it
    kill_engine    SIGKILL the engine, restart it after a few seconds
    pause_engine   SIGSTOP the engine for a few seconds, then SIGCONT
    upload_kill    upload a book and SIGKILL the api while it is extracted
    disk_full      make the audio writes fail (read-only audio dir) for a while

Then it lets everything finish, stops the api cleanly and checks:
SQLite integrity, no document stuck mid-extraction, every queued book
fully generated, and `tests/chaos/invariants.check_doc` for every book.

    cd apps/api && uv run python ../../scripts/chaos/kill_loop.py --rounds 25 --seed 1

Everything lives in a temp dir (printed at the start, kept on failure).
Exit status 1 when any check fails.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
API_DIR = ROOT / "apps" / "api"
SAMPLES = ROOT / "samples"
API_PORT = int(os.environ.get("CHAOS_API_PORT", "18777"))
ENGINE_PORT = int(os.environ.get("CHAOS_ENGINE_PORT", "18801"))
API = f"http://127.0.0.1:{API_PORT}"
ACTIONS = ["kill_api", "term_api", "kill_engine", "pause_engine", "upload_kill", "disk_full"]


class Proc:
    """One restartable process in its own process group (so a kill takes
    its children, e.g. the api's extraction workers, with it)."""

    def __init__(self, name: str, args: list[str], env: dict[str, str], log: Path) -> None:
        self.name, self.args, self.env, self.log = name, args, env, log
        self.p: subprocess.Popen | None = None

    def start(self) -> None:
        with self.log.open("a") as f:
            f.write(f"\n===== start {time.strftime('%H:%M:%S')} =====\n")
        self.p = subprocess.Popen(
            self.args, cwd=API_DIR, env=self.env, start_new_session=True,
            stdout=self.log.open("a"), stderr=subprocess.STDOUT,
        )

    def signal(self, sig: int) -> None:
        if self.p and self.p.poll() is None:
            try:
                os.killpg(self.p.pid, sig)
            except ProcessLookupError:
                pass

    def kill(self) -> None:
        self.signal(signal.SIGKILL)
        if self.p:
            self.p.wait()

    def term(self, timeout: float = 30.0) -> bool:
        """SIGTERM and wait; True when it exited on its own in time."""
        self.signal(signal.SIGTERM)
        if not self.p:
            return True
        try:
            self.p.wait(timeout)
            return True
        except subprocess.TimeoutExpired:
            self.kill()
            return False


def real_engine_proc(work: Path, base_env: dict[str, str]) -> Proc:
    """The real Kokoro engine, one instance on the CPU, run the way the
    desktop app runs it: the Python runtime the desktop built
    (`~/.local/share/kotoba/runtime/venv-*`, or `KOTOBA_RUNTIME_PYTHON`),
    this checkout's engine source under the desktop's module names
    (`apps/desktop/src/paths.js`), and the desktop's downloaded models,
    offline. Start the desktop app once first so those exist."""
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "kotoba"
    py = os.environ.get("KOTOBA_RUNTIME_PYTHON")
    if not py:
        venvs = sorted((data_home / "runtime").glob("venv-*/bin/python"))
        if not venvs:
            sys.exit(f"--real-engine: no desktop runtime under {data_home / 'runtime'} (or set KOTOBA_RUNTIME_PYTHON)")
        py = str(venvs[0])
    src = work / "engine-src"
    src.mkdir()
    for name, rel in {"common": "engines/common", "engine_kokoro": "engines/kokoro"}.items():
        (src / name).symlink_to(ROOT / rel)
    models = data_home / "models"
    return Proc(
        "engine", [py, "-m", "common.run"],
        {**base_env, "PYTHONPATH": str(src), "ENGINE_MODULE": "engine_kokoro.engine", "ENGINE_DEVICE": "cpu",
         "ENGINE_HOST": "127.0.0.1", "ENGINE_PORT": str(ENGINE_PORT), "HF_HOME": str(models / "hf"),
         "MODELS_DIR": str(models), "NLTK_DATA": str(models / "nltk_data"), "HF_HUB_OFFLINE": "1"},
        work / "engine.log",
    )


async def wait_health(client: httpx.AsyncClient, timeout: float = 90.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = await client.get(f"{API}/api/health", timeout=2)
            if r.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.3)
    return False


async def upload(client: httpx.AsyncClient, path: Path) -> str | None:
    try:
        r = await client.post(f"{API}/api/docs", files={"file": (path.name, path.read_bytes())}, timeout=30)
        return r.json()["id"] if r.status_code == 201 else None
    except httpx.HTTPError:
        return None


async def queue_ready_docs(client: httpx.AsyncClient) -> list[str]:
    try:
        docs = (await client.get(f"{API}/api/docs", timeout=10)).json()
    except httpx.HTTPError:
        return []
    items = docs if isinstance(docs, list) else docs.get("items", docs.get("docs", []))
    ids = [d["id"] for d in items if d.get("status") == "ready"]
    if ids:
        try:
            await client.post(f"{API}/api/generation/queue/batch", json={"doc_ids": ids}, timeout=10)
        except httpx.HTTPError:
            pass
    return ids


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=25)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--synth-delay", type=float, default=0.3)
    ap.add_argument("--settle-timeout", type=float, default=300)
    ap.add_argument("--actions", default=",".join(ACTIONS), help="comma list to pick from")
    ap.add_argument(
        "--real-engine", action="store_true",
        help="run the real Kokoro engine (CPU, one instance) from the desktop runtime instead of the fake",
    )
    args = ap.parse_args()
    rng = random.Random(args.seed)

    # A leftover server on one of our ports would quietly stand in for the
    # process we start (whose restarts then fail to bind), and the kills
    # would hit nothing.
    import socket

    for port in (API_PORT, ENGINE_PORT):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                sys.exit(f"port {port} is already in use: stop whatever listens there first")

    work = Path(tempfile.mkdtemp(prefix="kotoba-chaos-"))
    data, home = work / "data", work / "home"
    data.mkdir()
    home.mkdir()
    print(f"seed={args.seed} work dir: {work}", flush=True)

    base_env = {**os.environ, "HOME": str(home), "HF_HOME": os.environ.get("HF_HOME", str(Path.home() / ".cache" / "huggingface"))}
    if args.real_engine:
        engine = real_engine_proc(work, base_env)
    else:
        engine = Proc(
            "engine",
            ["uv", "run", "uvicorn", "tests.chaos.fake_engine_server:app", "--host", "127.0.0.1", "--port", str(ENGINE_PORT)],
            {**base_env, "FAKE_SYNTH_DELAY_S": str(args.synth_delay)}, work / "engine.log",
        )
    api = Proc(
        "api",
        ["uv", "run", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(API_PORT)],
        {**base_env, "DATA_DIR": str(data), "KOTOBA_ENGINES": "kokoro",
         "KOTOBA_DEVICE": "cpu",  # or it waits for a graphics card that is full of other apps
         "ENGINE_URL_KOKORO": f"http://127.0.0.1:{ENGINE_PORT}"},
        work / "api.log",
    )
    events: list[str] = []
    problems: list[str] = []

    def note(msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        events.append(line)
        print(line, flush=True)

    engine.start()
    api.start()
    async with httpx.AsyncClient() as client:
        try:
            if not await wait_health(client):
                problems.append("api never came up")
                raise RuntimeError
            for name in ("paper.pdf", "outline.epub", "outline-images.epub"):
                note(f"upload {name} -> {await upload(client, SAMPLES / name)}")
            await asyncio.sleep(8)
            note(f"queued {await queue_ready_docs(client)}")

            for rnd in range(args.rounds):
                await asyncio.sleep(rng.uniform(0.5, 4.0))
                action = rng.choice(args.actions.split(","))
                note(f"round {rnd}: {action}")
                if action == "kill_api":
                    api.kill()
                    api.start()
                elif action == "term_api":
                    if not api.term(30):
                        problems.append(f"round {rnd}: api ignored SIGTERM for 30s")
                    api.start()
                elif action == "kill_engine":
                    engine.kill()
                    await asyncio.sleep(rng.uniform(0.5, 5))
                    engine.start()
                elif action == "pause_engine":
                    engine.signal(signal.SIGSTOP)
                    await asyncio.sleep(rng.uniform(2, 8))
                    engine.signal(signal.SIGCONT)
                elif action == "upload_kill":
                    doc = await upload(client, SAMPLES / rng.choice(["outline.epub", "outline-plain.epub", "outline.pdf"]))
                    await asyncio.sleep(rng.uniform(0.0, 2.0))
                    note(f"  uploaded {doc}, killing api mid-extraction")
                    api.kill()
                    api.start()
                elif action == "disk_full":
                    audio_dirs = [p for p in (data / "docs").glob("*/audio") if p.is_dir()]
                    for p in audio_dirs:
                        for d in [p, *p.rglob("*")]:
                            if d.is_dir():
                                d.chmod(0o555)
                    await asyncio.sleep(rng.uniform(2, 6))
                    for p in audio_dirs:
                        for d in [p, *p.rglob("*")]:
                            if d.is_dir():
                                d.chmod(0o755)
                if not await wait_health(client):
                    problems.append(f"round {rnd}: api not healthy 90s after {action}")
                    break
                await queue_ready_docs(client)

            # Settle: let every queued book finish.
            note("settling")
            await queue_ready_docs(client)
            deadline = time.monotonic() + args.settle_timeout
            pending_docs: dict = {}
            while time.monotonic() < deadline:
                await queue_ready_docs(client)  # books whose extraction just finished
                docs = (await client.get(f"{API}/api/docs", timeout=10)).json()
                items = docs if isinstance(docs, list) else docs.get("items", docs.get("docs", []))
                pending_docs = {}
                for d in items:
                    if d["status"] not in ("ready", "failed", "error"):
                        pending_docs[d["id"]] = f"status={d['status']}"
                        continue
                    if d["status"] != "ready":
                        continue
                    s = (await client.get(f"{API}/api/docs/{d['id']}/synthesis", timeout=10)).json()
                    if s.get("pending") or s.get("synthesizing"):
                        pending_docs[d["id"]] = f"pending={s.get('pending')} synthesizing={s.get('synthesizing')}"
                if not pending_docs:
                    break
                await asyncio.sleep(1)
            for doc_id, why in pending_docs.items():
                problems.append(f"{doc_id}: not finished {args.settle_timeout:.0f}s after the chaos stopped ({why})")
            docs = (await client.get(f"{API}/api/docs", timeout=10)).json()
            items = docs if isinstance(docs, list) else docs.get("items", docs.get("docs", []))
            for d in items:
                if d["status"] != "ready":
                    problems.append(f"{d['id']} ({d.get('filename')}): status={d['status']} error={d.get('error')!r}")
                else:
                    s = (await client.get(f"{API}/api/docs/{d['id']}/synthesis", timeout=10)).json()
                    if s.get("failed"):
                        problems.append(f"{d['id']}: {s['failed']} part(s) failed")
        except RuntimeError:
            pass
        finally:
            if not api.term(30):
                problems.append("final SIGTERM: api did not exit within 30s")
            engine.kill()

    # Offline checks, against the stopped api's data dir.
    db_path = data / "app.sqlite"
    con = sqlite3.connect(db_path)
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        problems.append(f"sqlite integrity_check: {integrity}")
    con.close()

    os.environ["DATA_DIR"] = str(data)
    sys.path.insert(0, str(API_DIR))
    from app.db import open_db  # noqa: E402
    from tests.chaos.invariants import check_doc  # noqa: E402

    db = await open_db(db_path)
    try:
        rows = await db.execute_fetchall(
            "SELECT DISTINCT doc_id, engine_id, voice_id, speed FROM chunk_audio"
        )
        for r in rows:
            for p in await check_doc(db, r["doc_id"], r["engine_id"], r["voice_id"], r["speed"]):
                problems.append(f"{r['doc_id']}: {p}")
    finally:
        await db.close()
    for p in data.rglob("*.tmp"):
        problems.append(f"leftover temp file {p.relative_to(data)}")

    for name in ("engine.log", "api.log"):
        text = (work / name).read_text(errors="replace")
        if "address already in use" in text:
            problems.append(f"{name}: a restart couldn't bind its port (something else served instead)")

    log = (work / "api.log").read_text(errors="replace")
    tb_kinds: dict[str, int] = {}
    lines = log.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("Traceback"):
            j = i + 1
            while j < len(lines) and (lines[j].startswith(" ") or not lines[j].strip()):
                j += 1
            if j < len(lines):
                # one entry per kind of error, not per chunk/path
                kind = re.sub(r"chunk-\d+", "chunk-N", re.sub(r"'/[^']*'", "'<path>'", lines[j]))[:160]
                tb_kinds[kind] = tb_kinds.get(kind, 0) + 1

    report = {"seed": args.seed, "work": str(work), "events": events, "problems": problems,
              "tracebacks": tb_kinds}
    (work / "report.json").write_text(json.dumps(report, indent=2))
    print("\n== tracebacks in api.log ==")
    for k, n in sorted(tb_kinds.items(), key=lambda kv: -kv[1]):
        print(f"{n:5d}  {k}")
    print("\n== problems ==" if problems else "\nno problems")
    for p in problems:
        print(" -", p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
