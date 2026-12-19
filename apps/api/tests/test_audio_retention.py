"""Synthesized audio on disk (services/audio_retention.py): storage listing,
delete-audio, delivery. Everything runs against the tmp `data_dir` fixture --
never the real library.
"""

from __future__ import annotations

import os
import time

from app.config import get_docs_dir
from app.services import audio_store
from tests.test_export import _insert_doc, _write_doc_files


def _make_audio(doc_id: str, n: int = 2, voice: str = "af_heart") -> int:
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", voice, 1.0)
    d.mkdir(parents=True, exist_ok=True)
    total = 0
    for i in range(n):
        (d / f"c{i}.opus").write_bytes(b"x" * 100)
        (d / f"c{i}.json").write_bytes(b"y" * 10)
        total += 110
    return total


async def _doc(client, doc_id: str, **cols) -> None:
    _write_doc_files(doc_id)
    db = client.app.state.db
    await _insert_doc(db, doc_id, title=f"Book {doc_id}")
    for k, v in cols.items():
        await db.execute(f"UPDATE documents SET {k} = ? WHERE id = ?", (v, doc_id))
    await db.commit()


# -- storage listing ---------------------------------------------------------


async def test_storage_listing(client):
    await _doc(client, "d-big")
    await _doc(client, "d-small")
    await _doc(client, "d-none")
    big = _make_audio("d-big", n=3) + _make_audio("d-big", n=1, voice="am_adam")
    small = _make_audio("d-small", n=1)
    exp = get_docs_dir() / "d-big" / "exports"
    exp.mkdir()
    (exp / "e.m4b").write_bytes(b"m" * 50)
    (exp / "e.m4b.timeline.json").write_bytes(b"t" * 5)
    db = client.app.state.db
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, result_path, params_json, created_at) "
        "VALUES ('j-e','d-big','export','done',?, '{\"format\":\"m4b\"}','now')",
        (str(exp / "e.m4b"),),
    )
    await db.commit()

    body = (await client.get("/api/storage/audio")).json()
    assert [d["doc_id"] for d in body["docs"]] == ["d-big", "d-small"]  # d-none omitted, sorted desc
    d = body["docs"][0]
    assert d["audio_bytes"] == big
    assert d["exports_bytes"] == 55
    assert d["total_bytes"] == big + 55
    assert body["total_bytes"] == big + 55 + small
    assert d["exports"] == [{"job_id": "j-e", "format": "m4b", "bytes": 55}]
    voices = {v["voice_id"]: v for v in d["voices"]}
    assert voices["af_heart"]["chunks_ready"] == 3 and voices["af_heart"]["bytes"] == 330
    assert voices["am_adam"]["chunks_ready"] == 1
    from tests.test_export import CHUNKS

    assert voices["af_heart"]["chunks_total"] == len(CHUNKS)

# -- DELETE /api/docs/{id}/audio ---------------------------------------------


async def test_delete_doc_audio(client):
    await _doc(client, "d-del")
    _make_audio("d-del")
    exp = get_docs_dir() / "d-del" / "exports"
    exp.mkdir()
    (exp / "e.m4b").write_bytes(b"m")
    r = await client.delete("/api/docs/d-del/audio")
    assert r.status_code == 204
    assert not (get_docs_dir() / "d-del" / "audio").exists()
    assert (exp / "e.m4b").exists()
    assert (await client.delete("/api/docs/nope/audio")).status_code == 404


async def test_delete_doc_audio_409_while_playing_ok_after_stop(client):
    await _doc(client, "d-pl")
    _make_audio("d-pl")
    client.app.state.scheduler._playing["d-pl"] = time.monotonic()
    assert (await client.delete("/api/docs/d-pl/audio")).status_code == 409
    assert (get_docs_dir() / "d-pl" / "audio").exists()
    client.app.state.scheduler.pause("d-pl")
    assert (await client.delete("/api/docs/d-pl/audio")).status_code == 204


# -- delivered ---------------------------------------------------------------


async def _done_export(client, doc_id: str) -> tuple[str, "object"]:
    await _doc(client, doc_id)
    exp = get_docs_dir() / doc_id / "exports"
    exp.mkdir(parents=True)
    f = exp / "exp-1.m4b"
    f.write_bytes(b"m")
    (exp / "exp-1.m4b.timeline.json").write_text("{}")
    db = client.app.state.db
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, result_path, params_json, created_at) "
        "VALUES ('job-d','%s','export','done',?, '{\"format\":\"m4b\"}','now')" % doc_id,
        (str(f),),
    )
    await db.commit()
    return "job-d", f


async def test_delivered_deletes_export(client):
    job_id, f = await _done_export(client, "d-dl")
    assert (await client.get(f"/api/exports/{job_id}/download")).status_code == 200
    r = await client.post(f"/api/exports/{job_id}/delivered")
    assert r.status_code == 204
    assert not f.exists()
    assert not f.with_name(f.name + ".timeline.json").exists()
    assert (await client.get(f"/api/exports/{job_id}/download")).status_code == 410
    assert (await client.get(f"/api/exports/{job_id}/timeline")).status_code == 410
    item = (await client.get("/api/docs/d-dl/exports")).json()[0]
    assert item["status"] == "done"
    assert item["file_present"] is False
    assert item["delivered_at"] is not None
    assert item["download_url"] is None
    # Idempotent.
    assert (await client.post(f"/api/exports/{job_id}/delivered")).status_code == 204


async def test_delivered_unknown_404_and_unfinished_409(client):
    assert (await client.post("/api/exports/nope/delivered")).status_code == 404
    await _doc(client, "d-run")
    db = client.app.state.db
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('jr','d-run','export','running','now')"
    )
    await db.commit()
    assert (await client.post("/api/exports/jr/delivered")).status_code == 409


# -- downloaded ('full') books ----------------------------------------------


async def test_storage_listing_flags_downloaded(client):
    await _doc(client, "d-full", audio_mode="full")
    await _doc(client, "d-save")
    _make_audio("d-full")
    _make_audio("d-save")
    docs = {d["doc_id"]: d for d in (await client.get("/api/storage/audio")).json()["docs"]}
    assert docs["d-full"]["downloaded"] is True
    assert docs["d-save"]["downloaded"] is False


async def test_delete_audio_of_downloaded_idle_doc_sets_save_but_409_while_exporting(client):
    await _doc(client, "d-full", audio_mode="full")
    await _doc(client, "d-exp", audio_mode="full", background_synthesis=1, queue_position=0)
    _make_audio("d-full")
    _make_audio("d-exp")
    db = client.app.state.db
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('j1','d-exp','export','running','now')"
    )
    await db.commit()

    assert (await client.delete("/api/docs/d-exp/audio")).status_code == 409
    cur = await db.execute("SELECT audio_mode, queue_position FROM documents WHERE id='d-exp'")
    row = await cur.fetchone()
    assert (row["audio_mode"], row["queue_position"]) == ("full", 0)  # untouched on refusal

    assert (await client.delete("/api/docs/d-full/audio")).status_code == 204
    cur = await db.execute("SELECT audio_mode FROM documents WHERE id='d-full'")
    assert (await cur.fetchone())["audio_mode"] == "save"


def test_scan_sizes_follow_renames_and_deletes(tmp_path):
    """The per-directory size cache sees a file renamed into place (how
    audio_store writes), and forgets a deleted tree."""
    from app.services import audio_retention as ar
    from app.services import audio_store

    base = tmp_path / "audio" / "kokoro" / "af_heart" / audio_store.speed_key(audio_store.BASE_SPEED)
    base.mkdir(parents=True)
    (base / "c1.opus").write_bytes(b"x" * 10)
    scan = ar._scan_audio_dir(tmp_path / "audio")
    assert scan[("kokoro", "af_heart")] == {"bytes": 10, "chunks_ready": 1}

    tmp = base / "c2.opus.tmp"
    tmp.write_bytes(b"y" * 7)
    tmp.replace(base / "c2.opus")
    os.utime(base, ns=(1, 1))  # differ even on a coarse clock
    scan = ar._scan_audio_dir(tmp_path / "audio")
    assert scan[("kokoro", "af_heart")] == {"bytes": 17, "chunks_ready": 2}

    audio_store.remove_tree(tmp_path / "audio", True)
    ar._forget_dirs(tmp_path / "audio")
    assert ar._scan_audio_dir(tmp_path / "audio") == {}
    assert not any(k.startswith(str(tmp_path)) for k in ar._DIR_CACHE)
