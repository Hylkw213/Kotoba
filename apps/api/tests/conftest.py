from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

REPO_ROOT = Path(__file__).resolve().parents[3]
SAMPLES_DIR = REPO_ROOT / "samples"
OUTLINE_PDF = SAMPLES_DIR / "outline.pdf"
PAPER_PDF = SAMPLES_DIR / "paper.pdf"

# How many workers `-n auto` gets next to other test runs.
sys.path.insert(0, str(REPO_ROOT / "tests"))
from pytest_share import pytest_configure, pytest_xdist_auto_num_workers  # noqa: E402, F401


# Under pytest-xdist every core already runs a worker, so cap the SaT
# model's (onnxruntime) and tesseract's (OpenMP) threads, which would
# otherwise start one per core and spin against each other. See the same
# block in packages/textpipe/tests/conftest.py.
if os.environ.get("PYTEST_XDIST_WORKER"):
    os.environ.setdefault("TEXTPIPE_ONNX_THREADS", "4")
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")


@pytest.fixture(scope="session", autouse=True)
def _reuse_extraction_pool():
    """Keep the extraction process pool alive from one test's app lifespan
    to the next. Each `client` fixture runs the lifespan, which used to
    start a fresh spawn-context pool, so every test that extracted a book
    paid for new worker processes importing textpipe and loading the SaT
    model (a few seconds each, most of the api suite's run time). The
    worker functions take every path as an argument, so a worker from an
    earlier test is as good as a new one. If a test leaves work in the pool
    at shutdown, the real shutdown runs, so a later test never waits behind
    it. The pool is shut down for real at the end of the session."""
    from app.services import import_preview, extraction_pool

    real_shutdown = extraction_pool.shutdown_pool

    def keep_pool() -> None:
        pool = extraction_pool._pool
        # A broken pool (a worker died, e.g. tests/chaos/test_worker_death.py)
        # can't be reused either: every later submit would fail.
        if pool is None or pool._pending_work_items or pool._broken:
            real_shutdown()
            return
        previews, import_preview._pool = import_preview._pool, None
        extraction_pool._pool = None
        real_shutdown()  # the Manager and the admission slots, as before
        extraction_pool._pool = pool
        import_preview._pool = previews

    extraction_pool.shutdown_pool = keep_pool
    yield
    extraction_pool.shutdown_pool = real_shutdown
    real_shutdown()


@pytest.fixture(autouse=True)
def _no_synth_retry_backoff(monkeypatch):
    """`EngineManager.synthesize` sleeps 0.5s, then 1s, between retries of a
    failed `/synthesize`. Tests whose fake engine fails on purpose hit that
    on every job, and it made the slowest of them take 18s. The retries
    still happen, just without the wait."""
    import app.services.engines as engines_mod

    monkeypatch.setattr(engines_mod, "SYNTH_BACKOFF_S", 0.0)


@pytest.fixture(autouse=True)
def _no_failed_text_checks(monkeypatch):
    """Which books couldn't be checked is kept until the next start."""
    from app.services import text_checks

    monkeypatch.setattr(text_checks, "_last", None)


@pytest.fixture(autouse=True)
def _hermetic_vram_sysfs(request, monkeypatch):
    """Never read the real /sys/class/drm: a busy host GPU would make the
    VRAM governor refuse loads in unrelated tests. Pin a nonexistent card so
    `VramReader.read()` returns None (governor disabled). test_vram.py
    exercises the reader itself and passes explicit cards / drm roots."""
    if request.module.__name__.rsplit(".", 1)[-1] == "test_vram":
        monkeypatch.delenv("GPU_SYSFS_CARD", raising=False)
    else:
        monkeypatch.setenv("GPU_SYSFS_CARD", "card-nonexistent")


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("DATA_DIR", str(d))
    return d


@pytest_asyncio.fixture
async def client(data_dir, monkeypatch):
    """An httpx.AsyncClient wired to the app over ASGITransport, with the
    app's lifespan (DB open/migrate, process pool, engine poller) driven
    manually since ASGITransport doesn't run lifespan events on its own.
    """
    from app.main import app
    from app.services import startup_repairs

    async def nothing(_app) -> None:
        """Tests make books with made-up hashes, which this would correct
        while they run (test_backfill_apostrophes.py calls it itself)."""

    monkeypatch.setattr(startup_repairs, "run_normalization_fixes", nothing)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            ac.app = app  # exposed for read_sse below (needs the raw ASGI callable)
            yield ac


async def read_sse(
    app,
    path: str,
    *,
    max_events: int | None = None,
    stop_events: set[str] | None = None,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
) -> tuple[int | None, list[tuple[str, str]]]:
    """Drives `app` directly as an ASGI callable to read a (possibly
    never-ending) SSE stream, collecting `(event, data)` pairs.

    Why not `httpx.AsyncClient`/`ASGITransport` or `TestClient`: both
    buffer a request's *entire* response body internally before handing
    back a `Response` object (`ASGITransport.handle_async_request` does a
    single `await self.app(scope, receive, send)` and only returns once
    that resolves) — which never happens for a SSE stream that's meant to
    stay open indefinitely. Driving the ASGI callable ourselves lets us
    read messages as they're `send()`-flushed and cancel the app task once
    we've seen enough, which is exactly what a real client disconnecting
    would do.
    """
    path, _, query = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        # The security middleware (ADR 0029) requires a loopback Host.
        "headers": [(b"host", b"127.0.0.1")]
        + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "server": ("test", 80),
        "client": ("test", 123),
        "root_path": "",
    }
    sent: asyncio.Queue = asyncio.Queue()
    request_done = False

    async def receive():
        nonlocal request_done
        if request_done:
            await asyncio.sleep(3600)
        request_done = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        await sent.put(message)

    task = asyncio.create_task(app(scope, receive, send))
    status: int | None = None
    events: list[tuple[str, str]] = []
    try:
        while True:
            message = await asyncio.wait_for(sent.get(), timeout=timeout)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                text = message.get("body", b"").decode("utf-8")
                current_event = None
                for line in text.splitlines():
                    if line.startswith("event:"):
                        current_event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:") and current_event is not None:
                        events.append((current_event, line.split(":", 1)[1].strip()))
                if max_events is not None and len(events) >= max_events:
                    break
                if stop_events is not None and any(e in stop_events for e, _ in events):
                    break
    finally:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    return status, events


@pytest.fixture
def closing_pool(monkeypatch):
    """Call it, and the next check of a book in the worker process ends as when Kotoba is
    closed: the workers get the SIGTERM too, and the pool stays broken.
    Returns the calls made after that."""
    from app.services import book_checks, shutdown

    calls: list[tuple] = []

    async def run(fn, *args):
        calls.append((fn, *args))
        shutdown.mark_shutting_down()
        raise book_checks.NoAnswer("a worker was stopped")

    def close() -> list[tuple]:
        monkeypatch.setattr(book_checks, "run", run)
        return calls

    yield close
    shutdown.reset()


@pytest.fixture
def dying_worker(monkeypatch):
    """Call it with document ids: a check of one of them ends as when its
    worker process dies. The others are done in this process. Returns the ids, to change them."""
    from app.services import book_checks

    def die_for(*doc_ids: str) -> set[str]:
        dying = set(doc_ids)

        async def run(fn, *args):
            if any(f"/{doc_id}'" in repr((fn, args)) for doc_id in dying):  # its folder
                raise book_checks.NoAnswer("a worker died")
            return fn(*args)

        monkeypatch.setattr(book_checks, "run", run)
        return dying

    return die_for
