"""Audio on other drives (services/audio_locations.py, audio_moves.py)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
from pathlib import Path

import pytest

from app.config import get_data_dir, get_docs_dir
from app.services import audio_locations as places
from app.services import audio_moves, audio_store, backup, disk_space, doc_files, drives
from tests.dbwrite import write
from tests.test_audio_retention import _doc, _make_audio


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    monkeypatch.setattr(audio_moves, "WATCH_S", 0.05)
    monkeypatch.setattr(audio_moves, "HEADROOM_BYTES", 0)
    disk_space.reset()
    yield
    disk_space.reset()


async def _add(client, path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    r = await client.post("/api/storage/locations", json={"path": str(path)})
    assert r.status_code == 201, r.text
    return r.json()["locations"][-1]["id"]


async def _move(client, to: str, *doc_ids: str) -> dict:
    assert (await client.post("/api/storage/moves", json={"doc_ids": doc_ids, "to": to})).status_code == 200
    return await _until_moved(client)


async def _until_moved(client) -> dict:
    for _ in range(200):
        body = (await client.get("/api/storage/locations")).json()
        if all(m["state"] == "failed" for m in body["moves"]):
            return body
        await asyncio.sleep(0.05)
    raise AssertionError(body)


def _files(top) -> dict[str, bytes]:
    return {str(p.relative_to(top)): p.read_bytes() for p in top.rglob("*") if p.is_file()}


def _unplug(path):
    """What an unmounted drive looks like: its folder isn't there."""
    away = path.with_name(path.name + "-unplugged")
    path.rename(away)
    places.look()
    return lambda: (shutil.rmtree(path, ignore_errors=True), away.rename(path), places.look())


async def test_a_drive_gets_its_own_folder(client, tmp_path):
    drive = tmp_path / "hdd"
    drive.mkdir()
    (drive / "films").mkdir()
    await _add(client, drive)
    body = (await client.get("/api/storage/locations")).json()
    own, hdd = body["locations"]
    assert own["id"] == "internal" and own["is_default"] and not hdd["is_default"]
    assert hdd["path"] == str(drive / "Kotoba") and hdd["available"] and hdd["free_bytes"] > 0
    assert hdd["same_drive_as"] == "internal"  # both in tmp here


@pytest.mark.parametrize("bad", ["relative", "//server/share", "missing", "data", "twice", "library"])
async def test_folders_that_cannot_be_used(client, tmp_path, bad):
    await _add(client, tmp_path / "ok")
    (tmp_path / "books" / "in").mkdir(parents=True)
    await write(client.app.state.db, "UPDATE settings SET library_folder_path = ? WHERE id = 1", (str(tmp_path / "books"),))
    path = {
        "relative": "x", "//server/share": "//server/share", "missing": str(tmp_path / "no"),
        "data": str(get_docs_dir()), "twice": str(tmp_path / "ok"), "library": str(tmp_path / "books" / "in"),
    }[bad]
    assert (await client.post("/api/storage/locations", json={"path": path})).status_code == 400
    assert len(places.state().locations) == 1


async def test_new_audio_goes_to_the_default(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    assert (await client.put(f"/api/storage/locations/{hdd}/default")).status_code == 200
    await _doc(client, "old")
    _make_audio("old")
    await _doc(client, "new")
    for d in ("old", "new"):
        places.ensure(get_docs_dir() / d)
    assert places.location_of(get_docs_dir() / "old") == "internal"  # stays whole, where it is
    assert places.location_of(get_docs_dir() / "new") == hdd
    size = _make_audio("new")
    docs = {d["doc_id"]: d for d in (await client.get("/api/storage/audio")).json()["docs"]}
    assert (docs["new"]["location_id"], docs["new"]["audio_bytes"]) == (hdd, size)
    assert docs["old"]["location_id"] == "internal"


async def test_move_there_and_back(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b", n=3)
    doc = get_docs_dir() / "b"
    folder = audio_store.chunk_audio_dir("b", "kokoro", "af_heart", 1.0)
    other = audio_store.chunk_audio_dir("b", "kokoro", "am_adam", 1.0)
    other.mkdir(parents=True)
    os.link(folder / "c0.opus", other / "c0.opus")  # a part that keeps a voice
    (doc / "exports").mkdir()
    (doc / "exports" / "e.m4b").write_bytes(b"m" * 50)
    before = _files(doc / "audio") | _files(doc / "exports")

    body = await _move(client, hdd, "b")
    assert not body["moves"] and body["locations"][1]["books"] == 1
    assert places.is_link(doc / "audio") and places.is_link(doc / "exports")
    assert _files(doc / "audio") | _files(doc / "exports") == before
    assert os.path.samefile(folder / "c0.opus", other / "c0.opus")
    assert str(tmp_path / "hdd") in str(folder.resolve())
    assert not list((get_docs_dir() / places.MOVING).iterdir())

    ssd = await _add(client, tmp_path / "ssd")
    await _move(client, ssd, "b")
    assert [p.name for p in (tmp_path / "hdd").iterdir()] == [places.MARKER]
    await _move(client, "internal", "b")
    assert not places.links_in(doc) and _files(doc / "audio") | _files(doc / "exports") == before
    assert places.state().trash == [] and places.state().swap is None
    assert [p.name for p in (tmp_path / "ssd").iterdir()] == [places.MARKER]


async def test_drives_to_add(client, tmp_path, monkeypatch):
    """One per drive, none that is in use, no system or read-only mounts."""
    home, sea, new = (tmp_path / n for n in ("home", "sea gate", "new"))
    for p in (home, sea, new, sea / "sub"):
        p.mkdir()
    def line(path, device, fs="btrfs", opts="rw"):
        return f"1 2 0:3 / {str(path).replace(' ', chr(92) + '040')} {opts} shared:1 - {fs} {device} {opts}"
    table = tmp_path / "mountinfo"
    table.write_text("\n".join([
        line("/", "/dev/nvme0n1p2"), line(tmp_path, "/dev/nvme0n1p2"), line(home, "/dev/nvme0n1p2"),
        line("/boot", "/dev/nvme0n1p1", "vfat"), line("/tmp", "tmpfs", "tmpfs"),
        line(sea / "sub", "/dev/sda1", "ext4"), line(sea, "/dev/sda1", "ext4"), line(new, "/dev/sdb1", "iso9660", "ro"),
    ]))
    monkeypatch.setattr(drives, "_MOUNTS", table)
    found = (await client.get("/api/storage/drives")).json()
    assert [(d["path"], d["name"]) for d in found] == [(str(sea), "sea gate")] and found[0]["total_bytes"] > 0
    # Another mount of the disk Kotoba is on is the same drive.
    await _add(client, home)
    await _add(client, sea)
    own, at_home, at_sea = (await client.get("/api/storage/locations")).json()["locations"]
    assert at_home["same_drive_as"] == "internal" and at_sea["same_drive_as"] is None
    assert (await client.get("/api/storage/drives")).json() == []


def test_copy_follows_changes(tmp_path):
    src, dest = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    for n in ("same", "gone", "new-text"):
        (src / n).write_bytes(n.encode())
    copy = audio_moves._Copy(src, dest, threading.Event())
    copy.run()
    (src / "gone").unlink()
    (src / "new-text").unlink()
    (src / "new-text").write_bytes(b"other")
    (src / "late").write_bytes(b"late")
    copy.run(last=True)
    assert _files(dest) == _files(src)


def test_a_big_file_shows_progress_and_stops_halfway(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_moves, "_BLOCK_BYTES", 10)
    monkeypatch.setattr(audio_moves, "_FLUSH_BYTES", 20)
    src, dest = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    (src / "export.m4b").write_bytes(bytes(range(95)))
    cancel = threading.Event()
    copy = audio_moves._Copy(src, dest, cancel)
    seen = []

    def sync(_fd):
        seen.append(copy.bytes)
        if len(seen) == 2:
            cancel.set()

    monkeypatch.setattr(audio_moves.os, "fsync", sync)
    with pytest.raises(audio_moves._Cancelled):
        copy.run()
    assert seen == [20, 40] and (src / "export.m4b").stat().st_size == 95
    cancel.clear()
    copy.run()
    assert _files(dest) == _files(src)


async def test_an_exported_book_waits(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    db = client.app.state.db
    await write(db, "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('j','b','export','running','now')")
    await client.post("/api/storage/moves", json={"doc_ids": ["b"], "to": hdd})
    await asyncio.sleep(0.3)
    assert (await client.get("/api/storage/locations")).json()["moves"][0]["state"] == "waiting"
    assert not places.links_in(get_docs_dir() / "b")
    await write(db, "UPDATE jobs SET status = 'done' WHERE id = 'j'")
    await _until_moved(client)
    assert places.location_of(get_docs_dir() / "b") == hdd


async def test_all_books_off_a_drive_also_from_the_trash(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    await _move(client, hdd, "b")
    await write(client.app.state.db, "UPDATE documents SET deleted_at = '2027-01-01T00:00:00+00:00' WHERE id = 'b'")
    await client.post("/api/storage/moves", json={"all_from": hdd, "to": "internal"})
    await _until_moved(client)
    assert not places.links_in(get_docs_dir() / "b") and _files(get_docs_dir() / "b" / "audio")


async def test_too_little_space(client, tmp_path, monkeypatch):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    monkeypatch.setattr(audio_moves, "HEADROOM_BYTES", 10**18)
    body = await _move(client, hdd, "b")
    assert "Not enough free space" in body["moves"][0]["error"]
    assert not places.links_in(get_docs_dir() / "b") and _files(get_docs_dir() / "b" / "audio")
    assert [p.name for p in (tmp_path / "hdd").iterdir()] == [places.MARKER]
    await client.delete("/api/storage/moves/b")
    assert not (await client.get("/api/storage/locations")).json()["moves"]


async def _ready(client, doc_id: str) -> list[dict]:
    """Real parts, with their rows."""
    from app.services import chunk_store

    chunks = await chunk_store.load_chunks(doc_id)
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", "af_heart", 1.0)
    d.mkdir(parents=True, exist_ok=True)
    for c in chunks:
        (d / f"{c['id']}.opus").write_bytes(b"x")
        (d / f"{c['id']}.json").write_text('{"text_hash": "%s"}' % c["text_hash"])
        await audio_store.set_status(client.app.state.db, doc_id, c["id"], "kokoro", "af_heart", 1.0, "ready")
    return chunks


async def test_a_drive_that_is_not_connected(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b", engine_id="kokoro", voice_id="af_heart", background_synthesis=1, queue_position=0)
    chunks = await _ready(client, "b")
    await _move(client, hdd, "b")
    db, doc = client.app.state.db, get_docs_dir() / "b"
    plug_in = _unplug(tmp_path / "hdd")
    (tmp_path / "hdd").mkdir()  # the empty mount point

    assert places.away("b")
    assert await audio_store.reset_missing_audio(db, chunks, "b", "kokoro", "af_heart") == []
    summary = await audio_store.synthesis_summary(db, "b", "kokoro", "af_heart")
    assert summary["counts"]["ready"] == len(chunks)
    assert await client.app.state.scheduler._queue.current_book() is None
    listed = (await client.get("/api/storage/audio")).json()["docs"]
    assert [(d["doc_id"], d["away"]) for d in listed] == [("b", True)]
    state = (await client.get("/api/generation")).json()
    assert "isn't connected" in state["disk_full"]["message"]
    assert (await client.delete("/api/docs/b/audio")).status_code == 503
    with pytest.raises(places.AudioAway):
        places.ensure(doc)
    assert list((tmp_path / "hdd").iterdir()) == []  # nothing written where it would be
    # Nor is a new book stopped by a default drive that isn't there.
    with places.changing() as s:
        s.default = hdd
    await _doc(client, "n")
    places.ensure(get_docs_dir() / "n")
    assert not places.links_in(get_docs_dir() / "n")
    assert (await client.delete(f"/api/storage/locations/{hdd}")).status_code == 409

    plug_in()
    assert not places.away("b")
    assert len(_files(doc / "audio")) == 2 * len(chunks)


async def test_forget_a_lost_drive(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b", engine_id="kokoro", voice_id="af_heart")
    await _ready(client, "b")
    await _move(client, hdd, "b")
    assert (await client.delete(f"/api/storage/locations/{hdd}?forget=true")).status_code == 409  # it is there
    _unplug(tmp_path / "hdd")
    body = (await client.delete(f"/api/storage/locations/{hdd}?forget=true")).json()
    assert [x["id"] for x in body["locations"]] == ["internal"]
    assert not places.links_in(get_docs_dir() / "b") and not places.away("b")
    assert await client.app.state.db.execute_fetchall("SELECT 1 FROM chunk_audio WHERE doc_id='b'") == []


async def test_deleting_takes_it_off_the_drive(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    for d in ("a", "b", "c"):
        await _doc(client, d)
        _make_audio(d)
    await _move(client, hdd, "a", "b", "c")
    assert (await client.delete("/api/docs/a/audio")).status_code == 204
    assert not places.links_in(get_docs_dir() / "a")  # free to go to the default again
    doc_files.remove_doc_dir("b")
    plug_in = _unplug(tmp_path / "hdd")
    doc_files.remove_doc_dir("c")
    assert not (get_docs_dir() / "c").exists() and len(places.state().trash) == 1
    plug_in()
    places.sweep()
    assert [p.name for p in (tmp_path / "hdd").iterdir()] == [places.MARKER]
    assert places.state().trash == []
    body = (await client.delete(f"/api/storage/locations/{hdd}")).json()
    assert len(body["locations"]) == 1 and not (tmp_path / "hdd").exists()


async def test_the_trash_spares_what_is_linked(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    await _move(client, hdd, "b")
    doc = get_docs_dir() / "b"
    before = _files(doc / "audio")
    with places.changing() as s:
        s.trash.append(str(places.target(doc / "audio").parent))
    places.sweep()
    assert _files(doc / "audio") == before and places.state().trash == []


async def test_a_swap_cut_off_halfway(client, tmp_path):
    await _doc(client, "b")
    _make_audio("b")
    doc = get_docs_dir() / "b"
    before = _files(doc / "audio")
    old = get_docs_dir() / places.MOVING / "x"
    old.mkdir(parents=True)
    with places.changing() as s:
        s.swap = {"doc_id": "b", "old": str(old), "ready": str(old / "new"), "had": ["audio"]}
        s.trash.append(str(old))
    (doc / "audio").rename(old / "audio")
    places.clean_up()
    assert _files(doc / "audio") == before and not (get_docs_dir() / places.MOVING).exists()


async def test_a_lost_list_is_found_again(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    await _move(client, hdd, "b")
    (get_data_dir() / "storage.json").write_text("{broken")
    places._cached = None
    places.clean_up()
    assert [x.path for x in places.state().locations] == [str(tmp_path / "hdd")]


async def test_after_a_restore_books_go_back_to_their_drive(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    await _move(client, hdd, "b")
    data, docs = get_data_dir(), get_docs_dir()
    before = _files(docs / "b" / "audio")
    # As `apply_pending_restore` leaves it: the old library aside, the restored
    # one with its audio in Kotoba's own folder.
    (data / backup.PREVIOUS).mkdir()
    docs.rename(data / backup.PREVIOUS / "docs")
    (docs / "b" / "audio").mkdir(parents=True)
    for name, raw in before.items():
        (docs / "b" / "audio" / name).parent.mkdir(parents=True, exist_ok=True)
        (docs / "b" / "audio" / name).write_bytes(raw)
    backup.remove_previous(data)
    assert not (data / backup.PREVIOUS).exists()
    await _until_moved(client)
    assert places.location_of(docs / "b") == hdd and _files(docs / "b" / "audio") == before
    places.sweep()
    assert len(list((tmp_path / "hdd").iterdir())) == 2  # the marker and the book


async def test_a_full_drive_is_the_one_measured(tmp_path):
    disk_space.reset()
    exc = audio_store.AudioWriteError(OSError(28, "No space left on device"), tmp_path)
    await disk_space.report_storage_error(exc)
    assert disk_space._state.folder == tmp_path and disk_space.free_bytes()
    disk_space.reset()


async def _on_drive(client, tmp_path, name="hdd", doc="b") -> str:
    """A book with audio, moved to a drive of its own."""
    at = await _add(client, tmp_path / name)
    await _doc(client, doc, engine_id="kokoro", voice_id="af_heart")
    _make_audio(doc, n=3)
    await _move(client, at, doc)
    return at


async def _until(what) -> None:
    for _ in range(200):
        if what():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("didn't happen")


@pytest.mark.parametrize("gone", ["from", "to"])
async def test_a_drive_taken_out_just_before_the_swap(client, tmp_path, monkeypatch, gone):
    """Its mount point is still there, empty: nothing is lost, and the move
    goes on when it is back."""
    await _on_drive(client, tmp_path)
    ssd = await _add(client, tmp_path / "ssd")
    doc = get_docs_dir() / "b"
    before = _files(doc / "audio")
    drive, plug_in = tmp_path / ("hdd" if gone == "from" else "ssd"), []
    run = audio_moves._Copy.run

    def taken_out(self, *, last=False):
        if last and not plug_in:
            plug_in.append(_unplug(drive))
            drive.mkdir()
        run(self, last=last)

    monkeypatch.setattr(audio_moves._Copy, "run", taken_out)
    await client.post("/api/storage/moves", json={"doc_ids": ["b"], "to": ssd})
    await _until(lambda: plug_in)
    await asyncio.sleep(0.3)
    assert list(drive.iterdir()) == []
    assert places.location_of(doc) != ssd
    move = places.state().moves[0]
    assert move["error"] is None  # waits
    plug_in[0]()
    await _until_moved(client)
    assert places.location_of(doc) == ssd and _files(doc / "audio") == before


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder it can't read")
async def test_a_folder_that_cannot_be_read_stops_the_move(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    voice = audio_store.chunk_audio_dir("b", "kokoro", "af_heart", 1.0)
    before = _files(voice)
    voice.chmod(0)
    try:
        body = await _move(client, hdd, "b")
    finally:
        voice.chmod(0o755)
    assert body["moves"][0]["error"] and _files(voice) == before and not places.links_in(get_docs_dir() / "b")


def test_a_shared_part_replaced_while_it_is_copied(tmp_path, monkeypatch):
    """Two voices have one file; one of them gets another one between the
    listing and the copying."""
    src, dest = tmp_path / "a", tmp_path / "b"
    for v in ("x", "y"):
        (src / v).mkdir(parents=True)
    (src / "x" / "p").write_bytes(b"old")
    os.link(src / "x" / "p", src / "y" / "p")
    copy = audio_moves._Copy(src, dest, threading.Event())
    files = copy._files

    def then_replaced():
        out = files()
        first = next(iter(out))
        if not copy._done:
            (src / "new").write_bytes(b"new")
            (src / "new").replace(src / first)
        return out

    monkeypatch.setattr(copy, "_files", then_replaced)
    copy.run()
    copy.run(last=True)
    assert _files(dest) == _files(src)


async def test_moved_again_while_the_cancelled_move_stops(client, tmp_path, monkeypatch):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    go_on, busy = threading.Event(), threading.Event()
    monkeypatch.setattr(audio_moves, "_to_disk", lambda: (busy.set(), go_on.wait(5)))
    await client.post("/api/storage/moves", json={"doc_ids": ["b"], "to": hdd})
    await _until(busy.is_set)
    await client.delete("/api/storage/moves/b")
    assert (await client.delete(f"/api/storage/locations/{hdd}")).status_code == 409  # still stopping
    body = (await client.post("/api/storage/moves", json={"doc_ids": ["b"], "to": hdd})).json()
    assert body["moves"][0]["state"] == "waiting"
    go_on.set()
    await _until_moved(client)
    assert places.location_of(get_docs_dir() / "b") == hdd


@pytest.mark.parametrize("stuck", [False, True])
async def test_audio_and_exports_stay_together(client, tmp_path, monkeypatch, stuck):
    """The second of the two renames fails. `stuck`: undoing the first does too,
    for a while."""
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    doc = get_docs_dir() / "b"
    (doc / "exports").mkdir()
    (doc / "exports" / "e.m4b").write_bytes(b"m")
    before = _files(doc)
    rename, refuse = os.rename, [True]

    def failing(a, b):
        undoing = stuck and str(b) == str(doc / "audio") and places.MOVING in str(a) and not places.is_link(a)
        if refuse[0] and (str(a) == str(doc / "exports") or undoing):
            raise PermissionError(13, "Access is denied")
        rename(a, b)

    monkeypatch.setattr(places.os, "rename", failing)
    await client.post("/api/storage/moves", json={"doc_ids": ["b"], "to": hdd})
    await _until(lambda: places.state().moves and places.state().moves[0]["error"])
    await asyncio.sleep(0.2)
    refuse[0] = False
    await _until(lambda: places.state().swap is None)
    assert _files(doc) == before and not places.links_in(doc)
    await client.delete("/api/storage/moves/b")
    await _move(client, hdd, "b")
    assert len(places.links_in(doc)) == 2 and _files(doc / "audio") | _files(doc / "exports") == {
        k.split("/", 1)[1]: v for k, v in before.items() if k.startswith(("audio/", "exports/"))
    }


async def test_reading_in_again_waits_for_the_drive(client, tmp_path):
    from app.services import audio_rematch

    await _on_drive(client, tmp_path)
    doc = get_docs_dir() / "b"
    (doc / "source.txt").write_text("Other text.")
    old = (doc / "chunks.json").read_bytes()
    plug_in = _unplug(tmp_path / "hdd")
    r = await client.post("/api/docs/b/reextract")
    assert r.status_code == 503 and "isn't connected" in r.json()["detail"]
    assert (await client.get("/api/docs/b")).json()["status"] == "ready"
    # Taken out while the text was read.
    (doc / "chunks.json.tmp").write_text("[]")
    with pytest.raises(places.AudioAway):
        audio_rematch.install(doc)
    assert (doc / "chunks.json").read_bytes() == old
    plug_in()
    assert (await client.post("/api/docs/b/reextract")).status_code == 202


async def test_a_book_that_is_read_in_waits(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    db = client.app.state.db
    await write(db, "UPDATE documents SET status = 'extracting' WHERE id = 'b'")
    await client.post("/api/storage/moves", json={"doc_ids": ["b"], "to": hdd})
    await asyncio.sleep(0.3)
    assert not places.links_in(get_docs_dir() / "b")
    await write(db, "UPDATE documents SET status = 'ready' WHERE id = 'b'")
    await _until_moved(client)
    assert places.location_of(get_docs_dir() / "b") == hdd


async def test_a_voice_of_a_book_that_is_away(client, tmp_path):
    from app.services import mixed_voices

    await _on_drive(client, tmp_path)
    assert mixed_voices.books_using(("kokoro", "mine")) == set()
    _unplug(tmp_path / "hdd")
    with pytest.raises(places.AudioAway):
        mixed_voices.books_using(("kokoro", "mine"))


async def test_the_swap_flushes_only_its_own_files(client, tmp_path, monkeypatch):
    """Playing a book needs the lock too."""
    held = []
    monkeypatch.setattr(audio_moves, "_to_disk", lambda: held.append(audio_store.AUDIO_DELETE_LOCK.locked()))
    await _on_drive(client, tmp_path)
    assert held and not any(held)


async def test_a_folder_another_library_uses_too(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    (tmp_path / "hdd" / "other-12345678").mkdir()
    assert (await client.delete(f"/api/storage/locations/{hdd}")).status_code == 200
    assert places.available(tmp_path / "hdd")


async def test_a_drive_links_cannot_lead_to(client, tmp_path, monkeypatch):
    (tmp_path / "nas").mkdir()
    monkeypatch.setattr(places, "make_link", lambda link, to: link.symlink_to(tmp_path / "nowhere"))
    r = await client.post("/api/storage/locations", json={"path": str(tmp_path / "nas")})
    assert r.status_code == 400 and "can't keep audio on" in r.json()["detail"]
    assert places.state().locations == [] and not list((get_docs_dir() / places.MOVING).iterdir())


async def test_what_waits_for_a_drive(client, tmp_path, monkeypatch):
    """The book that plays, or the queue: each says it only of its own."""
    from app.services import generation

    await _on_drive(client, tmp_path)
    await _doc(client, "here")
    _unplug(tmp_path / "hdd")
    waits = generation._cannot_save
    assert list(waits("b", ["here"]).away) == ["b"]
    assert list(waits("here", ["b"]).away) == ["b"]
    assert waits("here", []) is None and waits(None, ["here"]) is None
    assert waits("b", []).message.startswith("hdd isn't connected")


async def test_a_full_drive_is_named_and_only_its_books_wait(client, tmp_path):
    from app.services import generation

    await _on_drive(client, tmp_path)
    await _doc(client, "here")
    _make_audio("here")
    waits = generation._cannot_save
    full = OSError(28, "No space left on device")
    await disk_space.report_storage_error(
        audio_store.AudioWriteError(full, audio_store.chunk_audio_dir("b", "kokoro", "af_heart", 1.0))
    )
    said = waits("here", ["b"])
    assert said.kind == "full" and list(said.away) == ["b"] and said.message.startswith("hdd is full: free some space")
    assert waits("here", []) is None
    plug_in = _unplug(tmp_path / "hdd")
    assert waits("b", []).message.startswith("hdd isn't connected")
    plug_in()
    await _move(client, "internal", "b")  # the drive is full still, but it isn't there
    assert waits("b", []) is None
    await disk_space.report_storage_error(audio_store.AudioWriteError(OSError(30, "Read-only"), tmp_path / "hdd"))
    assert disk_space.describe(kind="not_writable").startswith("Kotoba can't write to hdd (")
    await disk_space.report_storage_error(full)  # the database: everything waits
    assert waits("here", ["b"]).away is None and waits("here", ["b"]).message.startswith("The disk is full")
    disk_space.reset()


async def test_an_export_on_a_full_drive_says_so(client, tmp_path, monkeypatch):
    from app.services import export

    await _on_drive(client, tmp_path)
    app, db = client.app, client.app.state.db

    def full(*_a, **_k):
        raise RuntimeError("ffmpeg failed (exit 228): [aost#0:0/pcm_s16le @ 0x55] Error: No space left on device")

    monkeypatch.setattr(export, "compute_export_plan", full)
    await write(db, "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('j','b','export','running','now')")
    await export._run_export(
        db=db, bus=app.state.bus, engines=app.state.engines, doc_id="b", job_id="j", fmt="m4b",
        engine_id="kokoro", voice_id="af_heart", speed=1.0, include_skippable=False,
    )
    ((message,),) = [tuple(r) for r in await db.execute_fetchall("SELECT message FROM jobs")]
    assert message.startswith("hdd is full: free some space and try again (")


async def test_an_export_on_a_drive_that_is_not_connected(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    file = get_docs_dir() / "b" / "exports" / "e.m4b"
    file.parent.mkdir()
    file.write_bytes(b"m")
    await write(
        client.app.state.db,
        "INSERT INTO jobs (id, doc_id, kind, status, created_at, result_path) VALUES ('j','b','export','done','now',?)",
        (str(file),),
    )
    await _move(client, hdd, "b")
    plug_in = _unplug(tmp_path / "hdd")
    (item,) = (await client.get("/api/docs/b/exports")).json()
    assert item["status"] == "missing" and item["away"]
    assert (await client.get("/api/exports/j/download")).status_code == 503
    plug_in()
    (item,) = (await client.get("/api/docs/b/exports")).json()
    assert item["status"] == "done" and not item["away"]
    assert (await client.get("/api/exports/j/download")).content == b"m"


async def test_an_import_cut_off_by_a_missing_drive_is_not_ready(client, tmp_path, monkeypatch):
    """It has only its first chapters. One that was complete keeps its text."""
    from app.services import extraction

    await _on_drive(client, tmp_path)
    _unplug(tmp_path / "hdd")
    doc, db = get_docs_dir() / "b", client.app.state.db
    (doc / "source.txt").write_text("Some text. And more.")
    (doc / "text.json").write_text("{}")

    async def read_in(words) -> tuple:
        await write(db, "UPDATE documents SET total_words = ?, status = 'uploaded', error = NULL WHERE id = 'b'", (words,))
        await extraction.run_extraction(
            db=db, bus=client.app.state.bus, doc_id="b", doc_dir=doc, source_file_path=doc / "source.txt", opts_dict={},
        )
        return tuple((await db.execute_fetchall("SELECT status, error FROM documents WHERE id = 'b'"))[0])

    status, error = await read_in(None)
    assert status == "failed" and "isn't connected" in error
    assert await read_in(5) == ("ready", None)


async def test_parts_in_another_voice_go_on_when_the_drive_is_back(client, tmp_path, monkeypatch):
    from app.services import mixed_voices, voice_making

    await _on_drive(client, tmp_path)
    (get_docs_dir() / "b" / "audio" / "mix.json").write_text("{}")
    started = []
    monkeypatch.setattr(voice_making, "start_making", lambda _app, doc_id, **_: started.append(doc_id))
    plug_in = _unplug(tmp_path / "hdd")
    await _until(lambda: not all(client.app.state.audio_moves.there.values()))
    assert started == []
    plug_in()
    await _until(lambda: started == ["b"])
    assert mixed_voices.has_mix("b")


async def test_no_voice_change_without_the_drive(client, tmp_path):
    """Which parts to keep in the old voice can't be seen."""
    await _on_drive(client, tmp_path)
    plug_in = _unplug(tmp_path / "hdd")
    change = {"engine_id": "kokoro", "voice_id": "am_adam"}
    r = await client.patch("/api/docs/b/settings", json=change)
    assert r.status_code == 503 and "hdd isn't connected" in r.json()["detail"]
    assert (await client.patch("/api/docs/b/settings", json={"speed": 1.2})).status_code == 200
    plug_in()
    assert (await client.patch("/api/docs/b/settings", json=change)).status_code == 200


async def test_a_backup_during_which_the_drive_goes(client, tmp_path, monkeypatch):
    await _on_drive(client, tmp_path)
    files = backup._audio_files

    def then_gone(*args):
        out = list(files(*args))
        _unplug(tmp_path / "hdd")
        return out

    monkeypatch.setattr(backup, "_audio_files", then_gone)
    with pytest.raises(backup.BackupError, match="hdd isn't connected"):
        await asyncio.to_thread(
            backup.create_backup, data_dir=get_data_dir(), target=tmp_path / "b.zip", home=None, app_version="1",
            include_audio=True, include_library=False, window_settings={}, cancel=threading.Event(),
        )


async def test_undoing_a_swap_after_a_part_was_made_meanwhile(client, tmp_path):
    await _doc(client, "b")
    _make_audio("b")
    doc, old = get_docs_dir() / "b", get_docs_dir() / places.MOVING / "x"
    before = _files(doc / "audio")
    (old / "new" / "audio").mkdir(parents=True)
    (doc / "audio").rename(old / "audio")
    (doc / "audio").mkdir()
    (doc / "audio" / "made.opus").write_bytes(b"x")
    with places.changing() as s:
        s.swap = {"doc_id": "b", "old": str(old), "ready": str(old / "new"), "had": ["audio"]}
    places.undo_swap()
    assert _files(doc / "audio") == before and places.state().swap is None


async def test_what_could_not_be_deleted_stays_in_the_trash(client, tmp_path, monkeypatch):
    hdd = await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    _make_audio("b")
    exports = get_docs_dir() / "b" / "exports"
    exports.mkdir()
    (exports / "e.m4b").write_bytes(b"m")
    await _move(client, hdd, "b")
    audio = places.target(get_docs_dir() / "b" / "audio")
    rmtree, refuse = shutil.rmtree, [True]
    monkeypatch.setattr(places.shutil, "rmtree", lambda p, *a, **k: None if refuse[0] and p == audio else rmtree(p, *a, **k))
    audio_store.remove_tree(get_docs_dir() / "b" / "audio", True)
    places.sweep()
    assert places.state().trash == [str(audio.parent)] and audio.exists()
    refuse[0] = False
    places.sweep()
    assert places.state().trash == [] and not audio.exists() and (exports / "e.m4b").exists()


async def test_the_disk_that_is_full_is_the_one_measured_for_a_request(client, tmp_path):
    from app.main import storage_error

    await disk_space.report_storage_error(audio_store.AudioWriteError(OSError(28, "No space left on device"), tmp_path))
    await disk_space.report_ok()
    await storage_error(None, OSError(28, "No space left on device"))
    assert disk_space._state.folder is None
    disk_space.reset()


async def test_an_emptied_book_gives_up_its_place(client, tmp_path, monkeypatch):
    """Or its drive couldn't be removed."""
    hdd = await _add(client, tmp_path / "hdd")
    db = client.app.state.db

    async def books() -> int:
        return (await client.get("/api/storage/locations")).json()["locations"][1]["books"]

    # Its audio is deleted, then its export; or the phone has got that.
    for doc, gone in (("a", ("DELETE", "/api/exports/a")), ("b", ("POST", "/api/exports/b/delivered"))):
        await _doc(client, doc)
        _make_audio(doc)
        file = get_docs_dir() / doc / "exports" / "e.m4b"
        file.parent.mkdir()
        file.write_bytes(b"m")
        await write(
            db, "INSERT INTO jobs (id, doc_id, kind, status, created_at, result_path) VALUES (?,?,'export','done','now',?)",
            (doc, doc, str(file)),
        )
        await _move(client, hdd, doc)
        assert (await client.delete(f"/api/docs/{doc}/audio")).status_code == 204
        assert await books() == 1
        assert (await client.request(*gone)).status_code == 204
        assert await books() == 0
    # Its audio is deleted while it is moved.
    await _doc(client, "c")
    _make_audio("c")
    run = audio_moves._Copy.run

    def deleted(self, *, last=False):
        if last:
            shutil.rmtree(get_docs_dir() / "c" / "audio", ignore_errors=True)
        run(self, last=last)

    monkeypatch.setattr(audio_moves._Copy, "run", deleted)
    await _move(client, hdd, "c")
    assert await books() == 0
    assert (await client.delete(f"/api/storage/locations/{hdd}")).status_code == 200


async def test_a_failed_export_leaves_no_place(client, tmp_path):
    from app.services import export

    hdd = await _add(client, tmp_path / "hdd")
    await client.put(f"/api/storage/locations/{hdd}/default")
    await _doc(client, "b")
    db = client.app.state.db
    export._make_place("b")
    assert places.location_of(get_docs_dir() / "b") == hdd
    await write(db, "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('j','b','export','running','now')")
    parts = get_docs_dir() / "b" / "exports" / ".parts-j"
    await export._tidy(db, client.app.state.bus, "b", parts)
    assert places.links_in(get_docs_dir() / "b")  # still being made
    await write(db, "UPDATE jobs SET status = 'failed' WHERE id = 'j'")
    await export._tidy(db, client.app.state.bus, "b", parts)
    assert not places.links_in(get_docs_dir() / "b")


async def _with_rows(client, tmp_path) -> str:
    """A book on a drive, whose two parts are ready in the database too."""
    at = await _add(client, tmp_path / "hdd")
    await _doc(client, "b", engine_id="kokoro", voice_id="af_heart")
    parts = [{"id": f"c{i}", "text": f"Part {i}.", "text_hash": f"h{i}", "normalized_text": f"Part {i}."} for i in range(2)]
    (get_docs_dir() / "b" / "chunks.json").write_text(json.dumps(parts))
    folder = audio_store.chunk_audio_dir("b", "kokoro", "af_heart", 1.0)
    folder.mkdir(parents=True)
    for p in parts:
        (folder / f"{p['id']}.opus").write_bytes(b"x")
        (folder / f"{p['id']}.json").write_text(json.dumps({"text_hash": p["text_hash"], "duration_s": 2.0, "words": []}))
        await audio_store.set_status(
            client.app.state.db, "b", p["id"], "kokoro", "af_heart", 1.0, "ready", duration_s=2.0, timing_source="native"
        )
    await _move(client, at, "b")
    return at


async def _rows(client) -> list[tuple]:
    rows = await client.app.state.db.execute_fetchall("SELECT status, duration_s FROM chunk_audio ORDER BY chunk_id")
    return [tuple(r) for r in rows]


async def test_rows_are_settled_when_the_drive_is_back(client, tmp_path):
    """A text that was replaced without it: its audio is there still."""
    from app.services import unsettled

    await _with_rows(client, tmp_path)
    doc, db = get_docs_dir() / "b", client.app.state.db
    plug_in = _unplug(tmp_path / "hdd")
    unsettled.mark(doc, ["c1"])
    await unsettled.settle(db, "b", doc)
    assert await _rows(client) == [("ready", 2.0)] * 2 and unsettled.marker(doc).exists()
    (places.target(doc / "audio").parent.parent.with_name("hdd-unplugged") / places.target(doc / "audio").parent.name
     / "audio" / "kokoro" / "af_heart" / "1.0" / "c1.opus").unlink()
    plug_in()
    for _ in range(100):
        if not unsettled.marker(doc).exists():
            break
        await asyncio.sleep(0.05)
    assert not unsettled.marker(doc).exists()
    assert await _rows(client) == [("ready", 2.0)]


async def test_no_other_language_without_the_drive(client, tmp_path):
    await _on_drive(client, tmp_path)
    plug_in = _unplug(tmp_path / "hdd")
    r = await client.patch("/api/docs/b/details", json={"title": "New", "language": "nl"})
    assert r.status_code == 503 and "hdd isn't connected" in r.json()["detail"]
    assert (await client.patch("/api/docs/b/details", json={"title": "New"})).status_code == 200
    plug_in()
    assert (await client.patch("/api/docs/b/details", json={"language": "nl"})).status_code == 200


async def test_a_part_asked_for_while_the_drive_was_gone(client, tmp_path):
    """Shorter than the app looks: nothing else tells it was gone."""
    from app.services import mixed_voices

    await _with_rows(client, tmp_path)
    db, voice = client.app.state.db, ("kokoro", "af_heart")
    plug_in = _unplug(tmp_path / "hdd")
    await audio_store.set_status(db, "b", "c0", *voice, 1.0, "synthesizing")
    await mixed_voices.settle_row(db, "b", "c0", voice, unmark=True)
    assert (await _rows(client))[0][0] == "pending"
    plug_in()
    for _ in range(100):
        if (await _rows(client))[0][0] == "ready":
            break
        await asyncio.sleep(0.05)
    assert await _rows(client) == [("ready", 2.0)] * 2


@pytest.mark.parametrize("after", ["back", "cancelled"])
async def test_an_export_cut_off_waits_for_the_drive(client, tmp_path, monkeypatch, after):
    from app.services import export

    await _on_drive(client, tmp_path)
    app, db, started = client.app, client.app.state.db, []
    monkeypatch.setattr(export, "_spawn_export", lambda **k: started.append(k["job_id"]))
    params = json.dumps({"format": "m4b", "engine_id": "kokoro", "voice_id": "af_heart", "speed": 1.0})
    await write(
        db, "INSERT INTO jobs (id, doc_id, kind, status, created_at, params_json) VALUES ('j','b','export','running','now',?)",
        (params,),
    )
    plug_in = _unplug(tmp_path / "hdd")
    await export.resume_interrupted_exports(
        db=db, bus=app.state.bus, engines=app.state.engines, background_tasks=app.state.background_tasks
    )
    await asyncio.sleep(0.2)
    assert started == [] and export.waiting_for_drive == {"j": "b"}
    (item,) = (await client.get("/api/docs/b/exports")).json()
    assert item["status"] == "pending" and item["message"].startswith("hdd isn't connected")
    if after == "cancelled":
        assert (await client.post("/api/exports/j/cancel")).status_code == 202
    plug_in()
    if after == "back":
        await _until(lambda: started == ["j"])
    else:
        await asyncio.sleep(0.3)
        assert started == []


async def test_an_import_cut_off_waits_for_the_drive(client, tmp_path, monkeypatch):
    from app.services import documents

    await _on_drive(client, tmp_path)
    started = []

    async def extract(_app, **k) -> None:
        started.append(k["doc_id"])

    monkeypatch.setattr(documents, "_extract", extract)
    (get_docs_dir() / "b" / "source.txt").write_text("Some text.")
    await write(client.app.state.db, "UPDATE documents SET status = 'extracting' WHERE id = 'b'")
    plug_in = _unplug(tmp_path / "hdd")
    assert await documents.requeue_interrupted_extractions(client.app) == 0
    await asyncio.sleep(0.2)
    assert started == []
    plug_in()
    await _until(lambda: started == ["b"])
    # One that was complete doesn't wait: `run_extraction` gives its text back.
    _unplug(tmp_path / "hdd")
    await write(client.app.state.db, "UPDATE documents SET status = 'extracting', total_words = 5 WHERE id = 'b'")
    assert await documents.requeue_interrupted_extractions(client.app) == 1


async def test_a_full_drive_stops_only_its_own_books(client, tmp_path):
    await _on_drive(client, tmp_path)
    await _doc(client, "here", engine_id="kokoro", voice_id="af_heart")
    _make_audio("here")
    sched = client.app.state.scheduler
    full = audio_store.AudioWriteError(OSError(28, "No space left on device"), get_docs_dir() / "b" / "audio")
    await sched._runner.record_transient_failure("b", "c0", "kokoro", "af_heart", 1.0, full)
    assert sched._dispatcher.hold_remaining("kokoro") <= 0
    assert places.held("b") and not places.held("here")
    assert sched._queue._is_deleted("b") and not sched._queue._is_deleted("here")
    with places.changing() as s:  # a new book would go there too
        s.default = s.locations[0].id
    await _doc(client, "new")
    assert places.held("new") and not places.held("here")
    assert not (places._held.update({k: 0.0 for k in places._held}) or places.held("b"))


async def test_audio_saved_elsewhere_says_nothing_about_a_full_drive(tmp_path, monkeypatch):
    await disk_space.report_storage_error(audio_store.AudioWriteError(OSError(28, "No space left on device"), tmp_path))
    monkeypatch.setattr(disk_space, "_same_disk", lambda a, b: a == b)
    await disk_space.report_ok(tmp_path / "other")
    assert disk_space.is_full()
    await disk_space.report_ok(tmp_path)
    assert not disk_space.is_full()


async def test_a_player_copy_names_the_drive_that_is_full(client, tmp_path, monkeypatch):
    await _on_drive(client, tmp_path)
    (audio_store.chunk_audio_dir("b", "kokoro", "af_heart", 1.0) / "c0.json").write_text("{}")

    async def full(*_a) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(audio_store, "pad_opus_to_file", full)
    monkeypatch.setattr(audio_store, "_levelled_path", lambda opath, *_a: (opath.with_suffix(".x"), 0.0))
    with pytest.raises(audio_store.AudioWriteError) as failed:
        await audio_store.ensure_padded("b", "kokoro", "af_heart", 1.0, "c0", "webm", 100)
    assert failed.value.folder == audio_store.chunk_audio_dir("b", "kokoro", "af_heart", 1.0)


async def test_making_parts_waits_through_a_short_drop_out(client, tmp_path, monkeypatch):
    from app.services import mixed_voices, voice_making

    await _on_drive(client, tmp_path)
    plug_in, done = _unplug(tmp_path / "hdd"), []
    monkeypatch.setattr(voice_making, "AWAY_CHECK_S", 0.02)

    async def finished(doc_id) -> None:
        done.append(doc_id)

    monkeypatch.setattr(client.app.state.scheduler, "complete_if_finished", finished)
    making = asyncio.create_task(voice_making._make_pending(client.app, "b"))
    await asyncio.sleep(0.2)
    assert not making.done() and mixed_voices.load_state("b")["pending"] == {}
    plug_in()
    await asyncio.wait_for(making, 5)
    assert done == ["b"]


async def test_cleaning_up_gives_up_an_empty_place(client, tmp_path):
    from app.services import export

    hdd = await _add(client, tmp_path / "hdd")
    db = client.app.state.db
    await _doc(client, "b", engine_id="kokoro", voice_id="af_heart")
    _make_audio("b", voice="am_adam")
    await _move(client, hdd, "b")
    assert (await client.delete("/api/docs/b/audio/unused")).status_code == 204
    assert not places.links_in(get_docs_dir() / "b")

    for name in ("exp-1.m4b", ".parts-gone"):
        file = get_docs_dir() / "b" / "exports" / name
        file = file / "x" if name.startswith(".") else file
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"m")
        await _move(client, hdd, "b")
        assert places.links_in(get_docs_dir() / "b")
        assert await export.sweep_orphan_exports(db, min_age_s=-1) == 1
        assert not places.links_in(get_docs_dir() / "b")


async def test_removing_the_default_while_a_new_book_gets_its_place(client, tmp_path):
    hdd = await _add(client, tmp_path / "hdd")
    await client.put(f"/api/storage/locations/{hdd}/default")
    await _doc(client, "b")
    with audio_store.AUDIO_DELETE_LOCK:
        removing = asyncio.create_task(client.delete(f"/api/storage/locations/{hdd}"))
        await asyncio.sleep(0.2)
        places.ensure(get_docs_dir() / "b")
    assert (await removing).status_code == 409
    assert places.find(hdd) and places.state().default == hdd  # nothing was changed
    with audio_store.AUDIO_DELETE_LOCK:
        places.leave_if_empty(get_docs_dir() / "b")
    assert (await client.delete(f"/api/storage/locations/{hdd}")).status_code == 200
    places.ensure(get_docs_dir() / "b")
    assert not places.links_in(get_docs_dir() / "b")


async def test_an_export_the_drive_was_taken_from(client, tmp_path, monkeypatch):
    """It says so, and leaves nothing behind when the drive is back."""
    from app.services import export

    hdd = await _add(client, tmp_path / "hdd")
    await client.put(f"/api/storage/locations/{hdd}/default")
    await _doc(client, "b")
    app, db, plug_in, parts = client.app, client.app.state.db, [], get_docs_dir() / "b" / "exports" / ".parts-j"

    def gone(*_a, **_k):
        parts.mkdir()
        (parts / "c0.wav").write_bytes(b"w")
        plug_in.append(_unplug(tmp_path / "hdd"))
        raise RuntimeError("ffmpeg failed (exit 254): [in#0 @ 0x55a6] Error opening input")

    monkeypatch.setattr(export, "compute_export_plan", gone)
    await write(db, "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('j','b','export','running','now')")
    await export._run_export(
        db=db, bus=app.state.bus, engines=app.state.engines, doc_id="b", job_id="j", fmt="m4b",
        engine_id="kokoro", voice_id="af_heart", speed=1.0, include_skippable=False,
    )
    ((status, message),) = [tuple(r) for r in await db.execute_fetchall("SELECT status, message FROM jobs")]
    assert status == "failed" and message.startswith("hdd isn't connected")
    plug_in[0]()
    await _until(lambda: not places.links_in(get_docs_dir() / "b"))
    await _until(lambda: [p.name for p in (tmp_path / "hdd").iterdir()] == [places.MARKER])
    assert (await client.delete(f"/api/storage/locations/{hdd}")).status_code == 200


async def test_a_lost_drive_that_comes_back_is_emptied(client, tmp_path):
    hdd = await _on_drive(client, tmp_path)
    plug_in = _unplug(tmp_path / "hdd")
    assert (await client.delete(f"/api/storage/locations/{hdd}?forget=true")).status_code == 200
    plug_in()
    await _until(lambda: [p.name for p in (tmp_path / "hdd").iterdir()] == [places.MARKER])
    await _until(lambda: places.state().trash == [])
    await _add(client, tmp_path / "hdd")


async def test_books_on_a_drive_are_checked_after_a_start(client, tmp_path):
    """The app was closed before the drive was back."""
    await _with_rows(client, tmp_path)
    db, hdd = client.app.state.db, places.state().locations[0]
    await write(db, "UPDATE chunk_audio SET status = 'pending', duration_s = NULL WHERE chunk_id = 'c0'")
    await _doc(client, "empty")
    with audio_store.AUDIO_DELETE_LOCK, places.changing() as s:
        s.default = hdd.id
        places.ensure(get_docs_dir() / "empty")
    places.clean_up()
    await _until(lambda: not places.links_in(get_docs_dir() / "empty"))
    for _ in range(100):
        if (await _rows(client))[0][0] == "ready":
            break
        await asyncio.sleep(0.05)
    assert await _rows(client) == [("ready", 2.0)] * 2


async def test_a_new_book_is_not_bound_to_a_full_drive(client, tmp_path, monkeypatch):
    """Its first part didn't fit: it follows the default, also when that changes."""
    hdd = await _add(client, tmp_path / "hdd")
    await client.put(f"/api/storage/locations/{hdd}/default")
    await _doc(client, "b")
    doc, write_bytes = get_docs_dir() / "b", Path.write_bytes

    def full(self, data):
        if self.name.endswith(".opus.tmp"):
            raise OSError(28, "No space left on device")
        return write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", full)
    chunk = json.loads((doc / "chunks.json").read_text())[0]
    with pytest.raises(audio_store.AudioWriteError) as failed:
        await audio_store.write(
            doc_id="b", chunk_id=chunk["id"], engine_id="kokoro", voice_id="v", speed=1.0,
            synth=audio_store.silent_synth(), words=[], timing_source="native", text_hash=chunk["text_hash"],
        )
    assert failed.value.folder.is_relative_to(tmp_path / "hdd")
    assert not places.links_in(doc)
    await client.put("/api/storage/locations/internal/default")
    assert places.next_location(doc) == "internal"
    assert (await client.delete(f"/api/storage/locations/{hdd}")).status_code == 200


async def test_a_part_nobody_makes_any_more(client, tmp_path):
    await _with_rows(client, tmp_path)
    db, making = client.app.state.db, client.app.state.scheduler._job_tasks
    await write(db, "UPDATE chunk_audio SET status = 'synthesizing'")
    making["b", "c1", "kokoro", "af_heart", 1.0] = None
    try:
        await client.app.state.audio_moves._settle({"b"})
    finally:
        making.clear()
    assert [s for s, _ in await _rows(client)] == ["ready", "synthesizing"]


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs folders that can't be read")
@pytest.mark.parametrize("part", ["audio", "audio/kokoro/af_heart"])
async def test_a_folder_that_cannot_be_read_is_not_empty(client, tmp_path, part):
    """A failing drive: its marker is there, its folders give errors."""
    await _on_drive(client, tmp_path)
    doc = get_docs_dir() / "b"
    before, folder = _files(doc / "audio"), (doc / part).resolve()
    folder.chmod(0)
    try:
        with audio_store.AUDIO_DELETE_LOCK:
            assert not places.leave_if_empty(doc)
        places.sweep()
    finally:
        folder.chmod(0o755)
    places.sweep()
    assert before and _files(doc / "audio") == before and places.state().trash == []


async def test_a_drive_that_goes_while_it_is_looked_at(client, tmp_path, monkeypatch):
    await _on_drive(client, tmp_path)
    doc, has_files, plug_in = get_docs_dir() / "b", places._has_files, []
    before = _files(doc / "audio")

    def gone(top):
        plug_in or plug_in.append(_unplug(tmp_path / "hdd"))
        return has_files(top)

    monkeypatch.setattr(places, "_has_files", gone)
    with audio_store.AUDIO_DELETE_LOCK:
        assert not places.leave_if_empty(doc)
    plug_in[0]()
    assert _files(doc / "audio") == before


async def test_a_new_book_on_a_drive_too_full_for_its_folder(client, tmp_path, monkeypatch):
    """Nothing leads to the drive yet, and it is the one that is full."""
    from app.services import generation, mixed_voices

    hdd = await _add(client, tmp_path / "hdd")
    await client.put(f"/api/storage/locations/{hdd}/default")
    await _doc(client, "b")
    await _doc(client, "here")
    _make_audio("here")
    mkdir = Path.mkdir

    def full(self, *a, **k):
        if (tmp_path / "hdd") in self.parents:
            raise OSError(28, "No space left on device")
        return mkdir(self, *a, **k)

    monkeypatch.setattr(Path, "mkdir", full)
    chunk = json.loads((get_docs_dir() / "b" / "chunks.json").read_text())[0]
    with pytest.raises(audio_store.AudioWriteError) as failed:
        await audio_store.write(
            doc_id="b", chunk_id=chunk["id"], engine_id="kokoro", voice_id="v", speed=1.0,
            synth=audio_store.silent_synth(), words=[], timing_source="native", text_hash=chunk["text_hash"],
        )
    await disk_space.report_storage_error(failed.value)
    assert list(generation._cannot_save("here", ["b"]).away) == ["b"]
    assert disk_space.describe().startswith("hdd is full")
    with pytest.raises(audio_store.AudioWriteError) as failed:  # parts in another voice
        mixed_voices._save_state("b", {"parts": {}, "pending": {}, "loose": []})
    assert failed.value.folder == tmp_path / "hdd"
    _unplug(tmp_path / "hdd")
    assert places.next_location(get_docs_dir() / "b") == "internal"
    disk_space.reset()


async def test_an_export_that_lost_its_place_names_the_drive(client, tmp_path, monkeypatch):
    from app.services import export

    await _add(client, tmp_path / "hdd")
    await _doc(client, "b")
    app, db = client.app, client.app.state.db

    def full(*_a, **_k):
        raise audio_store.AudioWriteError(OSError(28, "No space left on device"), tmp_path / "hdd")

    monkeypatch.setattr(export, "compute_export_plan", full)
    await write(db, "INSERT INTO jobs (id, doc_id, kind, status, created_at) VALUES ('j','b','export','running','now')")
    await export._run_export(
        db=db, bus=app.state.bus, engines=app.state.engines, doc_id="b", job_id="j", fmt="m4b",
        engine_id="kokoro", voice_id="af_heart", speed=1.0, include_skippable=False,
    )
    ((message,),) = [tuple(r) for r in await db.execute_fetchall("SELECT message FROM jobs")]
    assert message.startswith("hdd is full: ")


async def test_two_full_drives(client, tmp_path, monkeypatch):
    from app.services import generation

    await _on_drive(client, tmp_path, "one", "a")
    await _on_drive(client, tmp_path, "two", "b")
    for doc in "ab":
        folder = audio_store.chunk_audio_dir(doc, "kokoro", "af_heart", 1.0)
        await disk_space.report_storage_error(audio_store.AudioWriteError(OSError(28, "No space left on device"), folder))
    said = generation._cannot_save(None, ["a", "b"])
    assert said.away["a"].startswith("one is full") and said.away["b"].startswith("two is full")
    monkeypatch.setattr(disk_space, "_same_disk", lambda a, b: a.is_relative_to(b.parents[3]))
    await disk_space.report_ok((get_docs_dir() / "a" / "audio").resolve())
    assert list(generation._cannot_save(None, ["a", "b"]).away) == ["b"]


async def test_some_room_is_kept(client, monkeypatch):
    """For the database, and to move books off a full disk."""
    await _doc(client, "b")
    chunk = json.loads((get_docs_dir() / "b" / "chunks.json").read_text())[0]
    monkeypatch.setattr(disk_space, "free_bytes", lambda *_: audio_store.KEPT_FREE_BYTES - 1)
    with pytest.raises(audio_store.AudioWriteError) as failed:
        await audio_store.write(
            doc_id="b", chunk_id=chunk["id"], engine_id="kokoro", voice_id="v", speed=1.0,
            synth=audio_store.silent_synth(), words=[], timing_source="native", text_hash=chunk["text_hash"],
        )
    assert disk_space.is_disk_full(failed.value)
