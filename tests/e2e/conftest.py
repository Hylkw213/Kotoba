"""The stack and the browser for the browser tests (`just e2e`).

Without `BASE_URL` the tests start their own api, on an empty library, with
the fake engine of the api's tests (`apps/api/tests/chaos/fake_engine_server.py`):
no Docker, no model, no GPU. The web app is the build in `apps/web/dist`, which
`scripts/e2e.sh` makes first. With `BASE_URL` they use the stack that runs
there, and its voice.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

import pytest

from helpers import scaled, scaled_ms

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page

REPO_ROOT = Path(__file__).resolve().parents[2]
API_DIR = REPO_ROOT / "apps" / "api"
WEB_DIST = REPO_ROOT / "apps" / "web" / "dist"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until_up(url: str, proc: subprocess.Popen | None = None, log: Path | None = None) -> None:
    deadline = time.monotonic() + scaled(60)
    while time.monotonic() < deadline and (proc is None or proc.poll() is None):
        try:
            with urllib.request.urlopen(url, timeout=3):
                return
        except OSError:
            time.sleep(0.2)
    pytest.exit(f"nothing answers at {url}\n{log.read_text()[-3000:] if log else ''}", returncode=1)


@pytest.fixture(scope="session")
def base_url(tmp_path_factory) -> Iterator[str]:
    if url := os.environ.get("BASE_URL"):
        url = url.rstrip("/")
        _wait_until_up(f"{url}/api/health")
        yield url
        return

    if not (WEB_DIST / "index.html").exists():
        pytest.exit("apps/web isn't built: run this with scripts/e2e.sh", returncode=1)
    work = tmp_path_factory.mktemp("stack")
    (work / "data").mkdir()
    (work / "home").mkdir()
    api_port, engine_port = _free_port(), _free_port()
    procs: list[subprocess.Popen] = []

    def start(name: str, app: str, port: int, env: dict[str, str]) -> None:
        log = work / f"{name}.log"
        with log.open("w") as out:
            procs.append(subprocess.Popen(
                ["uv", "run", "--python", "3.12", "--no-sync", "python", "-m", "uvicorn", app,
                 "--host", "127.0.0.1", "--port", str(port)],
                cwd=API_DIR, env={**os.environ, **env}, stdout=out, stderr=subprocess.STDOUT,
            ))
        path = "/health" if name == "engine" else "/api/health"
        _wait_until_up(f"http://127.0.0.1:{port}{path}", procs[-1], log)

    try:
        start("engine", "tests.chaos.fake_engine_server:app", engine_port, {"FAKE_SYNTH_DELAY_S": "0.1"})
        start("api", "app.main:app", api_port, {
            "DATA_DIR": str(work / "data"),
            "HOST_HOME": str(work / "home"),
            "STATIC_DIR": str(WEB_DIST),
            "KOTOBA_ENGINES": "kokoro",
            "KOTOBA_DEVICE": "cpu",
            "ENGINE_URL_KOKORO": f"http://127.0.0.1:{engine_port}",
        })
        yield f"http://127.0.0.1:{api_port}"
    finally:
        for proc in reversed(procs):
            proc.terminate()
        for proc in reversed(procs):
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as p:
        try:
            b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        except Error as exc:
            pytest.exit(
                f"{exc}\nMissing? uv run --python 3.12 --with playwright==1.66.1 playwright install chromium", returncode=1
            )
        yield b
        b.close()


@pytest.fixture
def page(browser) -> Iterator[Page]:
    pg = browser.new_page(viewport={"width": 1400, "height": 900})
    yield pg
    pg.close()


@pytest.fixture
def console_errors(page) -> list[str]:
    """What the page logs as an error, for a test to assert on at its end.
    Leaves out the 404 of a part whose audio isn't made yet: the player asks
    for it until it is there."""
    errors: list[str] = []

    def on_console(msg) -> None:
        url = (msg.location or {}).get("url", "")
        if msg.type == "error" and not ("Failed to load resource" in msg.text and "/audio/" in url):
            errors.append(msg.text)

    page.on("console", on_console)
    return errors


@pytest.fixture
def api(base_url) -> Callable[..., dict]:
    """`api("/api/docs/x")`, or with `method=`."""

    def call(path: str, method: str = "GET") -> dict:
        req = urllib.request.Request(f"{base_url}{path}", method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read() or b"{}")

    return call


@pytest.fixture
def choose_file(page, base_url) -> Callable[[Path], None]:
    """Opens the app's Uploads tab and chooses a file there."""

    def choose(path: Path) -> None:
        page.goto(base_url)
        page.wait_for_selector(".app", timeout=scaled_ms(15_000))
        page.wait_for_timeout(500)  # its listener comes after the first drawing
        page.evaluate("window.dispatchEvent(new CustomEvent('kotoba:goto-tab', { detail: 'documents' }))")
        page.wait_for_selector("#upload-input", state="attached", timeout=scaled_ms(15_000))
        page.set_input_files("#upload-input", str(path))

    return choose


@pytest.fixture
def uploaded_doc(page, choose_file, api) -> Iterator[Callable[[str], str]]:
    """`uploaded_doc("samples/outline.pdf")` adds the book through the app,
    waits until it is read in and open, and returns its id. Deleted afterwards."""
    created: list[str] = []

    def upload(sample: str) -> str:
        choose_file(REPO_ROOT / sample)
        page.wait_for_function("window.location.hash.startsWith('#/doc/')", timeout=scaled_ms(15_000))
        doc_id = page.evaluate("window.location.hash").replace("#/doc/", "")
        created.append(doc_id)
        # The reader opens before the whole book is read in.
        deadline = time.monotonic() + scaled(120)
        while (doc := api(f"/api/docs/{doc_id}"))["status"] != "ready":
            assert doc["status"] != "failed", doc["error"]
            assert time.monotonic() < deadline, f"{sample} is still {doc['status']}"
            page.wait_for_timeout(200)
        page.wait_for_selector(".player-bar-toggle:not([disabled])", timeout=scaled_ms(15_000))
        return doc_id

    yield upload

    for doc_id in created:
        try:
            api(f"/api/docs/{doc_id}", method="DELETE")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise


@pytest.fixture
def doc_text(api) -> Callable[[str], dict]:
    """A book's chapters, blocks and sentences, from the api."""
    return lambda doc_id: api(f"/api/docs/{doc_id}/text")
