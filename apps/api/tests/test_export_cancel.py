"""Cancelling a running export (`POST /api/exports/{id}/cancel`) and
resubmitting the same settings afterwards (which should resume from
whatever chunk audio the cancelled run already cached, per
`services/export.compute_export_plan`/`ProgressTracker.seed_done`).

Uses `FakeEngine(slow_synthesize=True)` (also used by
`test_scheduler.py::test_delete_document_while_synthesis_in_flight` for the
same reason) so each chunk's synthesis takes ~200ms of real time -- enough
of a window to reliably cancel mid-run instead of racing a synthesis loop
that would otherwise finish before the test's own `POST .../cancel` request
gets a chance to run.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time

import pytest

from app.config import EngineConfig
from app.services import audio_store
from tests.fake_engine import FakeEngine, make_transport
from tests.test_export import CHUNKS, _insert_doc, _write_doc_files
from tests.dbwrite import write

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not available on this host",
)

INCLUDED_CHUNKS = [c for c in CHUNKS if c["block_id"] != "fn1"]  # fn1 is skippable, excluded by default
_PROGRESS_RE = re.compile(r"synthesizing (\d+)/(\d+) chunks")


async def _wire_fake_engine(client, doc_id: str, **engine_kwargs) -> FakeEngine:
    _write_doc_files(doc_id)
    kokoro = FakeEngine(
        "kokoro", "http://kokoro.test", coresident=True, timing_source="native", **engine_kwargs
    )
    db = client.app.state.db
    await _insert_doc(db, doc_id)
    await write(
        db,
        "UPDATE documents SET engine_id='kokoro', voice_id='v1', speed=1.0 WHERE id=?", (doc_id,)
    )

    client.app.state.engines._client = client.app.state.engines._client.__class__(
        timeout=client.app.state.engines._client.timeout, transport=make_transport([kokoro])
    )
    client.app.state.engines.configs = {
        "kokoro": EngineConfig(id="kokoro", display_name="kokoro", url=kokoro.base_url, coresident=True)
    }
    return kokoro


async def _poll_job_row(db, job_id: str, predicate, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last_row = None
    while time.monotonic() < deadline:
        cur = await db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
        row = await cur.fetchone()
        assert row is not None
        last_row = dict(row)
        if predicate(row):
            return last_row
        await asyncio.sleep(0.02)
    raise TimeoutError(f"condition not met for job {job_id} in {timeout}s (last row: {last_row})")


def _partial_progress(row) -> bool:
    m = _PROGRESS_RE.search(row["message"] or "")
    return bool(m and 0 < int(m.group(1)) < int(m.group(2)))


async def test_cancel_mid_run_marks_job_cancelled_and_keeps_partial_audio(data_dir, tmp_path, client):
    doc_id = "doc-export-cancel-1"
    await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    db = client.app.state.db

    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    assert r.status_code == 202, r.text
    body = r.json()
    job_id = body["job_id"]
    assert body["resumed_from"] == {"done": 0, "total": len(INCLUDED_CHUNKS)}

    await _poll_job_row(db, job_id, _partial_progress)

    r = await client.post(f"/api/exports/{job_id}/cancel")
    assert r.status_code == 202, r.text

    row = await _poll_job_row(db, job_id, lambda r: r["status"] in ("cancelled", "done", "failed"))
    assert row["status"] == "cancelled", row
    assert "cancelled at" in row["message"]
    assert "already-synthesized audio is kept" in row["message"]

    assert row["progress_json"]
    snapshot = json.loads(row["progress_json"])
    assert snapshot["stage"] == "cancelled"
    assert 0 < snapshot["done"] < snapshot["total"]
    # `interrupted_stage` replaces the old `progress`-bucketing heuristic
    # (see `ExportsPanel.cancelledStageLabel`'s old docstring) -- the
    # tracker latches this explicitly in `set_stage()` now, so it's
    # available straight off the persisted snapshot instead of having to
    # be inferred from the legacy 0-100 number.
    assert snapshot["interrupted_stage"] in {"synthesizing", "decoding", "encoding"}
    # And the fraction at interruption is the INTERRUPTED stage's own,
    # nonzero (but not-yet-complete) progress -- untouched by the
    # `set_stage("cancelled", ...)` call, which passes no `total=`, so
    # `fraction` keeps reading whatever the interrupted stage last computed
    # rather than being reset to 0 or left over from some other stage.
    assert 0 < snapshot["fraction"] < 1

    r = await client.get(f"/api/docs/{doc_id}/exports")
    assert r.status_code == 200
    item = next(i for i in r.json() if i["job_id"] == job_id)
    assert item["status"] == "cancelled"
    assert item["download_url"] is None

    # A second cancel on an already-cancelled job is a normal 409, not a 500.
    r = await client.post(f"/api/exports/{job_id}/cancel")
    assert r.status_code == 409


async def test_failed_export_persists_interrupted_stage(data_dir, tmp_path, client):
    """Mirrors the cancel-path assertion above for the `except Exception`
    branch of `_run_export` -- `tracker.set_stage("failed", str(exc))` goes
    through the same `ProgressTracker.set_stage()` as the cancel handler,
    so it should latch `interrupted_stage` the same way."""
    doc_id = "doc-export-fail-1"
    await _wire_fake_engine(client, doc_id, fail_synthesize=True)
    db = client.app.state.db

    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]

    row = await _poll_job_row(db, job_id, lambda r: r["status"] in ("done", "failed", "cancelled"))
    assert row["status"] == "failed", row

    assert row["progress_json"]
    snapshot = json.loads(row["progress_json"])
    assert snapshot["stage"] == "failed"
    assert snapshot["interrupted_stage"] == "synthesizing"


async def test_cancel_unknown_job_404s(data_dir, tmp_path, client):
    r = await client.post("/api/exports/job-does-not-exist/cancel")
    assert r.status_code == 404


async def test_cancel_already_done_job_409s(data_dir, tmp_path, client):
    doc_id = "doc-export-cancel-done"
    kokoro = await _wire_fake_engine(client, doc_id)  # fast (no slow_synthesize)
    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    job_id = r.json()["job_id"]

    deadline = time.monotonic() + 30.0
    job = None
    while time.monotonic() < deadline:
        r = await client.get(f"/api/jobs/{job_id}")
        job = r.json()
        if job["status"] in ("done", "failed"):
            break
        await asyncio.sleep(0.02)
    assert job["status"] == "done", job
    assert kokoro.synth_calls

    r = await client.post(f"/api/exports/{job_id}/cancel")
    assert r.status_code == 409


async def test_resubmitting_after_cancel_resumes_from_cache(data_dir, tmp_path, client):
    doc_id = "doc-export-cancel-2"
    kokoro = await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    db = client.app.state.db

    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    job_id = r.json()["job_id"]

    await _poll_job_row(db, job_id, _partial_progress)
    await client.post(f"/api/exports/{job_id}/cancel")
    cancelled_row = await _poll_job_row(db, job_id, lambda r: r["status"] == "cancelled")
    cancelled_snapshot = json.loads(cancelled_row["progress_json"])
    done_before = int(cancelled_snapshot["done"])
    assert 0 < done_before < len(INCLUDED_CHUNKS)

    # Ground-truth cross-check against the actual on-disk cache -- the
    # tracker's `done` count and `audio_store.status()` must agree on which
    # chunks survived the cancellation.
    actually_ready = sum(
        1
        for c in INCLUDED_CHUNKS
        if audio_store.status(c, doc_id, "kokoro", "v1", 1.0) == "ready"
    )
    assert actually_ready == done_before

    calls_before = len(kokoro.synth_calls)

    r2 = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    assert r2.status_code == 202, r2.text
    body2 = r2.json()
    job_id2 = body2["job_id"]
    assert job_id2 != job_id
    assert body2["resumed_from"] == {"done": done_before, "total": len(INCLUDED_CHUNKS)}

    deadline = time.monotonic() + 30.0
    job = None
    while time.monotonic() < deadline:
        r = await client.get(f"/api/jobs/{job_id2}")
        job = r.json()
        if job["status"] in ("done", "failed"):
            break
        await asyncio.sleep(0.02)
    assert job is not None and job["status"] == "done", job

    # Only the chunks that were still pending after the cancel got
    # (re)synthesized -- the cached ones were reused as-is.
    assert len(kokoro.synth_calls) - calls_before == len(INCLUDED_CHUNKS) - done_before

    r = await client.get(f"/api/docs/{doc_id}/exports")
    statuses = {i["job_id"]: i["status"] for i in r.json()}
    assert statuses[job_id] == "cancelled"
    assert statuses[job_id2] == "done"


async def test_trashing_a_book_cancels_its_running_export(data_dir, tmp_path, client):
    """#265: moving a book to the Trash stops its export, so no engine keeps
    preparing the whole book for a book in the Trash."""
    doc_id = "doc-export-trash-1"
    await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    db = client.app.state.db

    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await _poll_job_row(db, job_id, _partial_progress)

    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code in (200, 204), r.text

    row = await _poll_job_row(db, job_id, lambda r: r["status"] in ("cancelled", "done", "failed"))
    assert row["status"] == "cancelled", row
    assert row["finished_at"] is not None


async def test_trashing_a_book_stops_its_interrupted_export_from_resuming(data_dir, tmp_path, client):
    """#265: an export a shutdown left `pending` is marked cancelled when its
    book is trashed, so the next start doesn't resume it. Finished exports
    of the book are left alone."""
    from app.services import export

    doc_id = "doc-export-trash-2"
    await _wire_fake_engine(client, doc_id)
    db = client.app.state.db
    params = json.dumps({"format": "mp3", "engine_id": "kokoro", "voice_id": "v1"})
    await write(
        db,
        "INSERT INTO jobs (id, doc_id, kind, status, progress, params_json, created_at) "
        "VALUES ('job-pending', ?, 'export', 'pending', 0, ?, 'now'), "
        "('job-done', ?, 'export', 'done', 1, ?, 'now')",
        (doc_id, params, doc_id, params),
    )

    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code in (200, 204), r.text

    cur = await db.execute("SELECT id, status, finished_at FROM jobs WHERE doc_id = ? ORDER BY id", (doc_id,))
    rows = {row["id"]: dict(row) for row in await cur.fetchall()}
    assert rows["job-pending"]["status"] == "cancelled"
    assert rows["job-pending"]["finished_at"] is not None
    assert rows["job-done"]["status"] == "done"

    app = client.app
    n = await export.resume_interrupted_exports(
        db=db, bus=app.state.bus, engines=app.state.engines, background_tasks=set()
    )
    assert n == 0


# -- moving the book to the Trash (#265) -------------------------------------


async def test_trashing_the_book_cancels_its_running_export(data_dir, tmp_path, client):
    doc_id = "doc-export-trash-1"
    kokoro = await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    db = client.app.state.db
    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    job_id = r.json()["job_id"]
    await _poll_job_row(db, job_id, _partial_progress)

    assert (await client.delete(f"/api/docs/{doc_id}")).status_code == 204
    row = await _poll_job_row(db, job_id, lambda r: r["status"] in ("cancelled", "done", "failed"))
    assert row["status"] == "cancelled", row
    # No engine keeps making the book's audio: at most the part in flight.
    calls = len(kokoro.synth_calls)
    await asyncio.sleep(0.6)
    assert len(kokoro.synth_calls) <= calls + 1
    assert len(kokoro.synth_calls) < len(INCLUDED_CHUNKS)


async def test_trashing_the_book_cancels_an_interrupted_export_for_good(data_dir, tmp_path, client):
    from app.services import export

    doc_id = "doc-export-trash-2"
    await _wire_fake_engine(client, doc_id)
    db = client.app.state.db
    params = json.dumps({"format": "m4b", "engine_id": "kokoro", "voice_id": "v1", "speed": 1.0})
    for job_id, status in (("job-left", "pending"), ("job-done", "done")):
        await write(
            db,
            "INSERT INTO jobs (id, doc_id, kind, status, progress, params_json, created_at) "
            "VALUES (?, ?, 'export', ?, 0, ?, 'now')", (job_id, doc_id, status, params),
        )

    assert (await client.delete(f"/api/docs/{doc_id}")).status_code == 204
    statuses = {r["id"]: r["status"] for r in await (await db.execute("SELECT id, status FROM jobs")).fetchall()}
    assert statuses["job-left"] == "cancelled" and statuses["job-done"] == "done"
    app = client.app
    resumed = await export.resume_interrupted_exports(
        db=db, bus=app.state.bus, engines=app.state.engines, background_tasks=set()
    )
    assert resumed == 0
