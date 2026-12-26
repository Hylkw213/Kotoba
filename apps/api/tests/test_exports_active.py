"""`GET /api/exports` -- active export jobs across documents."""

from __future__ import annotations

import json

from tests.test_export import _insert_doc
from tests.dbwrite import write


async def _job(db, jid, doc_id, status, kind="export", fmt="mp3"):
    await write(
        db,
        "INSERT INTO jobs (id, doc_id, kind, status, progress, message, params_json, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (jid, doc_id, kind, status, 12.5, "msg", json.dumps({"format": fmt}), f"2026-01-01T00:00:0{len(jid) % 9}"),
    )


async def test_lists_pending_and_running_only(client):
    db = client.app.state.db
    await _insert_doc(db, "d1", "Book One")
    await _job(db, "j-run", "d1", "running")
    await _job(db, "j-pend", "d1", "pending", fmt="m4b")
    await _job(db, "j-done", "d1", "done")
    await _job(db, "j-ext", "d1", "running", kind="extract")
    r = await client.get("/api/exports")
    assert r.status_code == 200
    got = {x["job_id"]: x for x in r.json()}
    assert set(got) == {"j-run", "j-pend"}
    assert got["j-run"]["title"] == "Book One"
    assert got["j-run"]["doc_id"] == "d1"
    assert got["j-pend"]["format"] == "m4b"
    assert got["j-run"]["progress"] == 12.5


async def test_status_filter_and_validation(client):
    db = client.app.state.db
    await _insert_doc(db, "d1")
    await _job(db, "j-done", "d1", "done")
    r = await client.get("/api/exports?status=done")
    assert [x["job_id"] for x in r.json()] == ["j-done"]
    assert (await client.get("/api/exports?status=bogus")).status_code == 422
