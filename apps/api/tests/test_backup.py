"""Back up and restore (services/backup.py, routers/backup.py)."""

from __future__ import annotations

import asyncio
import errno
import io
import json
import os
import shutil
import sqlite3
import threading
import wave
import zipfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from app.db import SCHEMA_VERSION, open_db
from app.services import backup, bookmarks, own_voices
from tests.dbwrite import write

NOW = "2026-12-19T12:00:00+00:00"


@pytest.fixture(autouse=True)
def models(tmp_path, monkeypatch):
    """Where the engines keep voices; never the real folder."""
    monkeypatch.delenv("KOKORO_VOICES_DIR", raising=False)
    return use_models(monkeypatch, tmp_path / "models")


def use_models(monkeypatch, folder: Path) -> Path:
    # Not HF_HOME: reading a book needs the real one.
    monkeypatch.setattr(own_voices, "_base_dir", lambda: folder)
    return folder


async def make_library(data: Path, home: Path, *, docs=("doc-a", "doc-b")) -> Path:
    """Two books with everything a user could lose, and a library folder."""
    library = home / "Books"
    (library / "Asimov").mkdir(parents=True)
    (library / "Asimov" / "Fundação.epub").write_bytes(b"epub-original")
    data.mkdir(parents=True, exist_ok=True)
    db = await open_db(data / "app.sqlite")
    for n, doc in enumerate(docs):
        d = data / "docs" / doc
        audio = d / "audio" / "kokoro" / "af_heart" / "1.0"
        audio.mkdir(parents=True)
        (d / "images").mkdir()
        (d / "exports").mkdir()
        (d / "source.epub").write_bytes(b"src" * 100)
        (d / "text.json").write_text(json.dumps({"doc": doc}))
        (d / "chunks.json").write_text("[]")
        (d / "cover.png").write_bytes(b"png")
        (d / "images" / "i1.png").write_bytes(b"img")
        for name in ("c1.opus", "c1.json", "c1.pad200.webm", "c2.opus.tmp", "c3.opus"):
            (audio / name).write_bytes(name.encode())
        export = d / "exports" / "exp-1.m4b"
        export.write_bytes(b"m4b")
        (d / "exports" / "exp-unfinished.m4b").write_bytes(b"half")
        await write(
            db,
            "INSERT INTO documents (id, title, filename, status, created_at, position_sentence_id, position_offset_s,"
            " finished, audio_mode, prepared_at, library_book_id)"
            " VALUES (?, ?, 'f.epub', 'ready', ?, 'b1:s2', 1.5, ?, 'full', ?, ?)",
            (doc, f"Book {doc}", NOW, n, NOW, "Asimov/Fundação.epub" if n == 0 else None),
        )
        await write(
            db,
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, path)"
            " VALUES (?, 'c1', 'kokoro', 'af_heart', 1.0, 'ready', ?)", (doc, str(audio / "c1.opus")))
        await write(
            db,
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, path)"
            " VALUES (?, 'gone', 'kokoro', 'af_heart', 1.0, 'ready', ?)", (doc, str(audio / "gone.opus")))
        for job, status, path in (("e1", "done", str(export)), ("e2", "running", None), ("e3", "failed", None)):
            await write(
                db,
                "INSERT INTO jobs (id, doc_id, kind, status, result_path, created_at) VALUES (?, ?, 'export', ?, ?, ?)",
                (f"{job}-{doc}", doc, status, path, NOW))
        await write(
            db,
            "INSERT INTO bookmarks (id, document_id, sentence_id, quote, context_hash, note, created_at, updated_at)"
            " VALUES (?, ?, 'b1:s1', 'q', 'h', 'my note', ?, ?)", (f"bm-{doc}", doc, NOW, NOW))
        await write(
            db,
            "INSERT INTO listening_sessions (id, document_id, device, started_at, ended_at, listened_s)"
            " VALUES (?, ?, 'desktop', ?, ?, 60)", (f"ls-{doc}", doc, NOW, NOW))
    await write(db, "INSERT INTO collections (id, name, created_at) VALUES ('col', 'SF', ?)", (NOW,))
    await write(db, "INSERT INTO collection_items (collection_id, document_id, added_at) VALUES ('col', ?, ?)", (docs[0], NOW))
    await write(db, "UPDATE settings SET library_folder_path = ?, default_speed = 1.25", (str(library),))
    await db.close()
    return library


def make_backup(data: Path, target: Path, home: Path, *, audio=True, library=True, **kw) -> list[str]:
    return backup.create_backup(
        data_dir=data, target=target, home=str(home), app_version="0.3.0", include_audio=audio,
        include_library=library, window_settings={"player.volume": "0.5"},
        cancel=kw.pop("cancel", threading.Event()), **kw,
    )


async def prepare(source: Path, data: Path, home: Path, folder: Path | None = None, **kw):
    return await backup.prepare_restore(
        source=source, data_dir=data, home=str(home), library_folder=str(folder) if folder else None,
        cancel=kw.pop("cancel", threading.Event()), **kw,
    )


def rows(data: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(data / "app.sqlite")) as db:
        return db.execute(sql).fetchall()


def tree(top: Path) -> dict[str, bytes]:
    return {p.relative_to(top).as_posix(): p.read_bytes() for p in sorted(top.rglob("*")) if p.is_file()}


@pytest.fixture
def old(tmp_path):
    (tmp_path / "alice").mkdir()
    return tmp_path / "alice" / "data", tmp_path / "alice"


@pytest.fixture
def new(tmp_path):
    (tmp_path / "bob" / "data").mkdir(parents=True)
    return tmp_path / "bob" / "data", tmp_path / "bob"


USER_DATA = [
    "SELECT id, title, position_sentence_id, position_offset_s, finished, library_book_id FROM documents ORDER BY id",
    # Without `synced_at`: test_a_phone_gets_the_bookmarks_that_came_back.
    "SELECT id, document_id, sentence_id, offset_s, end_sentence_id, quote, context_hash, chapter_title, note, lost,"
    " created_at, updated_at, deleted_at FROM bookmarks ORDER BY id",
    "SELECT * FROM collections",
    "SELECT * FROM collection_items",
    "SELECT * FROM listening_sessions ORDER BY id",
    "SELECT default_speed, default_voice_id, skip_credits FROM settings",
]


async def test_everything_comes_back_for_another_user_and_folder(old, new, tmp_path):
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    info = backup.inspect(target)
    assert (info.books, info.audio, len(info.library_files)) == (2, True, 1)
    assert backup.suggested_library_folder(info, str(new[1])) == str(new[1] / "Books")

    data, home = new
    restored = await prepare(target, data, home, home / "Elsewhere")
    assert restored.window_settings == {"player.volume": "0.5"}
    assert backup.is_pending(data)
    assert not (data / "app.sqlite").exists()
    assert backup.apply_pending_restore(data) is True

    for sql in USER_DATA:
        assert rows(data, sql) == rows(old[0], sql), sql
    for doc in ("doc-a", "doc-b"):
        before = tree(old[0] / "docs" / doc)
        audio = "audio/kokoro/af_heart/1.0/"
        # Made again on demand, unfinished, or half of a pair.
        for left_out in (audio + "c1.pad200.webm", audio + "c2.opus.tmp", audio + "c3.opus", "exports/exp-unfinished.m4b"):
            del before[left_out]
        assert tree(data / "docs" / doc) == before

    part = data / "docs" / "doc-a" / "audio" / "kokoro" / "af_heart" / "1.0" / "c1.opus"
    assert rows(data, "SELECT chunk_id, path FROM chunk_audio WHERE doc_id = 'doc-a'") == [("c1", str(part))]
    assert rows(data, "SELECT id, result_path FROM jobs WHERE doc_id = 'doc-a' ORDER BY id") == [
        ("e1-doc-a", str(data / "docs" / "doc-a" / "exports" / "exp-1.m4b")), ("e3-doc-a", None)]
    assert rows(data, "SELECT library_folder_path FROM settings") == [(str(home / "Elsewhere"),)]
    assert tree(home / "Elsewhere") == {"Asimov/Fundação.epub": b"epub-original"}


async def test_without_audio_the_books_are_prepared_again(old, new, tmp_path):
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], audio=False, library=False)
    assert not any("/audio/" in n or "/exports/" in n or n.startswith("library/") for n in zipfile.ZipFile(target).namelist())
    data, home = new
    await prepare(target, data, home, home / "Books")
    backup.apply_pending_restore(data)
    assert rows(data, "SELECT COUNT(*) FROM chunk_audio") == [(0,)]
    assert rows(data, "SELECT id, background_synthesis, queue_position, prepared_at FROM documents ORDER BY id") == [
        ("doc-a", 1, 0, None), ("doc-b", 1, 1, None)]
    # The folder isn't on this computer, and the backup didn't bring it.
    assert rows(data, "SELECT library_folder_path FROM settings") == [(None,)]
    assert not (home / "Books").exists()


async def test_files_already_in_the_library_folder_are_kept(old, new, tmp_path):
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    data, home = new
    mine = home / "Books" / "Asimov" / "Fundação.epub"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"mine")
    await prepare(target, data, home, home / "Books")
    assert tree(home / "Books") == {"Asimov/Fundação.epub": b"mine"}


async def test_older_schema_is_migrated_and_newer_refused(old, new, tmp_path):
    await make_library(*old)
    with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
        db.execute("ALTER TABLE settings DROP COLUMN favourite_voices_json")
        db.execute("PRAGMA user_version = 41")
        db.commit()
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    await prepare(target, *new)
    backup.apply_pending_restore(new[0])
    assert rows(new[0], "PRAGMA user_version") == [(SCHEMA_VERSION,)]
    assert rows(new[0], "SELECT favourite_voices_json FROM settings") == [("[]",)]

    newer = rewrite(target, tmp_path / "newer.zip", manifest={"schema_version": SCHEMA_VERSION + 1, "app_version": "9.9"})
    with pytest.raises(backup.BackupError, match="newer Kotoba .9.9."):
        backup.inspect(newer)


def rewrite(
    source: Path, dest: Path, *, manifest: dict | None = None, add: dict[str, bytes] | None = None,
    sql: str | None = None, drop: Callable[[str], bool] = lambda name: False,
) -> Path:
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(dest, "w") as b:
        for name in a.namelist():
            if drop(name):
                continue
            content = a.read(name)
            if name == "manifest.json" and manifest:
                content = json.dumps({**json.loads(content), **manifest}).encode()
            if name == "app.sqlite" and sql:
                tmp = dest.with_suffix(".sqlite")
                tmp.write_bytes(content)
                with closing(sqlite3.connect(tmp)) as db:
                    db.executescript(sql)
                content = tmp.read_bytes()
            b.writestr(name, content)
        for name, content in (add or {}).items():
            b.writestr(name, content)
    return dest


@pytest.mark.parametrize("change", [
    {"add": {"../evil": b"x"}},
    {"add": {"/etc/evil": b"x"}},
    {"add": {"docs/../../evil": b"x"}},
    {"add": {"docs/doc-a/../../../evil": b"x"}},
    {"add": {"docs/evil": b"x"}},
    {"add": {"restore.sh": b"x"}},
    {"add": {"library/../x.epub": b"x"}},
    {"manifest": {"library_files": [{"name": "../../evil.epub", "entry": "library/0.epub"}]}},
    {"manifest": {"format": "other"}},
    {"manifest": {"library_files": 3}},
    {"sql": "UPDATE documents SET id = '../../x' WHERE id = 'doc-b'"},
    {"sql": "UPDATE documents SET voice_id = '../../../x'"},
    {"sql": "INSERT INTO book_references (document_id, reference_document_id, language, created_at, updated_at) VALUES ('doc-a', '../../x', 'en', '', '')"},
    {"sql": "INSERT INTO book_references (document_id, language, created_at, updated_at) VALUES ('doc-a', '../../x', '', '')"},
    {"sql": "CREATE TRIGGER t AFTER UPDATE ON settings BEGIN DELETE FROM documents; END"},
    {"sql": "PRAGMA user_version = 0"},
    {"add": {"docs/doc-a/audio/mix.json": b'{"parts": {"c1": ["kokoro", "../../x"]}}'}},
    {"add": {"docs/doc-a/audio/mix.json": b'{"parts": {}, "loose": [["h", "..", "v"]]}'}},
    {"add": {"docs/doc-a/audio/mix.json": b"not json"}},
    {"manifest": {"library_files": [{"name": "x.epub", "entry": "docs/doc-a/text.json"}]}},
    {"manifest": {"library_files": [{"name": "x.epub", "entry": "app.sqlite"}]}},
    {"manifest": {"library_files": [{"name": "x.epub", "entry": "docs/doc-z/source.epub"}]}},
    {"manifest": {"library_files": [
        {"name": "x.epub", "entry": "docs/doc-a/source.epub"}, {"name": "y.epub", "entry": "docs/doc-a/source.epub"}]}},
])
async def test_crafted_archives_are_refused(old, new, tmp_path, change):
    await make_library(*old)
    await make_library(*new)
    before = tree(tmp_path / "bob")
    good = tmp_path / "b.zip"
    make_backup(old[0], good, old[1])
    bad = rewrite(good, tmp_path / "bad.zip", **change)
    with pytest.raises(backup.BackupError, match="damaged"):
        await prepare(bad, *new, new[1] / "Books")
    assert tree(tmp_path / "bob") == before
    assert not (tmp_path / "evil").exists()


def test_windows_names_are_checked():
    ok = lambda n: backup._safe_name(n, windows=True)  # noqa: E731
    assert ok("docs/doc-a/text.json")
    for bad in ("C:/x", "a\\..\\b", "a/b:stream", "nul", "docs/COM1.txt", "a/b.", "a/b "):
        assert not ok(bad), bad


async def test_damaged_and_truncated_files(old, new, tmp_path):
    await make_library(*old)
    good = tmp_path / "b.zip"
    make_backup(old[0], good, old[1])
    raw = good.read_bytes()
    (tmp_path / "cut.zip").write_bytes(raw[: len(raw) // 2])
    flipped = bytearray(raw)
    at = raw.index(b"srcsrcsrc") + 5
    flipped[at] ^= 0xFF
    (tmp_path / "flip.zip").write_bytes(flipped)
    (tmp_path / "text.zip").write_text("hello")
    for name in ("cut.zip", "flip.zip", "text.zip"):
        with pytest.raises(backup.BackupError, match="damaged"):
            await prepare(tmp_path / name, *new)
        assert os.listdir(new[0]) == []


async def test_cancel_and_full_disk_leave_the_library_alone(old, new, tmp_path, monkeypatch):
    await make_library(*old)
    await make_library(*new)
    good = tmp_path / "b.zip"
    make_backup(old[0], good, old[1])
    before = tree(tmp_path / "bob")

    cancel = threading.Event()
    with pytest.raises(backup.Cancelled):
        await prepare(good, *new, new[1] / "Other", cancel=cancel, progress=lambda done, total: done and cancel.set())
    assert tree(tmp_path / "bob") == before

    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**9, 10**9, 1000))
    with pytest.raises(backup.BackupError, match="Not enough disk space"):
        await prepare(good, *new)
    assert tree(tmp_path / "bob") == before
    assert backup.apply_pending_restore(new[0]) is None


async def test_a_discarded_restore_takes_its_books_out_of_the_library_folder(old, new, tmp_path):
    """They were all added to the library that the user kept."""
    library = await make_library(*old)
    (library / "Le Guin").mkdir()
    (library / "Le Guin" / "New.txt").write_text("new")
    (library / "Changed.txt").write_text("changed")
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    data, home = new
    (home / "Books" / "Asimov").mkdir(parents=True)
    (home / "Books" / "mine.txt").write_text("mine")
    await prepare(target, data, home, home / "Books")
    assert (home / "Books" / "Le Guin" / "New.txt").is_file()
    waiting = {"Asimov/Fundação.epub", "Le Guin/New.txt", "Changed.txt"}
    assert backup.waiting_books(data, home / "Books") == waiting  # a sync meanwhile leaves them alone
    assert backup.waiting_books(data, home) == set()
    (home / "Books" / "Changed.txt").write_text("the user's own by now")

    backup.discard_pending(data)
    assert tree(home / "Books") == {"mine.txt": b"mine", "Changed.txt": b"the user's own by now"}
    assert sorted(os.listdir(home / "Books")) == ["Asimov", "Changed.txt", "mine.txt"]
    assert os.listdir(data) == []


async def test_a_restore_that_goes_back_takes_its_books_out_too(old, new, tmp_path):
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    data, home = new
    (home / "Books").mkdir()
    await make_library(data, home / "x", docs=("doc-old",))
    await prepare(target, data, home, home / "Books")
    assert backup.apply_pending_restore(data) is True
    assert (home / "Books" / "Asimov" / "Fundação.epub").is_file()
    assert backup.roll_back(data)  # it didn't open
    assert os.listdir(home / "Books") == []
    assert rows(data, "SELECT id FROM documents") == [("doc-old",)]


async def test_failed_backup_leaves_no_files(old, tmp_path, monkeypatch):
    await make_library(*old)
    out = tmp_path / "out"
    out.mkdir()
    (out / "b.zip").write_bytes(b"an older backup")
    before = tree(old[0])

    cancel = threading.Event()
    with pytest.raises(backup.Cancelled):
        make_backup(old[0], out / "b.zip", old[1], cancel=cancel, progress=lambda done, total: done and cancel.set())

    def full(*a):
        raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.raises(backup.BackupError, match="Not enough disk space to write the backup"):
        make_backup(old[0], out / "b.zip", old[1], progress=full)
    assert tree(out) == {"b.zip": b"an older backup"}
    assert tree(old[0]) == before


async def test_book_replaced_during_the_backup(old, new, tmp_path):
    """A re-extraction between the snapshot and the copy: start over, so the
    text matches the database."""
    await make_library(*old)
    text = old[0] / "docs" / "doc-b" / "text.json"
    runs = []

    def progress(done, total):
        if done == 0:
            runs.append(1)
            if len(runs) == 1:
                tmp = text.with_suffix(".tmp")
                tmp.write_text('{"new": "text, of another length"}')
                tmp.replace(text)
                with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
                    db.execute("UPDATE documents SET position_sentence_id = 'new' WHERE id = 'doc-b'")
                    db.commit()

    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], progress=progress)
    assert len(runs) == 2
    await prepare(target, *new)
    backup.apply_pending_restore(new[0])
    assert "another length" in (new[0] / "docs" / "doc-b" / "text.json").read_text()
    assert rows(new[0], "SELECT position_sentence_id FROM documents WHERE id = 'doc-b'") == [("new",)]


async def test_swap_survives_a_crash_at_every_step(old, new, tmp_path, monkeypatch):
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], library=False)
    real = os.rename
    for crash_at in range(1, 10):
        data = tmp_path / f"home{crash_at}" / "data"
        await make_library(data, data.parent, docs=("doc-old",))
        await prepare(target, data, data.parent)
        calls = []

        def rename(a, b):
            calls.append(1)
            if len(calls) == crash_at:
                raise KeyboardInterrupt  # not an OSError: nothing gets to clean up
            real(a, b)

        monkeypatch.setattr(os, "rename", rename)
        crashed = False
        try:
            backup.apply_pending_restore(data)
        except KeyboardInterrupt:
            crashed = True
        monkeypatch.setattr(os, "rename", real)
        if crashed:
            assert backup.apply_pending_restore(data) is True
        backup.remove_previous(data)
        assert rows(data, "SELECT id FROM documents ORDER BY id") == [("doc-a",), ("doc-b",)]
        assert sorted(os.listdir(data / "docs")) == ["doc-a", "doc-b"]
        assert sorted(os.listdir(data)) == ["app.sqlite", "docs"]
        if not crashed:
            break
    else:
        pytest.fail("never got through")
    assert crash_at > 4


async def test_a_phone_gets_the_bookmarks_that_came_back(old, new, tmp_path):
    """Its cursor is past everything in the backup by then."""
    await make_library(*old)
    with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
        db.execute("UPDATE bookmarks SET synced_at = ?", (NOW,))
        db.commit()
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], library=False)
    data, home = new
    await prepare(target, data, home)
    cursor = bookmarks.now_iso()  # the phone syncs until Kotoba is started again
    assert backup.apply_pending_restore(data) is True
    for synced_at, updated_at in rows(data, "SELECT synced_at, updated_at FROM bookmarks"):
        assert synced_at >= cursor
        assert updated_at == NOW  # no newer than a change made on the phone


async def test_swap_that_fails_goes_back(old, new, tmp_path, monkeypatch):
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], library=False)
    real = os.rename
    for fail_at in range(1, 6):
        data = tmp_path / f"home{fail_at}" / "data"
        await make_library(data, data.parent, docs=("doc-old",))
        before = tree(data / "docs")
        await prepare(target, data, data.parent)
        calls = []

        def rename(a, b):
            calls.append(1)
            if len(calls) == fail_at:
                raise PermissionError(errno.EACCES, "in use")
            real(a, b)

        monkeypatch.setattr(os, "rename", rename)
        assert backup.apply_pending_restore(data) is False
        monkeypatch.setattr(os, "rename", real)
        assert rows(data, "SELECT id FROM documents") == [("doc-old",)]
        assert tree(data / "docs") == before
        assert sorted(os.listdir(data)) == ["app.sqlite", "docs"]


# -- over HTTP, through the app's startup ----------------------------------


async def wait(client, state: str) -> dict:
    for _ in range(200):
        s = (await client.get("/api/backup/status")).json()
        if s["state"] != "running":
            assert s["state"] == state, s
            return s
        await asyncio.sleep(0.02)
    raise AssertionError("still running")


async def test_api_round_trip(old, tmp_path, monkeypatch):
    from app.main import app

    data, home = old
    await make_library(data, home)
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("HOST_HOME", str(home))
    target = str(tmp_path / "b.zip")

    def connect():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")

    async with app.router.lifespan_context(app), connect() as c:
        est = (await c.get("/api/backup/estimate")).json()
        assert est["books"] == 2 and est["library_files"] == 1 and est["audio_bytes"] > 0
        assert (await c.post("/api/backup/create", json={"path": "relative.zip"})).status_code == 400
        assert (await c.post("/api/backup/create", json={"path": "/tmp/.bashrc"})).status_code == 400
        r = await c.post("/api/backup/create", json={"path": target, "include_audio": True, "include_library": True,
                                                     "window_settings": {"player.volume": "0.5"}})
        assert r.status_code == 202
        await wait(c, "done")
        contents = (await c.post("/api/backup/inspect", json={"path": target})).json()
        assert contents["library_folder"] == str(home / "Books") and contents["library_folder_exists"]
        assert contents["with_text"]
        assert (await c.post("/api/backup/inspect", json={"path": str(tmp_path / "no.zip")})).status_code == 400

        # Lost after the backup...
        await write(app.state.db, "DELETE FROM documents WHERE id = 'doc-a'")
        await c.post("/api/backup/restore", json={"path": target, "library_folder": contents["library_folder"]})
        assert (await wait(c, "ready"))["window_settings"] == {"player.volume": "0.5"}
        assert (await c.post("/api/backup/create", json={"path": target})).status_code == 409
        assert (await c.post("/api/backup/cancel")).json()["state"] == "cancelled"
        assert not backup.is_pending(data)
        await c.post("/api/backup/restore", json={"path": target, "library_folder": contents["library_folder"]})
        await wait(c, "ready")
        assert len((await c.get("/api/docs")).json()) == 1

    # ...and back after a restart.
    async with app.router.lifespan_context(app), connect() as c:
        assert (await c.get("/api/backup/status")).json()["last_restore"] == "ok"
        assert len((await c.get("/api/docs")).json()) == 2
        for _ in range(100):
            if not (data / backup.PREVIOUS).exists():
                break
            await asyncio.sleep(0.02)
        assert not (data / backup.PREVIOUS).exists()


async def test_keeping_the_current_library_keeps_it_as_it_was(old, new, tmp_path, monkeypatch):
    from app.main import app

    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    data, home = new
    (home / "Books").mkdir()
    (home / "Books" / "mine.txt").write_text("My own book.")
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("HOST_HOME", str(home))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c,
    ):
        await c.put("/api/settings", json={"library_folder_path": str(home / "Books")})
        assert (await c.post("/api/library/sync")).json()["total"] == 1
        await c.post("/api/backup/restore", json={"path": str(target), "library_folder": str(home / "Books")})
        await wait(c, "ready")
        assert (home / "Books" / "Asimov" / "Fundação.epub").is_file()
        assert (await c.post("/api/library/sync")).json()["imported"] == 0  # a rescan while it waits
        await c.post("/api/backup/cancel")
        assert (await c.post("/api/library/sync")).json()["imported"] == 0
        assert [d["library_book_id"] for d in (await c.get("/api/docs")).json()] == ["mine.txt"]
    assert [p.name for p in (home / "Books").glob("[!.]*")] == ["mine.txt"]


async def test_a_restored_library_that_wont_open_is_rolled_back(old, tmp_path, monkeypatch):
    from app.main import app

    data, home = old
    await make_library(data, home)
    target = tmp_path / "b.zip"
    make_backup(data, target, home)
    await prepare(target, data, home)
    (data / backup.STAGING / "app.sqlite").write_bytes(b"not a database, " * 100)
    monkeypatch.setenv("DATA_DIR", str(data))
    async with app.router.lifespan_context(app):
        assert app.state.backup.status.last_restore == "failed"
        cur = await app.state.db.execute("SELECT COUNT(*) FROM documents")
        assert (await cur.fetchone())[0] == 2


# -- without the text ------------------------------------------------------


def book_text(*sentences: str) -> str:
    """A text.json with one block per sentence."""
    return json.dumps({"chapters": [], "blocks": [
        {"id": f"b{n}", "char_start": 0, "text": s, "sentences": [{"id": f"b{n}:s0", "char_start": 0, "char_end": len(s)}]}
        for n, s in enumerate(sentences)
    ]})


async def test_without_audio_a_finished_book_comes_back_ready(old, new, tmp_path):
    """#207: its text goes in, so it isn't read again, and its place is the
    exact sentence. A book still being imported brings only its file and the
    sentence its position is at, and is read again."""
    await make_library(*old)
    for doc in ("doc-a", "doc-b"):
        d = old[0] / "docs" / doc
        (d / "extract.log").write_text("log")
        (d / "text.json").write_text(book_text("One.", "Two.", "Three."))
    with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
        db.execute("UPDATE documents SET position_sentence_id = 'b1:s0'")
        db.execute("UPDATE documents SET status = 'extracting' WHERE id = 'doc-b'")
        db.commit()
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], audio=False, library=False)
    assert sorted(zipfile.ZipFile(target).namelist()) == [
        "app.sqlite",
        "docs/doc-a/chunks.json", "docs/doc-a/cover.png", "docs/doc-a/images/i1.png", "docs/doc-a/source.epub",
        "docs/doc-a/text.json",
        "docs/doc-b/position.json", "docs/doc-b/source.epub",
        "manifest.json",
    ]

    await prepare(target, *new)
    backup.apply_pending_restore(new[0])
    assert rows(new[0], "SELECT id, status, position_sentence_id FROM documents ORDER BY id") == [
        ("doc-a", "ready", "b1:s0"), ("doc-b", "extracting", "b1:s0")]  # doc-b: read again at the start
    assert (new[0] / "docs" / "doc-a" / "text.json").read_text() == book_text("One.", "Two.", "Three.")
    # Backing up before doc-b has been read again keeps its anchor.
    again = tmp_path / "again.zip"
    make_backup(new[0], again, new[1], audio=False, library=False)
    name = "docs/doc-b/position.json"
    assert zipfile.ZipFile(again).read(name) == zipfile.ZipFile(target).read(name)


async def test_a_backup_made_before_books_brought_their_text_restores(old, new, tmp_path):
    """Until #207 a book without audio came without its text: it is read
    again, and finds its place by `position.json`."""
    await make_library(*old)
    (old[0] / "docs" / "doc-a" / "text.json").write_text(book_text("One.", "Two.", "Three."))
    with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
        db.execute("UPDATE documents SET position_sentence_id = 'b1:s0'")
        db.commit()
    from app.services import bookmarks

    anchor = bookmarks.make_anchor(old[0] / "docs" / "doc-a", "b1:s0")
    current = tmp_path / "b.zip"
    make_backup(old[0], current, old[1], audio=False, library=False)
    assert backup.inspect(current).with_text
    older = rewrite(
        current, tmp_path / "older.zip", manifest={"text": None}, add={"docs/doc-a/position.json": anchor},
        drop=lambda n: n.startswith("docs/") and not n.endswith("/source.epub"),
    )
    assert not backup.inspect(older).with_text
    await prepare(older, *new)
    backup.apply_pending_restore(new[0])
    assert rows(new[0], "SELECT status, position_sentence_id FROM documents") == [("uploaded", "b1:s0")] * 2
    assert (new[0] / "docs" / "doc-a" / "position.json").read_bytes() == anchor


async def test_the_estimate_counts_the_text_of_finished_books(old):
    """#207: in the base size, not in the audio's."""
    await make_library(*old)
    d = old[0] / "docs" / "doc-a"
    text = sum((d / n).stat().st_size for n in ("text.json", "chunks.json", "cover.png", "images/i1.png"))
    before = backup.estimate(old[0], str(old[1]))
    with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
        db.execute("UPDATE documents SET status = 'extracting' WHERE id = 'doc-a'")
        db.commit()
    after = backup.estimate(old[0], str(old[1]))
    assert before["base_bytes"] - after["base_bytes"] == text
    assert after["audio_bytes"] - before["audio_bytes"] == text  # comes along with its audio


async def test_only_finished_books_bring_their_text(old, tmp_path):
    await make_library(*old)
    for sub in ("audio", "exports"):
        shutil.rmtree(old[0] / "docs" / "doc-b" / sub)
    (old[0] / "docs" / "doc-a" / "extract.log").write_text("log")
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], library=False)
    names = zipfile.ZipFile(target).namelist()
    assert "docs/doc-a/text.json" in names and "docs/doc-a/images/i1.png" in names
    assert "docs/doc-b/text.json" in names and "docs/doc-b/cover.png" in names
    assert not any(n.endswith("extract.log") for n in names)
    for status in ("extracting", "uploaded", "failed"):
        with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
            db.execute("UPDATE documents SET status = ? WHERE id = 'doc-b'", (status,))
            db.commit()
        make_backup(old[0], target, old[1], library=False)
        names = zipfile.ZipFile(target).namelist()
        assert [n for n in names if n.startswith("docs/doc-b/")] == ["docs/doc-b/source.epub"], status


async def test_a_book_without_its_file_keeps_its_text(old, tmp_path):
    await make_library(*old)
    (old[0] / "docs" / "doc-a" / "source.epub").unlink()
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], audio=False, library=False)
    assert "docs/doc-a/text.json" in zipfile.ZipFile(target).namelist()


def test_the_position_is_found_in_renumbered_text(tmp_path):
    from app.services import bookmarks

    (tmp_path / "text.json").write_text(book_text("One.", "Same.", "Two.", "Same.", "Three."))
    (tmp_path / bookmarks.ANCHOR_FILE).write_bytes(bookmarks.make_anchor(tmp_path, "b3:s0"))
    (tmp_path / "text.json").write_text(book_text("New.", "New too.", "One.", "Same.", "Two.", "Same.", "Three."))
    sentences = bookmarks.load_sentences(tmp_path)
    assert bookmarks.relocate_by_anchor(tmp_path, sentences, "b3:s0") is not None
    (tmp_path / bookmarks.ANCHOR_FILE).write_text("[1]")
    assert bookmarks.relocate_by_anchor(tmp_path, sentences, "b3:s0") is None


async def test_a_restored_book_is_ready_or_read_again_and_keeps_its_place(tmp_path, monkeypatch):
    """A real book through backup and restore: from a backup with its text it
    is ready at once, with its exact place (#207); from an older one without
    it, the startup repair reads it again and finds the place."""
    from app.main import app
    from app.services import bookmarks
    from tests.conftest import OUTLINE_PDF

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOST_HOME", str(home))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "a"))

    def connect():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")

    async def ready(c, doc_id):
        for _ in range(600):
            doc = (await c.get(f"/api/docs/{doc_id}")).json()
            if doc["status"] in ("ready", "failed"):
                assert doc["status"] == "ready", doc
                return doc
            await asyncio.sleep(0.1)
        raise AssertionError("never ready")

    async with app.router.lifespan_context(app), connect() as c:
        doc_id = (await c.post("/api/docs", files={"file": ("outline.pdf", OUTLINE_PDF.read_bytes())})).json()["id"]
        await ready(c, doc_id)
    doc_dir = tmp_path / "a" / "docs" / doc_id
    sentences = bookmarks.load_sentences(doc_dir)
    # As if an older Kotoba had numbered the sentences differently.
    chunks = json.loads((doc_dir / "chunks.json").read_text())
    spoken = [i for c in chunks for i in c["sentence_ids"]]
    texts = [s.text for s in sentences]
    target_sent = next(s for s in reversed(sentences) if s.id in spoken and texts.count(s.text) == 1)
    raw = json.loads((doc_dir / "text.json").read_text())
    for block in raw["blocks"]:
        for s in block["sentences"]:
            if s["id"] == target_sent.id:
                s["id"] = "b9999:s0"
    (doc_dir / "text.json").write_text(json.dumps(raw))
    with closing(sqlite3.connect(tmp_path / "a" / "app.sqlite")) as db:
        db.execute("UPDATE documents SET position_sentence_id = 'b9999:s0', position_offset_s = 1.5")
        db.commit()

    target = tmp_path / "b.zip"
    make_backup(tmp_path / "a", target, home, audio=False, library=False)
    assert f"docs/{doc_id}/text.json" in zipfile.ZipFile(target).namelist()

    (tmp_path / "c").mkdir()
    await prepare(target, tmp_path / "c", home)
    backup.apply_pending_restore(tmp_path / "c")
    assert rows(tmp_path / "c", "SELECT status, position_sentence_id FROM documents") == [("ready", "b9999:s0")]
    assert (tmp_path / "c" / "docs" / doc_id / "text.json").read_text() == (doc_dir / "text.json").read_text()

    older = rewrite(
        target, tmp_path / "older.zip",
        add={f"docs/{doc_id}/{bookmarks.ANCHOR_FILE}": bookmarks.make_anchor(doc_dir, "b9999:s0")},
        drop=lambda n: n.startswith("docs/") and "/source." not in n,
    )
    (tmp_path / "b").mkdir()
    await prepare(older, tmp_path / "b", home)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "b"))
    async with app.router.lifespan_context(app), connect() as c:
        doc = await ready(c, doc_id)
        assert (doc["position_sentence_id"], doc["position_offset_s"]) == (target_sent.id, 1.5)
        for _ in range(100):
            if (await c.get(f"/api/docs/{doc_id}")).json()["has_cover"]:
                break
            await asyncio.sleep(0.1)
        assert (await c.get(f"/api/docs/{doc_id}")).json()["has_cover"]
    assert not (tmp_path / "b" / "docs" / doc_id / bookmarks.ANCHOR_FILE).exists()


# -- voices the user made ---------------------------------------------------


def wav(seconds: float = 3, *, channels: int = 1, width: int = 2, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x01" * int(seconds * rate) * channels * width)
    return buf.getvalue()


def blend(n: int, name: str = "Mine", first: str = "af_heart") -> dict:
    return {"id": f"af_blend_{n:08x}", "name": name,
            "components": [{"voice": first, "weight": 0.7}, {"voice": "am_adam", "weight": 0.3}]}


def put(top: Path, files: dict[str, bytes | dict | list]) -> None:
    for name, content in files.items():
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())


DESIGN = {"description": "An old man", "language": "en-GB", "name": "Old man"}
CLONE = {"description": "Cloned from a recording", "language": "nl", "name": "Opa"}
PACE = {"description": "Opa, slow", "language": "nl", "name": "Opa slow", "gender": None,
        "voice": "nl_clone-00000002", "pace": "slow"}
PRESET_PACE = {**PACE, "language": "en-US", "voice": "en-US_Savannah"}
SAVED = {
    "kokoro-voices/blends.json": [blend(1)],
    "kitten-voices/blends.json": [{**blend(2), "id": "en-US_blend_00000002"}],
    "voxcpm-voices/design-00000001.json": DESIGN,
    "voxcpm-voices/design-00000001.wav": wav(),
    "zonos-voices/clone-00000002.json": CLONE,
    "zonos-voices/clone-00000002.wav": wav(),
    "zonos-voices/pace-00000003.json": PACE,
    "zonos-voices/pace-00000004.json": PRESET_PACE,
}
IN_ARCHIVE = sorted("voices/" + n.replace("-voices/", "/") for n in SAVED)


def contents(top: Path) -> dict:
    """Like `tree`, without minding how the JSON is laid out."""
    return {n: json.loads(b) if n.endswith(".json") else b for n, b in tree(top).items()}


def in_archive(target: Path) -> list[str]:
    return sorted(n for n in zipfile.ZipFile(target).namelist() if n.startswith("voices/"))


def start(data: Path) -> None:
    """What the api does at startup."""
    backup.apply_pending_restore(data)
    backup.install_voices(data)
    backup.remove_previous(data)


@pytest.fixture
async def voices_zip(old, models, tmp_path):
    """A backup with a voice of every kind, made on a computer that also has
    packs, tries and leftovers."""
    await make_library(*old)
    put(models, {
        **SAVED,
        "kokoro-voices/af_heart.pt": b"pack",
        "kokoro-voices/.migrated": b"1",
        "voxcpm-voices/takes/0123456789abcdef.json": DESIGN,
        "voxcpm-voices/takes/0123456789abcdef.wav": wav(),
        "voxcpm-voices/.design-00000009.wav.ab.tmp": wav(),
    })
    target = tmp_path / "voices.zip"
    make_backup(old[0], target, old[1], audio=False, library=False)
    return target


async def test_voices_come_back_without_packs_and_tries(voices_zip, old, new, tmp_path, monkeypatch):
    assert in_archive(voices_zip) == IN_ARCHIVE
    assert backup.inspect(voices_zip).voices == backup.estimate(old[0], str(old[1]))["voices"] == 6
    there = use_models(monkeypatch, tmp_path / "other" / "models")
    await prepare(voices_zip, *new)
    assert not there.exists()
    start(new[0])
    assert contents(there) == SAVED
    assert sorted(os.listdir(new[0])) == ["app.sqlite", "docs"]


async def test_voices_already_here_stay(voices_zip, new, tmp_path, monkeypatch):
    there = use_models(monkeypatch, tmp_path / "other" / "models")
    mine = {
        "kokoro-voices/blends.json": [blend(7, "Here"), blend(1, "Here already")],
        "kokoro-voices/am_adam.pt": b"pack",
        "hf/hub/model.bin": b"weights",
        "voxcpm-voices/clone-00000007.json": CLONE,
        "voxcpm-voices/clone-00000007.wav": wav(4),
        "voxcpm-voices/design-00000001.json": {**DESIGN, "name": "Here already"},
        "voxcpm-voices/design-00000001.wav": wav(5),
        # Without its recording it is no voice: the backup's one repairs it.
        "zonos-voices/clone-00000002.json": CLONE,
    }
    put(there, mine)
    await prepare(voices_zip, *new)
    start(new[0])
    assert contents(there) == {**SAVED, **mine}


async def test_a_backup_without_voices_restores(old, new, models, tmp_path):
    """As made by a Kotoba from before voices were in it."""
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    assert in_archive(target) == []
    v2 = tmp_path / "v2.zip"
    with zipfile.ZipFile(target) as a, zipfile.ZipFile(v2, "w") as b:
        for name in a.namelist():
            content = a.read(name)
            if name == "manifest.json":
                m = {**json.loads(content), "format_version": 2}
                del m["voices"]
                content = json.dumps(m).encode()
            b.writestr(name, content)
    put(models, {"kokoro-voices/blends.json": [blend(1)]})
    assert (await prepare(v2, *new)).voices == 0
    start(new[0])
    assert len(rows(new[0], "SELECT id FROM documents")) == 2
    assert contents(models) == {"kokoro-voices/blends.json": [blend(1)]}


async def test_damaged_voices_are_left_out(voices_zip, old, models, tmp_path):
    put(models, {
        "kokoro-voices/blends.json": [blend(1), {"id": "x"}, "y"],
        "kitten-voices/blends.json": b"[{",
        "voxcpm-voices/design-0000000a.json": DESIGN,  # no recording
        "voxcpm-voices/design-0000000b.json": DESIGN,
        "voxcpm-voices/design-0000000b.wav": wav()[:-5000],
        "zonos-voices/clone-00000002.json": b"",  # and with it, its slower version
    })
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], audio=False, library=False)
    assert in_archive(target) == [
        "voices/kokoro/blends.json", "voices/voxcpm/design-00000001.json", "voices/voxcpm/design-00000001.wav",
        "voices/zonos/pace-00000004.json"]
    assert json.loads(zipfile.ZipFile(target).read("voices/kokoro/blends.json")) == [blend(1)]
    assert backup.inspect(target).voices == 3


async def test_a_voice_deleted_during_the_backup(voices_zip, old, new, models, tmp_path, monkeypatch):
    real = own_voices._read

    def read(path, limit):
        if path.name == "design-00000001.wav":
            path.unlink(missing_ok=True)
        return real(path, limit)

    monkeypatch.setattr(own_voices, "_read", read)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], audio=False, library=False)
    assert in_archive(target) == [n for n in IN_ARCHIVE if "design" not in n]
    await prepare(target, *new)


CLIP = {"voices/zonos/clone-0000000a.json": CLONE, "voices/zonos/clone-0000000a.wav": wav()}


@pytest.mark.parametrize("add", [
    {"voices/kokoro/af_heart.pt": b"x"},
    {"voices/kokoro/.migrated": b"x"},
    {"voices/zonos/takes/0123456789abcdef.json": CLONE},
    {"voices/zonos/../../../evil": b"x"},
    {"voices/../evil.json": b"x"},
    {"voices/other/blends.json": []},
    {"voices/hf/clone-0000000a.json": CLONE},
    {"voices/zonos/pace-0000000a.wav": wav()},
    {"voices/zonos/clone-0000000A.json": CLONE},
    {"voices/kitten/blends.json": {}},
    {"voices/kitten/blends.json": b"[" * 100_000},
    {"voices/kitten/blends.json": b" " * (own_voices.MAX_JSON_BYTES + 1)},
    {"voices/kitten/blends.json": [blend(1), blend(1)]},
    {"voices/kitten/blends.json": [blend(n) for n in range(own_voices.MAX_VOICES + 1)]},
    {"voices/kitten/blends.json": [{**blend(1), "id": "../x"}]},
    {"voices/kitten/blends.json": [{**blend(1), "name": 3}]},
    {"voices/kitten/blends.json": [blend(1, first="../x")]},
    {"voices/kitten/blends.json": [blend(1, first="af_blend_00000001")]},  # made of itself
    {"voices/kitten/blends.json": [{**blend(1), "components": [{"voice": "a", "weight": float("nan")}] * 2}]},
    {"voices/zonos/clone-0000000a.json": CLONE},
    {"voices/zonos/clone-0000000a.wav": wav()},
    {**CLIP, "voices/zonos/clone-0000000a.json": {**CLONE, "language": "../nl"}},
    {**CLIP, "voices/zonos/clone-0000000a.json": [CLONE]},
    {**CLIP, "voices/zonos/clone-0000000a.wav": b"#!/bin/sh"},
    {**CLIP, "voices/zonos/clone-0000000a.wav": wav(channels=2)},
    {**CLIP, "voices/zonos/clone-0000000a.wav": wav(width=1)},
    {**CLIP, "voices/zonos/clone-0000000a.wav": wav(0.1)},
    {**CLIP, "voices/zonos/clone-0000000a.wav": wav(130, rate=8000)},
    {**CLIP, "voices/zonos/clone-0000000a.wav": wav()[:-5000]},
    {"voices/zonos/pace-0000000a.json": PACE},  # of a voice that isn't there
    {"voices/zonos/pace-0000000a.json": {**PRESET_PACE, "pace": "warp"}},
    {"voices/zonos/pace-0000000a.json": {**PRESET_PACE, "voice": "en-US_pace-0000000a"}},
])
async def test_crafted_voices_are_refused(old, new, models, tmp_path, add):
    await make_library(*old)
    await make_library(*new)
    before = tree(new[1])
    good = tmp_path / "b.zip"
    make_backup(old[0], good, old[1])
    bad = rewrite(good, tmp_path / "bad.zip", add={
        n: c if isinstance(c, bytes) else json.dumps(c).encode() for n, c in add.items()})
    with pytest.raises(backup.BackupError, match="damaged"):
        await prepare(bad, *new)
    assert tree(new[1]) == before
    assert not models.exists()


async def test_crafted_voices_are_otherwise_fine(old, new, models, tmp_path):
    """The archives above are refused for what is wrong with them."""
    await make_library(*old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    good = rewrite(target, tmp_path / "good.zip", add={
        n: c if isinstance(c, bytes) else json.dumps(c).encode()
        for n, c in {**CLIP, "voices/kitten/blends.json": [blend(1)], "voices/zonos/pace-0000000a.json": PRESET_PACE}.items()})
    await prepare(good, *new)


async def test_voices_survive_a_crash_at_every_step(voices_zip, tmp_path, monkeypatch):
    """Every rename of the swap and of putting the voices in place."""
    real = {"rename": os.rename, "replace": os.replace}
    for crash_at in range(1, 30):
        there = use_models(monkeypatch, tmp_path / f"home{crash_at}" / "models")
        data = there.parent / "data"
        await make_library(data, data.parent, docs=("doc-old",))
        put(there, {"kokoro-voices/blends.json": [blend(7)]})
        await prepare(voices_zip, data, data.parent)
        calls = []

        def crashing(fn):
            def move(a, b):
                calls.append(1)
                if len(calls) == crash_at:
                    raise KeyboardInterrupt
                fn(a, b)
            return move

        for name, fn in real.items():
            monkeypatch.setattr(os, name, crashing(fn))
        crashed = False
        try:
            start(data)
        except KeyboardInterrupt:
            crashed = True
        for name, fn in real.items():
            monkeypatch.setattr(os, name, fn)
        start(data)
        assert contents(there) == {**SAVED, "kokoro-voices/blends.json": [blend(7), blend(1)]}
        assert sorted(os.listdir(data)) == ["app.sqlite", "docs"]
        if not crashed:
            break
    else:
        pytest.fail("never got through")
    assert crash_at > 12


async def test_voices_that_dont_fit_are_tried_again(voices_zip, new, tmp_path, monkeypatch):
    there = use_models(monkeypatch, tmp_path / "other" / "models")
    await prepare(voices_zip, *new)

    def full(path, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(own_voices, "_write", full)
        start(new[0])
    assert len(rows(new[0], "SELECT id FROM documents")) == 2
    assert os.listdir(new[0] / backup.PREVIOUS) == ["voices"]
    start(new[0])
    assert contents(there) == SAVED
    assert not (new[0] / backup.PREVIOUS).exists()


@pytest.mark.parametrize("opens", [True, False])
async def test_voices_only_go_in_with_a_library_that_opens(voices_zip, new, tmp_path, monkeypatch, opens):
    from app import main, startup

    there = use_models(monkeypatch, tmp_path / "other" / "models")
    data, home = new
    await make_library(data, home, docs=("doc-old",))
    await prepare(voices_zip, data, home)
    if not opens:
        (data / backup.STAGING / "app.sqlite").write_bytes(b"not a database, " * 100)
    seen = []
    real = startup.EngineManager.start

    async def engines_start(self):
        seen.append(contents(there) if there.exists() else None)
        await real(self)

    monkeypatch.setattr(startup.EngineManager, "start", engines_start)
    monkeypatch.setenv("DATA_DIR", str(data))
    async with main.app.router.lifespan_context(main.app):
        pass
    # In place before anything asks an engine for its voices.
    assert seen == [SAVED if opens else None]
    assert there.exists() is opens
    assert not (data / backup.PREVIOUS / "voices").exists()


def test_where_the_engines_keep_voices(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("HF_HOME", str(tmp_path / "models" / "hf"))
    monkeypatch.delenv("KOKORO_VOICES_DIR", raising=False)
    assert own_voices.folder("kokoro") == tmp_path / "models" / "kokoro-voices"
    monkeypatch.setenv("KOKORO_VOICES_DIR", str(tmp_path / "k"))
    assert own_voices.folder("kokoro") == tmp_path / "k"
    assert own_voices.folder("zonos") == tmp_path / "models" / "zonos-voices"


async def test_backup_while_a_change_is_being_written(old, tmp_path):
    """The app's writer has a transaction open: the copy is made anyway, and
    holds nothing of it."""
    data, home = old
    await make_library(data, home)
    db = await open_db(data / "app.sqlite")
    try:
        async with db.transaction() as tx:
            await tx.execute("DELETE FROM documents WHERE id = 'doc-a'")
            async with asyncio.timeout(10):
                await asyncio.to_thread(backup._snapshot, data / "app.sqlite", tmp_path / "copy.sqlite")
        assert len(await db.execute_fetchall("SELECT id FROM documents")) == 1
    finally:
        await db.close()
    with closing(sqlite3.connect(tmp_path / "copy.sqlite")) as copy:
        assert copy.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2


# -- mixed voices, unreadable books, books stored once (#198, #199, #200) ----


async def test_which_parts_keep_an_older_voice_comes_back(old, new, tmp_path):
    await make_library(*old)
    mix = {"parts": {"c1": ["kokoro", "am_adam"]}, "pending": {}, "loose": [["hash", "kokoro", "am_adam"]]}
    (old[0] / "docs" / "doc-a" / "audio" / "mix.json").write_text(json.dumps(mix))
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    assert "docs/doc-a/audio/mix.json" in names_in(target)
    data, home = new
    await prepare(target, data, home)
    backup.apply_pending_restore(data)
    assert json.loads((data / "docs" / "doc-a" / "audio" / "mix.json").read_text()) == mix
    # Without audio it has nothing to describe.
    make_backup(old[0], target, old[1], audio=False)
    assert "docs/doc-a/audio/mix.json" not in names_in(target)


def names_in(target: Path) -> list[str]:
    return zipfile.ZipFile(target).namelist()


def readable_only_by_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.mark.skipif(readable_only_by_root() or os.name == "nt", reason="needs file permissions that bind")
async def test_an_unreadable_library_book_is_left_out_and_named(old, new, tmp_path, caplog):
    library = await make_library(*old)
    (library / "Asimov" / "Locked.epub").write_bytes(b"locked")
    (library / "Asimov" / "Locked.epub").chmod(0)
    target = tmp_path / "b.zip"
    try:
        assert backup.estimate(old[0], str(old[1]))["library_files"] == 1
        caplog.set_level("WARNING")
        assert make_backup(old[0], target, old[1]) == ["Asimov/Locked.epub"]
    finally:
        (library / "Asimov" / "Locked.epub").chmod(0o644)
    assert "Asimov/Locked.epub" in caplog.text
    manifest = json.loads(zipfile.ZipFile(target).read("manifest.json"))
    assert [f["name"] for f in manifest["library_files"]] == ["Asimov/Fundação.epub"]
    assert manifest["library_unreadable"] == ["Asimov/Locked.epub"]
    data, home = new
    await prepare(target, data, home, home / "Books")
    assert tree(home / "Books") == {"Asimov/Fundação.epub": b"epub-original"}


@pytest.mark.skipif(readable_only_by_root() or os.name == "nt", reason="needs file permissions that bind")
async def test_a_library_book_that_turns_unreadable_during_the_backup(old, tmp_path, monkeypatch):
    library = await make_library(*old)
    book = library / "Asimov" / "Fundação.epub"
    listed = backup._library_files

    def then_locked(folder):
        out = listed(folder)
        book.chmod(0)
        return out

    monkeypatch.setattr(backup, "_library_files", then_locked)
    try:
        assert make_backup(old[0], tmp_path / "b.zip", old[1]) == ["Asimov/Fundação.epub"]
    finally:
        book.chmod(0o644)
    names = names_in(tmp_path / "b.zip")
    assert not any(n.startswith("library/") for n in names)
    assert json.loads(zipfile.ZipFile(tmp_path / "b.zip").read("manifest.json"))["library_files"] == []


@pytest.mark.skipif(readable_only_by_root() or os.name == "nt", reason="needs file permissions that bind")
async def test_a_book_kotoba_cant_read_is_not_called_a_write_error(old, tmp_path):
    await make_library(*old)
    cover = old[0] / "docs" / "doc-b" / "cover.png"
    cover.chmod(0)
    try:
        with pytest.raises(backup.BackupError) as caught:
            make_backup(old[0], tmp_path / "b.zip", old[1])
    finally:
        cover.chmod(0o644)
    assert "Couldn't read" in str(caught.value) and str(cover) in str(caught.value)
    assert "write" not in str(caught.value)
    assert list(tmp_path.glob("b.zip*")) == []


async def same_book(old) -> Path:
    """`make_library`, with doc-a imported from the library book unchanged."""
    library = await make_library(*old)
    (library / "Asimov" / "Fundação.epub").write_bytes(b"src" * 100)
    return library


async def test_a_library_book_is_stored_once(old, new, tmp_path):
    await same_book(old)
    estimate = backup.estimate(old[0], str(old[1]))
    assert (estimate["library_files"], estimate["library_bytes"]) == (1, 0)
    target = tmp_path / "b.zip"
    totals = []
    make_backup(old[0], target, old[1], progress=lambda done, total: totals.append(total))
    names = names_in(target)
    assert not any(n.startswith("library/") for n in names)
    manifest = json.loads(zipfile.ZipFile(target).read("manifest.json"))
    assert manifest["format_version"] == backup.FORMAT_VERSION
    assert manifest["library_files"] == [{"name": "Asimov/Fundação.epub", "entry": "docs/doc-a/source.epub"}]
    assert done_once(totals)

    data, home = new
    info = await prepare(target, data, home, home / "Books")
    assert len(info.library_files) == 1
    backup.apply_pending_restore(data)
    assert tree(home / "Books") == {"Asimov/Fundação.epub": b"src" * 100}
    assert (data / "docs" / "doc-a" / "source.epub").read_bytes() == b"src" * 100


def done_once(totals: list[int]) -> bool:
    """The total stayed the same from start to end."""
    return len(set(totals)) == 1


async def test_a_library_book_changed_since_its_import_is_stored_as_it_is(old, new, tmp_path):
    library = await same_book(old)
    (library / "Asimov" / "Fundação.epub").write_bytes(b"crs" * 100)  # same size, other contents
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    manifest = json.loads(zipfile.ZipFile(target).read("manifest.json"))
    assert manifest["library_files"] == [{"name": "Asimov/Fundação.epub", "entry": "library/0.epub"}]
    data, home = new
    await prepare(target, data, home, home / "Books")
    assert tree(home / "Books") == {"Asimov/Fundação.epub": b"crs" * 100}
    assert (data / backup.STAGING / "docs" / "doc-a" / "source.epub").read_bytes() == b"src" * 100


async def test_a_backup_made_before_books_were_stored_once_restores(old, new, tmp_path):
    """Format 3 stored each library book twice: as its document's source and
    under `library/`."""
    await same_book(old)
    current = tmp_path / "b.zip"
    make_backup(old[0], current, old[1])
    v3 = rewrite(current, tmp_path / "v3.zip", manifest={
        "format_version": 3,
        "library_files": [{"name": "Asimov/Fundação.epub", "entry": "library/0.epub"}],
    }, add={"library/0.epub": b"src" * 100})
    data, home = new
    info = await prepare(v3, data, home, home / "Books")
    assert info.library_files == [{"name": "Asimov/Fundação.epub", "entry": "library/0.epub"}]
    assert backup.apply_pending_restore(data) is True
    assert tree(home / "Books") == {"Asimov/Fundação.epub": b"src" * 100}
    for sql in USER_DATA:
        assert rows(data, sql) == rows(old[0], sql), sql


async def test_an_older_kotoba_is_told_to_update(old, tmp_path):
    await same_book(old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    newer = rewrite(target, tmp_path / "newer.zip", manifest={"format_version": backup.FORMAT_VERSION + 1})
    with pytest.raises(backup.BackupError, match="newer Kotoba"):
        backup.inspect(newer)


async def test_a_book_stored_once_is_cancelled_and_cleaned_up(old, new, tmp_path):
    await same_book(old)
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1])
    data, home = new
    (home / "Books").mkdir()
    cancel = threading.Event()
    sizes = []

    def progress(done, total):
        sizes.append(total)
        if done >= total - 300:  # while the book is copied into the library folder
            cancel.set()

    with pytest.raises(backup.Cancelled):
        await prepare(target, data, home, home / "Books", cancel=cancel, progress=progress)
    assert tree(home / "Books") == {}
    assert os.listdir(data) == []


async def test_a_book_being_translated_does_not_hold_up_a_backup(old, tmp_path):
    """#357: the translation is written every few seconds, for half an hour."""
    data, home = old
    await make_library(data, home)
    doc = data / "docs" / "doc-a"
    learning = [doc / n for n in ("translation-en-2.jsonl", "reference.json", "words.json")]
    for p in learning:
        p.write_text("{}\n")

    calls = iter(range(40))  # not for ever: a file that always grows has no end to copy to

    def translating(_done, _total):
        for p in learning if next(calls, None) is not None else []:
            with p.open("a") as f:
                f.write("{}\n")

    target = tmp_path / "b.zip"
    make_backup(data, target, home, progress=translating)
    assert {f"docs/doc-a/{p.name}" for p in learning} <= set(names_in(target))
