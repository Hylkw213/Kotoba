"""Back up and restore (services/backup.py, routers/backup.py)."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import sqlite3
import threading
import zipfile
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from app.db import SCHEMA_VERSION, open_db
from app.services import backup

NOW = "2026-12-19T12:00:00+00:00"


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
        await db.execute(
            "INSERT INTO documents (id, title, filename, status, created_at, position_sentence_id, position_offset_s,"
            " finished, audio_mode, prepared_at, audio_last_used_at, library_book_id)"
            " VALUES (?, ?, 'f.epub', 'ready', ?, 'b1:s2', 1.5, ?, 'full', ?, '2020-01-01', ?)",
            (doc, f"Book {doc}", NOW, n, NOW, "Asimov/Fundação.epub" if n == 0 else None),
        )
        await db.execute(
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, path)"
            " VALUES (?, 'c1', 'kokoro', 'af_heart', 1.0, 'ready', ?)", (doc, str(audio / "c1.opus")))
        await db.execute(
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, path)"
            " VALUES (?, 'gone', 'kokoro', 'af_heart', 1.0, 'ready', ?)", (doc, str(audio / "gone.opus")))
        for job, status, path in (("e1", "done", str(export)), ("e2", "running", None), ("e3", "failed", None)):
            await db.execute(
                "INSERT INTO jobs (id, doc_id, kind, status, result_path, created_at) VALUES (?, ?, 'export', ?, ?, ?)",
                (f"{job}-{doc}", doc, status, path, NOW))
        await db.execute(
            "INSERT INTO bookmarks (id, document_id, sentence_id, quote, context_hash, note, created_at, updated_at)"
            " VALUES (?, ?, 'b1:s1', 'q', 'h', 'my note', ?, ?)", (f"bm-{doc}", doc, NOW, NOW))
        await db.execute(
            "INSERT INTO listening_sessions (id, document_id, device, started_at, ended_at, listened_s)"
            " VALUES (?, ?, 'desktop', ?, ?, 60)", (f"ls-{doc}", doc, NOW, NOW))
    await db.execute("INSERT INTO collections (id, name, created_at) VALUES ('col', 'SF', ?)", (NOW,))
    await db.execute("INSERT INTO collection_items (collection_id, document_id, added_at) VALUES ('col', ?, ?)", (docs[0], NOW))
    await db.execute("UPDATE settings SET library_folder_path = ?, default_speed = 1.25", (str(library),))
    await db.commit()
    await db.close()
    return library


def make_backup(data: Path, target: Path, home: Path, *, audio=True, library=True, **kw) -> None:
    backup.create_backup(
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
    "SELECT * FROM bookmarks ORDER BY id",
    "SELECT * FROM collections",
    "SELECT * FROM collection_items",
    "SELECT * FROM listening_sessions ORDER BY id",
    "SELECT default_speed, default_voice_id, keep_synthesized_audio FROM settings",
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
    # An old backup's audio isn't cleaned up an hour later.
    assert rows(data, "SELECT MIN(audio_last_used_at) FROM documents")[0][0] > "2026"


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


def rewrite(source: Path, dest: Path, *, manifest: dict | None = None, add: dict[str, bytes] | None = None, sql: str | None = None) -> Path:
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(dest, "w") as b:
        for name in a.namelist():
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
    {"sql": "CREATE TRIGGER t AFTER UPDATE ON settings BEGIN DELETE FROM documents; END"},
    {"sql": "PRAGMA user_version = 0"},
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
        assert (await c.post("/api/backup/inspect", json={"path": str(tmp_path / "no.zip")})).status_code == 400

        # Lost after the backup...
        await app.state.db.execute("DELETE FROM documents WHERE id = 'doc-a'")
        await app.state.db.commit()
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


async def test_without_audio_only_the_books_and_the_database_go_in(old, new, tmp_path):
    await make_library(*old)
    doc = old[0] / "docs" / "doc-a"
    (doc / "extract.log").write_text("log")
    (doc / "text.json").write_text(book_text("One.", "Two.", "Three."))
    with closing(sqlite3.connect(old[0] / "app.sqlite")) as db:
        db.execute("UPDATE documents SET position_sentence_id = 'b1:s0'")
        db.commit()
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], audio=False, library=False)
    assert sorted(zipfile.ZipFile(target).namelist()) == [
        "app.sqlite", "docs/doc-a/position.json", "docs/doc-a/source.epub", "docs/doc-b/source.epub", "manifest.json"]

    await prepare(target, *new)
    backup.apply_pending_restore(new[0])
    # Read again at the next start, with the position still known.
    assert rows(new[0], "SELECT status, position_sentence_id FROM documents") == [("uploaded", "b1:s0")] * 2
    # Backing up before that has happened keeps the anchor.
    again = tmp_path / "again.zip"
    make_backup(new[0], again, new[1], audio=False, library=False)
    name = "docs/doc-a/position.json"
    assert zipfile.ZipFile(again).read(name) == zipfile.ZipFile(target).read(name)


async def test_only_books_with_audio_bring_their_text(old, tmp_path):
    await make_library(*old)
    for sub in ("audio", "exports"):
        shutil.rmtree(old[0] / "docs" / "doc-b" / sub)
    (old[0] / "docs" / "doc-a" / "extract.log").write_text("log")
    target = tmp_path / "b.zip"
    make_backup(old[0], target, old[1], library=False)
    names = zipfile.ZipFile(target).namelist()
    assert "docs/doc-a/text.json" in names and "docs/doc-a/images/i1.png" in names
    assert not any(n.endswith("extract.log") for n in names)
    assert [n for n in names if n.startswith("docs/doc-b/")] == ["docs/doc-b/source.epub"]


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


async def test_a_restored_book_is_read_again_and_keeps_its_place(tmp_path, monkeypatch):
    """A real book through backup, restore and the startup repair."""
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
    (tmp_path / "b").mkdir()
    await prepare(target, tmp_path / "b", home)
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
