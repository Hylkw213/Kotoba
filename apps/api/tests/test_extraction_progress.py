"""Extraction progress reaching the library grid (M2 follow-up): `app/db.py`'s
SCHEMA_VERSION 15 migration (`documents.extract_stage`/`extract_pct`),
`extraction._publish_extract_progress` persisting those columns plus
`jobs.progress`/`progress_json` and publishing on BOTH the per-doc and
global SSE topics, and the end-to-end contract via a real upload.

`_publish_extract_progress` is exercised directly (seeded doc/job rows,
same technique `test_generation.py` uses to avoid running the real
pipeline for tests that aren't about the pipeline) since driving the real
`on_progress` throttle deterministically would need a book with enough
paragraphs to matter -- the throttle's own gating logic is a handful of
plain comparisons, reviewed rather than separately flood-tested here.
"""

from __future__ import annotations

import asyncio
import json
import re

import aiosqlite

from app.db import SCHEMA_PATH, SCHEMA_VERSION, open_db
from app.services import extraction
from app.services.events import GLOBAL_TOPIC, EventBus
from tests.conftest import OUTLINE_PDF
from tests.dbwrite import write


async def _seed_doc_and_job(db: aiosqlite.Connection, doc_id: str, job_id: str) -> None:
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, extract_stage) "
        "VALUES (?, 't', 'f.pdf', 'extracting', '2026-01-01T00:00:00Z', 'starting')",
        (doc_id,),
    )
    await write(
        db,
        "INSERT INTO jobs (id, doc_id, kind, status, progress, message, created_at) "
        "VALUES (?, ?, 'extract', 'running', 0, 'starting', '2026-01-01T00:00:00Z')",
        (job_id, doc_id),
    )


# ---- SCHEMA_VERSION 15 migration -------------------------------------------


async def test_migration_adds_extract_progress_columns(tmp_path):
    """A database at SCHEMA_VERSION 14 (no `extract_stage`/`extract_pct`
    columns yet) gets both added, NULL for every existing row, and lands
    on the current SCHEMA_VERSION."""
    schema_text = SCHEMA_PATH.read_text(encoding="utf-8")
    schema_v14 = re.sub(
        r"    last_active_at TEXT,\n(?:.*\n)*?\);",
        "    last_active_at TEXT\n);",
        schema_text,
        count=1,
    )
    # Guard: the substitution actually matched the columns this migration
    # adds, not just some unrelated schema text -- otherwise the `ALTER
    # TABLE ... ADD COLUMN extract_stage` below would fail with "duplicate
    # column name" instead, a much less legible failure.
    assert schema_v14 != schema_text

    db_path = tmp_path / "legacy.sqlite"
    conn = await aiosqlite.connect(db_path)
    try:
        await conn.executescript(schema_v14)
        await conn.execute(
            "INSERT INTO documents (id, title, filename, status, created_at) "
            "VALUES ('doc-a', 't', 'f.pdf', 'ready', '2020-01-01T00:00:00Z')"
        )
        await conn.execute("PRAGMA user_version = 14")
        await conn.commit()
    finally:
        await conn.close()

    conn = await open_db(db_path)
    try:
        cur = await conn.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION

        cur = await conn.execute("SELECT extract_stage, extract_pct FROM documents WHERE id = 'doc-a'")
        row = await cur.fetchone()
        assert row["extract_stage"] is None
        assert row["extract_pct"] is None
    finally:
        await conn.close()


# ---- `_publish_extract_progress` -------------------------------------------


async def test_publish_extract_progress_persists_and_publishes_on_both_topics(client):
    db = client.app.state.db
    bus: EventBus = client.app.state.bus
    doc_id, job_id = "doc-a", "job-a"
    await _seed_doc_and_job(db, doc_id, job_id)

    doc_sub = await bus.subscribe(f"doc:{doc_id}")
    global_sub = await bus.subscribe(GLOBAL_TOPIC)

    await extraction._publish_extract_progress(db, bus, doc_id, job_id, "blocks", 42.5)

    cur = await db.execute("SELECT extract_stage, extract_pct FROM documents WHERE id = ?", (doc_id,))
    row = await cur.fetchone()
    assert row["extract_stage"] == "blocks"
    assert row["extract_pct"] == 42.5

    cur = await db.execute("SELECT progress, progress_json FROM jobs WHERE id = ?", (job_id,))
    job_row = await cur.fetchone()
    assert job_row["progress"] == 42.5
    assert json.loads(job_row["progress_json"]) == {"stage": "blocks", "pct": 42.5}

    doc_event, doc_data = await doc_sub.queue.get()
    assert doc_event == "extract.progress"
    assert doc_data == {"stage": "blocks", "pct": 42.5}

    # The global topic also carries other apps' events (the engine manager
    # publishes `engine.status` in the background): skip to ours.
    async def _next_extract_progress():
        while True:
            event, data = await global_sub.queue.get()
            if event == "extract.progress":
                return event, data

    global_event, global_data = await asyncio.wait_for(_next_extract_progress(), timeout=5)
    assert global_event == "extract.progress"
    assert global_data == {"doc_id": doc_id, "stage": "blocks", "pct": 42.5}


async def test_publish_extract_progress_stores_zero_progress_for_none_pct(client):
    """`jobs.progress` is `NOT NULL DEFAULT 0` -- a stage with no fine-grained
    total (e.g. `extract`/`ocr`/`structure`, or the initial "starting" tick)
    reports `pct=None`, which must land as 0 there, not NULL."""
    db = client.app.state.db
    bus: EventBus = client.app.state.bus
    doc_id, job_id = "doc-b", "job-b"
    await _seed_doc_and_job(db, doc_id, job_id)

    await extraction._publish_extract_progress(db, bus, doc_id, job_id, "extract", None)

    cur = await db.execute("SELECT progress FROM jobs WHERE id = ?", (job_id,))
    assert (await cur.fetchone())["progress"] == 0


# ---- end to end -------------------------------------------------------------


async def test_upload_reports_progress_on_global_topic_and_clears_it_on_done(client):
    """A real upload/extraction (the small `samples/outline.pdf`, same as
    `test_documents.py`) publishes `extract.progress` (carrying `doc_id`)
    and a terminal `extract.done` on the GLOBAL topic -- the wiring
    `Library.tsx`'s grid relies on for every document, not just whichever
    one is open. Once done, the document's `extract_stage`/`extract_pct`
    are back to `None` -- nothing left to show once a doc leaves
    `extracting`.

    Uploads from a background task, same technique as
    `test_generation.py::test_generation_queue_sse_event_published_on_
    mutation` -- `read_sse` must already be subscribed on the global topic
    before extraction (which starts as soon as the upload responds) runs
    its course, or a doc this small could finish before the subscription
    even attaches."""
    from tests.conftest import read_sse

    doc_id_box: dict[str, str] = {}

    async def _upload_shortly() -> None:
        await asyncio.sleep(0.1)
        with OUTLINE_PDF.open("rb") as f:
            r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
        assert r.status_code == 201, r.text
        doc_id_box["id"] = r.json()["id"]

    task = asyncio.create_task(_upload_shortly())
    try:
        status, events = await read_sse(
            client.app,
            "/api/events",
            stop_events={"extract.done", "extract.failed"},
            timeout=30.0,
        )
    finally:
        await task
    doc_id = doc_id_box["id"]

    assert status == 200
    parsed = [(event, json.loads(data)) for event, data in events]

    progress_events = [data for event, data in parsed if event == "extract.progress"]
    assert progress_events, "expected at least one extract.progress event on the global topic"
    assert all(data["doc_id"] == doc_id for data in progress_events)
    assert all("stage" in data and "pct" in data for data in progress_events)

    terminal = [(event, data) for event, data in parsed if event in ("extract.done", "extract.failed")]
    assert terminal and terminal[-1][1]["doc_id"] == doc_id
    assert terminal[-1][0] == "extract.done", terminal

    r = await client.get(f"/api/docs/{doc_id}")
    doc = r.json()
    assert doc["status"] == "ready"
    assert doc["extract_stage"] is None
    assert doc["extract_pct"] is None
