"""`GET /api/docs/{doc_id}/exports` and `DELETE /api/exports/{job_id}` —
list a document's past export jobs (from the `jobs` table, `kind='export'`)
and remove one (file + row).

Follows `test_export.py`'s fixtures: `_write_doc_files`/`_insert_doc` write
the minimal doc-dir + `documents` row a `POST .../exports` needs, and the
full ASGI `client` fixture drives the router the same way
`test_get_job_and_download_endpoints` does, with a `FakeEngine` transport
swapped into `EngineManager` so synthesis never touches a real engine.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

import pytest

from app.config import EngineConfig
from tests.fake_engine import FakeEngine, make_transport
from tests.test_export import _insert_doc, _write_doc_files
from tests.dbwrite import write

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not available on this host",
)


async def _wire_fake_engine(client, doc_id: str) -> FakeEngine:
    """Mirrors `test_export.py::_start_and_finish_export`'s setup, minus
    submitting the export itself: writes doc files/row and swaps a
    `FakeEngine` transport into the running app's `EngineManager`."""
    _write_doc_files(doc_id)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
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


async def _submit_export(client, doc_id: str, **body_overrides) -> str:
    body = {"format": "m4b"}
    body.update(body_overrides)
    r = await client.post(f"/api/docs/{doc_id}/exports", json=body)
    assert r.status_code == 202, r.text
    return r.json()["job_id"]


async def _wait_for_status(client, job_id: str, *statuses: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    job = None
    while time.monotonic() < deadline:
        r = await client.get(f"/api/jobs/{job_id}")
        assert r.status_code == 200
        job = r.json()
        if job["status"] in statuses:
            return job
        await asyncio.sleep(0.05)
    raise TimeoutError(f"job {job_id} did not reach {statuses} in {timeout}s: last={job}")


async def test_list_exports_empty_for_doc_with_no_exports(data_dir, tmp_path, client):
    doc_id = "doc-explist-empty"
    await _wire_fake_engine(client, doc_id)
    r = await client.get(f"/api/docs/{doc_id}/exports")
    assert r.status_code == 200
    assert r.json() == []


async def test_list_exports_unknown_doc_404s(data_dir, tmp_path, client):
    r = await client.get("/api/docs/doc-does-not-exist/exports")
    assert r.status_code == 404


async def test_list_exports_reports_done_job_with_size_and_download_url(data_dir, tmp_path, client):
    doc_id = "doc-explist-done"
    await _wire_fake_engine(client, doc_id)
    job_id = await _submit_export(client, doc_id, format="m4b", include_skippable=False)
    await _wait_for_status(client, job_id, "done", "failed")

    r = await client.get(f"/api/docs/{doc_id}/exports")
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 1
    item = items[0]
    assert item["job_id"] == job_id
    assert item["status"] == "done"
    assert item["format"] == "m4b"
    assert item["engine_id"] == "kokoro"
    assert item["voice_id"] == "v1"
    assert item["speed"] == 1.0
    assert item["include_skippable"] is False
    assert item["progress"] == 100
    assert item["size_bytes"] and item["size_bytes"] > 0
    assert item["filename"] and item["filename"].endswith(".m4b")
    assert item["download_url"] == f"/api/exports/{job_id}/download"
    assert item["created_at"]
    assert item["finished_at"]

    # the download link the list points to actually serves the file.
    dl = await client.get(item["download_url"])
    assert dl.status_code == 200
    assert len(dl.content) == item["size_bytes"]


async def test_list_exports_newest_first(data_dir, tmp_path, client):
    doc_id = "doc-explist-order"
    await _wire_fake_engine(client, doc_id)
    job1 = await _submit_export(client, doc_id, format="m4b")
    await _wait_for_status(client, job1, "done", "failed")
    job2 = await _submit_export(client, doc_id, format="mp3")
    await _wait_for_status(client, job2, "done", "failed")

    r = await client.get(f"/api/docs/{doc_id}/exports")
    items = r.json()
    assert [i["job_id"] for i in items] == [job2, job1]
    assert items[0]["format"] == "mp3"
    assert items[1]["format"] == "m4b"


async def test_list_exports_running_job_has_no_download_url(data_dir, tmp_path, client):
    doc_id = "doc-explist-running"
    await _wire_fake_engine(client, doc_id)
    job_id = await _submit_export(client, doc_id, format="m4b")

    # Don't wait for completion -- list it while (probably) still running or
    # freshly done; either way a non-`done` snapshot must carry no
    # size/filename/download_url, and once it settles the list must be
    # internally consistent (a `done` row DOES carry them).
    r = await client.get(f"/api/docs/{doc_id}/exports")
    item = next(i for i in r.json() if i["job_id"] == job_id)
    if item["status"] != "done":
        assert item["download_url"] is None
        assert item["size_bytes"] is None
        assert item["filename"] is None

    await _wait_for_status(client, job_id, "done", "failed")
    r = await client.get(f"/api/docs/{doc_id}/exports")
    item = next(i for i in r.json() if i["job_id"] == job_id)
    assert item["status"] == "done"
    assert item["download_url"] is not None


async def test_list_exports_reports_missing_when_file_deleted(data_dir, tmp_path, client):
    doc_id = "doc-explist-missing"
    await _wire_fake_engine(client, doc_id)
    job_id = await _submit_export(client, doc_id, format="m4b")
    job = await _wait_for_status(client, job_id, "done", "failed")
    assert job["status"] == "done"

    Path(job["result_path"]).unlink()

    r = await client.get(f"/api/docs/{doc_id}/exports")
    item = next(i for i in r.json() if i["job_id"] == job_id)
    assert item["status"] == "missing"
    assert item["download_url"] is None
    assert item["size_bytes"] is None


async def test_delete_export_removes_file_and_job_row(data_dir, tmp_path, client):
    doc_id = "doc-explist-delete"
    await _wire_fake_engine(client, doc_id)
    job_id = await _submit_export(client, doc_id, format="m4b")
    job = await _wait_for_status(client, job_id, "done", "failed")
    result_path = Path(job["result_path"])
    assert result_path.exists()

    r = await client.delete(f"/api/exports/{job_id}")
    assert r.status_code == 204

    assert not result_path.exists()

    r = await client.get(f"/api/jobs/{job_id}")
    assert r.status_code == 404

    r = await client.get(f"/api/docs/{doc_id}/exports")
    assert r.json() == []


async def test_delete_export_unknown_job_404s(data_dir, tmp_path, client):
    r = await client.delete("/api/exports/job-does-not-exist")
    assert r.status_code == 404


async def test_delete_export_is_idempotent_404_on_second_call(data_dir, tmp_path, client):
    doc_id = "doc-explist-delete-twice"
    await _wire_fake_engine(client, doc_id)
    job_id = await _submit_export(client, doc_id, format="m4b")
    await _wait_for_status(client, job_id, "done", "failed")

    r1 = await client.delete(f"/api/exports/{job_id}")
    assert r1.status_code == 204
    r2 = await client.delete(f"/api/exports/{job_id}")
    assert r2.status_code == 404


async def test_download_of_a_deleted_export_says_so_with_410(data_dir, tmp_path, client):
    """#241: a phone with the export in its inbox must learn it is gone for
    good, not "not ready" (which it would retry forever)."""
    doc_id = "doc-explist-download-deleted"
    await _wire_fake_engine(client, doc_id)
    job_id = await _submit_export(client, doc_id, format="m4b")
    await _wait_for_status(client, job_id, "done", "failed")
    assert (await client.delete(f"/api/exports/{job_id}")).status_code == 204

    r = await client.get(f"/api/exports/{job_id}/download")
    assert r.status_code == 410
    assert r.json()["detail"] == "export deleted"
    assert (await client.head(f"/api/exports/{job_id}/download")).status_code == 410


async def test_download_of_an_unfinished_export_is_still_not_ready(data_dir, tmp_path, client):
    doc_id = "doc-explist-download-running"
    await _wire_fake_engine(client, doc_id)
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO jobs (id, doc_id, kind, status, progress, created_at) VALUES (?, ?, 'export', 'running', 0, ?)",
        ("job-running-241", doc_id, "2026-12-22T00:00:00Z"),
    )
    r = await client.get("/api/exports/job-running-241/download")
    assert r.status_code == 404
    assert r.json()["detail"] == "export not ready"
