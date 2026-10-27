"""Shared fixtures for the browser E2E suite.

Run via `just e2e` (see `scripts/e2e.sh`) or directly:

    uv run --python 3.12 --with pytest --with playwright \\
        pytest tests/e2e

Dependency-light like `scripts/contract-test.sh` — no project venv, just
`uv run --with` inline deps. Talks to a stack already brought up with
`just up` (or `just dev`) at `BASE_URL` (default `http://localhost:8000`).

The whole suite is skipped cleanly at collection (see
`pytest_collection_modifyitems` below) if the API isn't reachable or
Chromium isn't installed for Playwright yet, rather than erroring out of
every test individually.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterator

import pytest

from helpers import scaled, scaled_ms

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")

# Patches `window.AudioContext`/`webkitAudioContext` so every instance the
# page creates is also pushed onto `window.__ctxs` — lets a test read
# `ctx.currentTime` etc. directly to confirm audio is actually advancing,
# not just that the UI *says* it's playing.
_AUDIO_CONTEXT_INIT_SCRIPT = """
(() => {
  window.__ctxs = [];
  const RealCtx = window.AudioContext || window.webkitAudioContext;
  if (!RealCtx) return;
  class PatchedCtx extends RealCtx {
    constructor(...args) {
      super(...args);
      window.__ctxs.push(this);
    }
  }
  window.AudioContext = PatchedCtx;
  window.webkitAudioContext = PatchedCtx;
})();
"""


def _api_reachable() -> bool:
    try:
        with urllib.request.urlopen(f"{BASE_URL}/api/health", timeout=3) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _chromium_launchable() -> tuple[bool, str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        return False, f"playwright not importable: {exc}"
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            b.close()
        return True, ""
    except Exception as exc:  # noqa: BLE001 - any launch failure means "skip", not "error"
        return False, str(exc)


def _compute_skip_reason() -> str | None:
    if not _api_reachable():
        return f"api not reachable at {BASE_URL} -- bring the stack up first (`just up`)"
    ok, err = _chromium_launchable()
    if not ok:
        return (
            f"chromium not available for playwright ({err}) -- run: "
            "uv run --python 3.12 --with playwright playwright install chromium"
        )
    return None


_SKIP_REASON = _compute_skip_reason()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _SKIP_REASON is None:
        return
    marker = pytest.mark.skip(reason=_SKIP_REASON)
    for item in items:
        item.add_marker(marker)


@pytest.fixture(scope="session")
def base_url() -> str:
    return BASE_URL


@pytest.fixture(scope="session", autouse=True)
def _gpu_mode_full_session() -> Iterator[None]:
    """Forces the app's live `gpu_mode` (`PUT /api/settings`, see `GpuMode`
    in `apps/api/app/models.py`) to `"full"` for the duration of the e2e
    session, restoring whatever value it had before at teardown.

    `gpu_mode` is a global, live switch -- not a per-document setting --
    so `"paused"` or the default `"balanced"` would silently starve or slow
    down every test in this suite (`"paused"` disables synthesis entirely;
    `"balanced"` only forward-fills a buffer for a playing document and
    never touches books set to Generate). Session-scoped and autouse so it applies
    before any test (including collection-time-skipped ones -- see
    `pytest_collection_modifyitems` above, which means this fixture is
    simply never instantiated when the whole session is skipped, e.g. API
    unreachable).
    """
    original = "full"
    try:
        original = _api_get("/api/settings").get("gpu_mode", "full")
    except (urllib.error.URLError, OSError):
        # API unreachable -- collection-time skip already covers this; be
        # a no-op rather than fail fixture setup.
        yield
        return
    if original != "full":
        _api_put("/api/settings", {"gpu_mode": "full"})
    yield
    if original != "full":
        _api_put("/api/settings", {"gpu_mode": original})


@pytest.fixture(scope="session")
def browser() -> Iterator["playwright.sync_api.Browser"]:  # noqa: F821
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(
            headless=True,
            args=["--autoplay-policy=no-user-gesture-required"],
        )
        yield b
        b.close()


@pytest.fixture
def page(browser) -> Iterator["playwright.sync_api.Page"]:  # noqa: F821
    pg = browser.new_page(viewport={"width": 1400, "height": 900})
    pg.add_init_script(_AUDIO_CONTEXT_INIT_SCRIPT)
    yield pg
    pg.close()


@pytest.fixture
def console_errors(page) -> list[str]:
    """Populated live as the test runs -- assert on it at the end.

    Filters out the one *expected* kind of console error: the reader
    legitimately polls `GET .../audio/{chunk}.opus|.json` while a chunk is
    still being synthesized, and the API returns 404 by design until it's
    ready (see `apps/api/app/routers/audio.py::_not_ready_response`) --
    Chrome logs each of those as a console error. Anything else is a real
    console error and should fail a test that asserts on this list.
    """
    errors: list[str] = []

    def on_console(msg) -> None:
        if msg.type != "error":
            return
        location = msg.location or {}
        url = location.get("url", "") or ""
        if "Failed to load resource" in msg.text and "/audio/" in url:
            return
        errors.append(msg.text)

    page.on("console", on_console)
    return errors


@pytest.fixture
def network_failures(page) -> list[str]:
    failures: list[str] = []
    page.on(
        "response",
        lambda resp: failures.append(f"{resp.status} {resp.url}") if resp.status >= 400 else None,
    )
    return failures


def _api_get(path: str) -> dict:
    with urllib.request.urlopen(f"{BASE_URL}{path}", timeout=10) as resp:
        return json.loads(resp.read())


def _api_delete(path: str) -> None:
    req = urllib.request.Request(f"{BASE_URL}{path}", method="DELETE")
    try:
        urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise


def _api_put(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=json.dumps(body).encode("utf-8"),
        method="PUT",
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


@pytest.fixture
def uploaded_doc(page, base_url):
    """Factory fixture: `uploaded_doc("samples/outline.pdf")` uploads the
    PDF through the app's real `#upload-input` file input (same path a
    human would use), waits for extraction to reach READY (or raises if it
    fails), and returns the new doc id.

    Every doc a test creates through this fixture is deleted via the API
    at teardown (regardless of what the test itself did to the UI/library
    state), so the library stays clean between runs even if a test fails
    partway through.
    """
    created: list[str] = []

    def _upload(pdf_relpath: str = "samples/outline.pdf", timeout_ms: int = 60_000) -> str:
        pdf_path = REPO_ROOT / pdf_relpath
        assert pdf_path.exists(), f"missing sample PDF: {pdf_path}"

        page.goto(base_url)
        page.wait_for_selector("#upload-input", state="attached", timeout=scaled_ms(15_000))
        page.set_input_files("#upload-input", str(pdf_path))

        page.wait_for_function(
            "() => window.location.hash.startsWith('#/doc/')", timeout=scaled_ms(15_000)
        )
        doc_id = page.evaluate("window.location.hash").replace("#/doc/", "")
        created.append(doc_id)

        page.wait_for_function(
            "() => !!document.querySelector('.player-bar-toggle') || "
            "!!document.querySelector('.reader-error')",
            timeout=scaled_ms(timeout_ms),
        )
        error_el = page.query_selector(".reader-error")
        if error_el:
            raise AssertionError(f"extraction failed for {pdf_relpath}: {error_el.inner_text()}")
        return doc_id

    yield _upload

    for doc_id in created:
        _api_delete(f"/api/docs/{doc_id}")


@pytest.fixture
def doc_text(base_url):
    """Fetch a document's `/text` payload (chapters/blocks/sentences)
    directly from the API -- used to independently locate a target chapter
    or block (e.g. "chapter 3", "the first footnote block") without
    guessing the document's structure or depending on what happens to be
    rendered in the DOM right now."""

    def _get(doc_id: str) -> dict:
        return _api_get(f"/api/docs/{doc_id}/text")

    return _get


def wait_for_job_done(job_id: str, timeout_s: float = 300.0) -> dict:
    deadline = time.monotonic() + scaled(timeout_s)
    job = None
    while time.monotonic() < deadline:
        job = _api_get(f"/api/jobs/{job_id}")
        if job["status"] in ("done", "failed"):
            return job
        time.sleep(0.5)
    raise TimeoutError(f"job {job_id} did not finish in {timeout_s}s (last: {job})")
