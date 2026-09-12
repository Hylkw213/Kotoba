"""Runs `textpipe.pipeline.run` for an uploaded PDF in a background worker
process, persists `text.json`/`chunks.json`/`extract.log`, and updates the
`jobs`/`documents` rows + SSE events as it goes.

Process pool: a single module-level `ProcessPoolExecutor(max_workers=4)`,
created in the app lifespan (`app/main.py`) so it's shared across requests
and shut down cleanly on exit.

Progress bridging: `textpipe.pipeline.run`'s `progress_cb` is a plain
synchronous callback invoked *inside the worker process* — it can't touch
this process's asyncio loop or EventBus directly. The simplest bridge that
works: hand the worker a `multiprocessing.Manager().Queue()`; its callback
puts `(stage, current, total)` tuples on it. Back in this process, a daemon
thread (via `loop.run_in_executor`) blocks on `queue.get()` and forwards
each item to the event loop with `loop.call_soon_threadsafe`, which
schedules an `EventBus.publish(...)` task. A final `None` sentinel stops
the drain thread once the worker is done.
"""

from __future__ import annotations

import asyncio
import shutil
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import Manager
from multiprocessing.managers import SyncManager
from pathlib import Path
from typing import Any

import aiosqlite

from app.services.events import EventBus

MAX_WORKERS = 4

_pool: ProcessPoolExecutor | None = None
_manager: SyncManager | None = None


def init_pool() -> None:
    global _pool, _manager
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=MAX_WORKERS)
    if _manager is None:
        _manager = Manager()


def shutdown_pool() -> None:
    global _pool, _manager
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None
    if _manager is not None:
        _manager.shutdown()
        _manager = None


def get_pool() -> ProcessPoolExecutor:
    if _pool is None:
        raise RuntimeError("extraction process pool not initialized")
    return _pool


def get_manager() -> SyncManager:
    if _manager is None:
        raise RuntimeError("extraction manager not initialized")
    return _manager


@dataclass
class ExtractionResult:
    page_count: int
    chapter_count: int
    chunk_count: int
    total_words: int


def _run_pipeline_in_worker(
    pdf_path: str,
    opts_dict: dict[str, Any],
    doc_dir: str,
    progress_queue: Any,
) -> dict[str, Any]:
    """Runs in the worker process. Must be picklable (module-level, plain
    args only — no queue/DB/event-loop objects other than the Manager queue
    proxy, which is designed to cross process boundaries).
    """
    from textpipe import pipeline
    from textpipe.types import PipelineOptions

    opts = PipelineOptions(**opts_dict)
    outdir = Path(doc_dir)

    def progress(stage: str, current: int, total: int) -> None:
        try:
            progress_queue.put_nowait((stage, current, total))
        except Exception:
            pass

    document_text, chunks = pipeline.run(
        pdf_path, opts, progress_cb=progress, extract_log_path=outdir / "extract.log"
    )
    pipeline.write(document_text, chunks, outdir)

    total_words = sum(len(b.text.split()) for b in document_text.blocks)
    return {
        "page_count": document_text.page_count,
        "chapter_count": len(document_text.chapters),
        "chunk_count": len(chunks),
        "total_words": total_words,
    }


def _drain_progress(queue: Any, loop: asyncio.AbstractEventLoop, on_progress) -> None:
    """Runs in a plain thread (via run_in_executor). Blocks on the
    Manager queue and hands each item to the event loop thread-safely.
    """
    while True:
        item = queue.get()
        if item is None:
            return
        loop.call_soon_threadsafe(on_progress, item)


async def run_extraction(
    *,
    db: aiosqlite.Connection,
    bus: EventBus,
    doc_id: str,
    doc_dir: Path,
    pdf_path: Path,
    opts_dict: dict[str, Any],
) -> None:
    """Drives one document's extraction end to end. Fire-and-forget from the
    upload endpoint (`asyncio.create_task`); updates `documents`/`jobs` and
    publishes `extract.progress` / `extract.done` / `extract.failed` on the
    doc's SSE topic as it goes.
    """
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    now = _now_iso()
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, progress, message, created_at) "
        "VALUES (?, ?, 'extract', 'running', 0, 'starting', ?)",
        (job_id, doc_id, now),
    )
    await db.execute("UPDATE documents SET status = 'extracting' WHERE id = ?", (doc_id,))
    await db.commit()
    await bus.publish(f"doc:{doc_id}", "extract.progress", {"stage": "starting", "pct": None})

    loop = asyncio.get_running_loop()
    manager = get_manager()
    pool = get_pool()
    progress_queue = manager.Queue()

    def on_progress(item: tuple[str, int, int]) -> None:
        stage, current, total = item
        pct = round(current / total * 100, 1) if total else None
        asyncio.ensure_future(
            bus.publish(f"doc:{doc_id}", "extract.progress", {"stage": stage, "pct": pct})
        )

    drain_future = loop.run_in_executor(None, _drain_progress, progress_queue, loop, on_progress)

    start = time.perf_counter()
    error: str | None = None
    result: dict[str, Any] | None = None
    try:
        result = await loop.run_in_executor(
            pool,
            _run_pipeline_in_worker,
            str(pdf_path),
            opts_dict,
            str(doc_dir),
            progress_queue,
        )
    except Exception as exc:  # noqa: BLE001 - surface any worker failure to the doc
        error = str(exc) or exc.__class__.__name__
    finally:
        progress_queue.put(None)
        await drain_future

    elapsed = time.perf_counter() - start
    finished_at = _now_iso()

    if error is None and result is not None:
        await db.execute(
            "UPDATE documents SET status = 'ready', page_count = ?, total_words = ?, error = NULL "
            "WHERE id = ?",
            (result["page_count"], result["total_words"], doc_id),
        )
        await db.execute(
            "UPDATE jobs SET status = 'done', progress = 100, message = ?, finished_at = ? WHERE id = ?",
            (f"extracted in {elapsed:.2f}s", finished_at, job_id),
        )
        await db.commit()
        await bus.publish(
            f"doc:{doc_id}",
            "extract.done",
            {
                "doc_id": doc_id,
                "page_count": result["page_count"],
                "chapter_count": result["chapter_count"],
                "chunk_count": result["chunk_count"],
                "elapsed_s": round(elapsed, 2),
            },
        )
    else:
        await db.execute(
            "UPDATE documents SET status = 'failed', error = ? WHERE id = ?", (error, doc_id)
        )
        await db.execute(
            "UPDATE jobs SET status = 'failed', message = ?, finished_at = ? WHERE id = ?",
            (error, finished_at, job_id),
        )
        await db.commit()
        await bus.publish(f"doc:{doc_id}", "extract.failed", {"doc_id": doc_id, "error": error})


def delete_doc_dir(doc_dir: Path) -> None:
    if doc_dir.exists():
        shutil.rmtree(doc_dir)


def _now_iso() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat()
