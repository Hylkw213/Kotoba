"""Audio retention (docs/audio-retention-plan.md): settings, last-used
bumps, backfill, hourly cleanup, storage listing, delete-audio, delivery.
Everything runs against the tmp `data_dir` fixture -- never the real library.
"""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import time

import pytest

from app.config import get_docs_dir
from app.services import audio_retention, audio_store
from tests.conftest import read_sse
from tests.test_export import _insert_doc, _write_doc_files


def _iso(days_ago: float) -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
    ).isoformat()


def _make_audio(doc_id: str, n: int = 2, voice: str = "af_heart") -> int:
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", voice, 1.0)
    d.mkdir(parents=True, exist_ok=True)
    total = 0
    for i in range(n):
        (d / f"c{i}.opus").write_bytes(b"x" * 100)
        (d / f"c{i}.json").write_bytes(b"y" * 10)
        total += 110
    return total


async def _doc(client, doc_id: str, *, last_used: str | None = None, **cols) -> None:
    _write_doc_files(doc_id)
    db = client.app.state.db
    await _insert_doc(db, doc_id, title=f"Book {doc_id}")
    await db.execute("UPDATE documents SET audio_last_used_at = ? WHERE id = ?", (last_used, doc_id))
    for k, v in cols.items():
        await db.execute(f"UPDATE documents SET {k} = ? WHERE id = ?", (v, doc_id))
    await db.commit()


async def _last_used(client, doc_id: str):
    cur = await client.app.state.db.execute(
        "SELECT audio_last_used_at FROM documents WHERE id = ?", (doc_id,)
    )
    return (await cur.fetchone())["audio_last_used_at"]


@pytest.fixture(autouse=True)
def _reset_throttle():
    audio_retention.reset_throttle()
    yield
    audio_retention.reset_throttle()


# -- settings ----------------------------------------------------------------


async def test_retention_settings_defaults_and_roundtrip(client):
    body = (await client.get("/api/settings")).json()
    assert body["keep_synthesized_audio"] is False
    assert body["audio_retention_days"] == 7
    r = await client.put("/api/settings", json={"keep_synthesized_audio": True, "audio_retention_days": 30})
    assert r.status_code == 200
    assert r.json()["keep_synthesized_audio"] is True
    assert r.json()["audio_retention_days"] == 30
    assert (await client.get("/api/settings")).json()["audio_retention_days"] == 30


@pytest.mark.parametrize("days", [0, -1, 366])
async def test_retention_days_validated(client, days):
    r = await client.put("/api/settings", json={"audio_retention_days": days})
    assert r.status_code == 422


# -- last-used bumps ---------------------------------------------------------


async def test_touch_is_throttled_to_once_a_minute(client, monkeypatch):
    await _doc(client, "d-touch")
    db = client.app.state.db
    now = [1000.0]
    monkeypatch.setattr(audio_retention.time, "monotonic", lambda: now[0])
    assert await audio_retention.touch(db, "d-touch") is True
    first = await _last_used(client, "d-touch")
    assert first is not None
    now[0] += 30
    assert await audio_retention.touch(db, "d-touch") is False
    assert await _last_used(client, "d-touch") == first
    now[0] += 31
    assert await audio_retention.touch(db, "d-touch") is True


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")
async def test_serving_chunk_audio_bumps_last_used(client):
    from tests.test_export import CHUNKS

    doc_id = "d-serve"
    await _doc(client, doc_id)
    chunk = CHUNKS[0]
    # A real ready chunk: write through the store's on-disk contract.
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", "af_heart", 1.0)
    d.mkdir(parents=True)
    import json

    # Real Ogg/Opus: the route pads it with silence before serving it.
    opus = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000",
         "-t", "0.5", "-c:a", "libopus", "-b:a", "24k", "-ac", "1", "-ar", "24000", "-f", "ogg", "pipe:1"],
        capture_output=True, check=True,
    ).stdout
    (d / f"{chunk['id']}.opus").write_bytes(opus)
    (d / f"{chunk['id']}.json").write_text(
        json.dumps({"text_hash": chunk["text_hash"], "words": [], "duration_s": 1.0})
    )
    assert await _last_used(client, doc_id) is None
    r = await client.get(
        f"/api/docs/{doc_id}/audio/{chunk['id']}.opus", params={"e": "kokoro", "v": "af_heart", "s": 1.0}
    )
    assert r.status_code == 200, r.text
    assert await _last_used(client, doc_id) is not None


# -- backfill ----------------------------------------------------------------


async def test_backfill_stamps_only_docs_with_audio_on_disk(client):
    await _doc(client, "d-audio")
    await _doc(client, "d-empty")
    await _doc(client, "d-stamped", last_used=_iso(30))
    _make_audio("d-audio")
    _make_audio("d-stamped")
    n = await audio_retention.backfill_last_used(client.app.state.db)
    assert n == 1
    stamp = await _last_used(client, "d-audio")
    assert stamp is not None
    assert datetime.datetime.fromisoformat(stamp) > datetime.datetime.now(
        datetime.timezone.utc
    ) - datetime.timedelta(minutes=1)
    assert await _last_used(client, "d-empty") is None
    # Existing stamp untouched.
    assert await _last_used(client, "d-stamped") == (await _last_used(client, "d-stamped"))
    assert datetime.datetime.fromisoformat(await _last_used(client, "d-stamped")) < datetime.datetime.now(
        datetime.timezone.utc
    ) - datetime.timedelta(days=29)


async def test_unstamped_doc_is_never_deleted_by_cleanup(client):
    await _doc(client, "d-null")
    _make_audio("d-null")
    result = await audio_retention.cleanup_expired(client.app)
    assert result.deleted == []
    assert (get_docs_dir() / "d-null" / "audio").exists()


# -- cleanup -----------------------------------------------------------------


async def test_cleanup_deletes_old_unused_audio_and_emits_event(client):
    await _doc(client, "d-old", last_used=_iso(10))
    await _doc(client, "d-fresh", last_used=_iso(1))
    _make_audio("d-old")
    _make_audio("d-fresh")
    db = client.app.state.db
    await db.execute(
        "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status) "
        "VALUES ('d-old','c0','kokoro','af_heart',1.0,'ready')"
    )
    await db.commit()
    # Exports must survive.
    exp = get_docs_dir() / "d-old" / "exports"
    exp.mkdir()
    (exp / "e.m4b").write_bytes(b"m")

    import asyncio

    sse = asyncio.create_task(
        read_sse(client.app, "/api/events", stop_events={"storage.changed"}, timeout=10)
    )
    await asyncio.sleep(0.2)
    result = await audio_retention.cleanup_expired(client.app)
    assert result.deleted == ["d-old"]
    assert not (get_docs_dir() / "d-old" / "audio").exists()
    assert (get_docs_dir() / "d-fresh" / "audio").exists()
    assert (exp / "e.m4b").exists()
    cur = await db.execute("SELECT COUNT(*) AS n FROM chunk_audio WHERE doc_id = 'd-old'")
    assert (await cur.fetchone())["n"] == 0
    _status, events = await sse
    assert any(ev == "storage.changed" for ev, _ in events)


async def test_cleanup_skipped_when_keep_switch_on(client):
    await _doc(client, "d-old", last_used=_iso(100))
    _make_audio("d-old")
    await client.put("/api/settings", json={"keep_synthesized_audio": True})
    result = await audio_retention.cleanup_expired(client.app)
    assert result.deleted == []
    assert (get_docs_dir() / "d-old" / "audio").exists()


async def test_cleanup_respects_retention_days(client):
    await _doc(client, "d-5", last_used=_iso(5))
    _make_audio("d-5")
    await client.put("/api/settings", json={"audio_retention_days": 10})
    assert (await audio_retention.cleanup_expired(client.app)).deleted == []
    await client.put("/api/settings", json={"audio_retention_days": 3})
    assert (await audio_retention.cleanup_expired(client.app)).deleted == ["d-5"]


async def test_cleanup_skips_playing_queued_and_exporting(client):
    await _doc(client, "d-play", last_used=_iso(30))
    await _doc(client, "d-queue", last_used=_iso(30), background_synthesis=1, queue_position=0)
    await _doc(client, "d-exp", last_used=_iso(30))
    await _doc(client, "d-gone", last_used=_iso(30))
    for d in ("d-play", "d-queue", "d-exp", "d-gone"):
        _make_audio(d)
    db = client.app.state.db
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('j1','d-exp','export','running','now')"
    )
    await db.commit()
    client.app.state.scheduler._playing["d-play"] = time.monotonic()

    result = await audio_retention.cleanup_expired(client.app)
    assert result.deleted == ["d-gone"]
    assert sorted(result.skipped) == ["d-exp", "d-play", "d-queue"]
    for d in ("d-play", "d-queue", "d-exp"):
        assert (get_docs_dir() / d / "audio").exists()


# -- storage listing ---------------------------------------------------------


async def test_storage_listing(client):
    await _doc(client, "d-big", last_used=_iso(2))
    await _doc(client, "d-small", last_used=_iso(1))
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
    assert body["keep_synthesized_audio"] is False
    assert body["audio_retention_days"] == 7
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
    assert d["last_used_at"] is not None
    expected = datetime.datetime.fromisoformat(d["last_used_at"]) + datetime.timedelta(days=7)
    assert datetime.datetime.fromisoformat(d["expires_at"]) == expected

    await client.put("/api/settings", json={"keep_synthesized_audio": True})
    body = (await client.get("/api/storage/audio")).json()
    assert body["keep_synthesized_audio"] is True
    assert all(x["expires_at"] is None for x in body["docs"])


# -- DELETE /api/docs/{id}/audio ---------------------------------------------


async def test_delete_doc_audio(client):
    await _doc(client, "d-del", last_used=_iso(1))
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
    await _doc(client, "d-pl", last_used=_iso(1))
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


async def test_delivered_deletes_export_when_not_keeping(client):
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


async def test_delivered_keeps_export_when_keeping(client):
    await client.put("/api/settings", json={"keep_synthesized_audio": True})
    job_id, f = await _done_export(client, "d-keep")
    assert (await client.post(f"/api/exports/{job_id}/delivered")).status_code == 204
    assert f.exists()
    assert (await client.get(f"/api/exports/{job_id}/download")).status_code == 200
    item = (await client.get("/api/docs/d-keep/exports")).json()[0]
    assert item["delivered_at"] is not None and item["file_present"] is True


async def test_delivered_unknown_404_and_unfinished_409(client):
    assert (await client.post("/api/exports/nope/delivered")).status_code == 404
    await _doc(client, "d-run")
    db = client.app.state.db
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('jr','d-run','export','running','now')"
    )
    await db.commit()
    assert (await client.post("/api/exports/jr/delivered")).status_code == 409


# -- downloaded ('full') books never expire ----------------------------------


async def test_cleanup_skips_downloaded_full_mode_docs(client):
    await _doc(client, "d-full", last_used=_iso(300), audio_mode="full")  # finished download: not queued
    await _doc(client, "d-save", last_used=_iso(300), audio_mode="save")
    _make_audio("d-full")
    _make_audio("d-save")

    result = await audio_retention.cleanup_expired(client.app)
    assert result.deleted == ["d-save"]
    assert (get_docs_dir() / "d-full" / "audio").exists()
    assert await _last_used(client, "d-full") is not None


async def test_storage_listing_flags_downloaded_and_has_no_expiry(client):
    await _doc(client, "d-full", last_used=_iso(2), audio_mode="full")
    await _doc(client, "d-save", last_used=_iso(2))
    _make_audio("d-full")
    _make_audio("d-save")
    docs = {d["doc_id"]: d for d in (await client.get("/api/storage/audio")).json()["docs"]}
    assert docs["d-full"]["downloaded"] is True and docs["d-full"]["expires_at"] is None
    assert docs["d-save"]["downloaded"] is False and docs["d-save"]["expires_at"] is not None


async def test_delete_audio_of_downloaded_idle_doc_sets_save_but_409_while_exporting(client):
    await _doc(client, "d-full", last_used=_iso(1), audio_mode="full")
    await _doc(client, "d-exp", last_used=_iso(1), audio_mode="full", background_synthesis=1, queue_position=0)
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
