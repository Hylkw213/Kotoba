"""Export timeline sidecar (`<export>.timeline.json`) + `GET /api/exports/{id}/timeline`."""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_export import (  # noqa: F401  (fixtures/helpers shared with test_export)
    CHUNKS,
    _ffprobe_chapters,
    _ffprobe_duration,
    _start_and_finish_export,
    pytestmark,
)


async def _result_path(client, job_id: str) -> Path:
    cur = await client.app.state.db.execute("SELECT result_path FROM jobs WHERE id = ?", (job_id,))
    return Path((await cur.fetchone())["result_path"])


async def test_timeline_sidecar_matches_chapters_and_endpoint(data_dir, tmp_path, client):
    job_id = await _start_and_finish_export(client, "doc-export-timeline")
    out = await _result_path(client, job_id)
    sidecar = out.with_name(out.name + ".timeline.json")
    assert sidecar.exists()

    r = await client.get(f"/api/exports/{job_id}/timeline")
    assert r.status_code == 200
    tl = r.json()
    assert tl == json.loads(sidecar.read_text())
    assert tl["export_id"] == out.stem
    assert tl["doc_id"] == "doc-export-timeline"

    # chapters agree with the m4b chapter atoms
    probed = _ffprobe_chapters(out)
    assert [c["title"] for c in tl["chapters"]] == [c["tags"]["title"] for c in probed]
    for c, p in zip(tl["chapters"], probed):
        assert abs(c["start_ms"] - float(p["start_time"]) * 1000) <= 2
        assert abs(c["end_ms"] - float(p["end_time"]) * 1000) <= 2
    assert tl["chapters"][0]["start_ms"] == 0
    assert tl["chapters"][-1]["end_ms"] == tl["duration_ms"]
    assert abs(tl["duration_ms"] / 1000 - _ffprobe_duration(out)) < 0.5

    # segments: footnote chunk (3) excluded; first sentence id; contiguous (each
    # chunk's audio is followed by its tail pause, see chunk_pause)
    included = [c for c in CHUNKS if c["block_id"] != "fn1"]
    segs = tl["segments"]
    assert [s["chunk_id"] for s in segs] == [c["id"] for c in included]
    assert [s["sentence_id"] for s in segs] == [c["sentence_ids"][0] for c in included]
    assert [s["sentence_ids"] for s in segs] == [list(c["sentence_ids"]) for c in included]
    prev_end = 0
    for s in segs:
        assert s["end_ms"] > s["start_ms"]
        assert abs(s["start_ms"] - prev_end) <= 2
        prev_end = s["end_ms"]
    assert segs[-1]["end_ms"] == tl["duration_ms"]
    # each chapter starts at its heading's audio (the first segment's start),
    # the silence before it being the previous chapter's tail
    assert tl["chapters"][1]["start_ms"] == segs[2]["start_ms"]
    assert tl["chapters"][2]["start_ms"] == segs[5 - 1]["start_ms"]


async def test_timeline_404s_and_delete_removes_sidecar(data_dir, tmp_path, client):
    assert (await client.get("/api/exports/nope/timeline")).status_code == 404

    job_id = await _start_and_finish_export(client, "doc-export-timeline-del")
    out = await _result_path(client, job_id)
    sidecar = out.with_name(out.name + ".timeline.json")

    # old export (no sidecar) -> 404
    sidecar.rename(sidecar.with_name("moved"))
    assert (await client.get(f"/api/exports/{job_id}/timeline")).status_code == 404
    sidecar.with_name("moved").rename(sidecar)
    assert (await client.get(f"/api/exports/{job_id}/timeline")).status_code == 200

    assert (await client.delete(f"/api/exports/{job_id}")).status_code == 204
    assert not out.exists() and not sidecar.exists()
    assert (await client.get(f"/api/exports/{job_id}/timeline")).status_code == 404
