"""Books added in the app go into the library folder (`app/services/library_add.py`)."""

from __future__ import annotations

import asyncio

import pytest

from app.services import documents as documents_service
from app.services import library_add, library_io, library_scan
from app.services.events import GLOBAL_TOPIC
from tests.dbwrite import write
from tests.test_library import _build_epub_bytes, _configure_library, _wait_until_all_ready, fake_extraction  # noqa: F401

pytestmark = pytest.mark.usefixtures("fake_extraction")


async def add(client, name="Postwar.epub", data=None, **params) -> dict:
    r = await client.post("/api/docs", params={"library": "true", **params}, files={"file": (name, data or _build_epub_bytes(), "application/epub+zip")})
    assert r.status_code in (200, 201), r.text
    return r.json()


async def placed(client, *, count=1) -> list[dict]:
    for _ in range(100):
        docs = (await client.get("/api/docs")).json()
        if sum(d["library_book_id"] is not None for d in docs) >= count:
            break
        await asyncio.sleep(0.02)
    return docs


def names(folder) -> list[str]:
    # Without what services/library_files.py keeps there.
    return sorted(p.name for p in folder.iterdir() if p.name not in (".kotoba", ".claude"))


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "Books").mkdir()
    return tmp_path / "Books"


async def test_an_added_book_is_in_the_folder_and_stays_one_book(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    doc = await add(client)
    (made,) = await placed(client)
    assert made["id"] == doc["id"] and made["library_book_id"] == "Postwar.epub"
    assert names(folder) == ["Postwar.epub"] and (folder / "Postwar.epub").read_bytes() == _build_epub_bytes()
    r = (await client.post("/api/library/sync")).json()
    assert (r["imported"], r["skipped"]) == (0, 1)


async def test_nothing_is_overwritten(client, monkeypatch, folder, tmp_path):
    (folder / "postwar.pdf").write_bytes(b"another book")
    (folder / "sub").mkdir()
    await client.put("/api/settings", json={})
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    await write(client.app.state.db, "UPDATE settings SET library_folder_path = ?", (str(folder),))
    await add(client)
    await placed(client)
    assert names(folder) == ["Postwar (2).epub", "postwar.pdf", "sub"]
    assert (folder / "postwar.pdf").read_bytes() == b"another book"


async def test_a_file_that_is_in_the_folder_already_is_not_copied(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    (folder / "sub").mkdir()
    (folder / "sub" / "dl_123.epub").write_bytes(_build_epub_bytes())  # not synced yet
    await add(client)
    (doc,) = await placed(client)
    assert doc["library_book_id"] == "sub/dl_123.epub" and names(folder) == ["sub"]


async def test_adding_the_same_book_again_answers_the_one_there_is(client, monkeypatch, folder, tmp_path):
    first = await add(client)  # no folder yet: kept in Kotoba only
    await _wait_until_all_ready(client)
    await _configure_library(client, monkeypatch, folder, tmp_path)
    assert (await client.get(f"/api/docs/{first['id']}")).json()["library_book_id"] is None and names(folder) == []
    assert (await add(client, reuse="true"))["id"] == first["id"]
    (doc,) = await placed(client)
    assert doc["library_book_id"] == "Postwar.epub"
    assert (await add(client, reuse="true"))["id"] == first["id"]
    await asyncio.sleep(0.1)
    assert names(folder) == ["Postwar.epub"]


async def test_without_library_or_a_folder_or_when_only_opened_nothing_is_put_there(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    await add(client, library="false")
    await add(client, name="Once.epub", once="true")
    await _wait_until_all_ready(client)
    await client.post("/api/library/sync")
    assert names(folder) == []


async def test_a_folder_that_is_away_gets_the_book_later(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    real = library_io.run

    async def away(where, fn, *args, **kw):
        raise library_scan.LibraryUnreachable(where)

    monkeypatch.setattr(library_io, "run", away)
    await add(client)
    await _wait_until_all_ready(client)
    await asyncio.sleep(0.1)
    assert names(folder) == [] and (await client.get("/api/library/status")).json()["reachable"] is False
    monkeypatch.setattr(library_io, "run", real)
    assert (await client.post("/api/library/sync")).json()["imported"] == 0
    (doc,) = await placed(client)
    assert doc["library_book_id"] == "Postwar.epub" and names(folder) == ["Postwar.epub"]


async def test_a_full_disk_leaves_no_half_file(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(library_add.os, "rename", full)
    await add(client)
    (doc,) = await _wait_until_all_ready(client)
    await asyncio.sleep(0.1)
    assert names(folder) == [] and doc["status"] == "ready"
    monkeypatch.undo()


async def test_thrown_out_and_put_back(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    doc = await add(client, name="../../a:b?.epub")
    (made,) = await placed(client)
    assert names(folder) == [made["library_book_id"]] and "/" not in made["library_book_id"]
    await client.delete(f"/api/docs/{doc['id']}")
    assert (await client.post("/api/library/sync")).json()["imported"] == 0
    await client.post(f"/api/docs/{doc['id']}/restore")
    assert len((await client.get("/api/docs")).json()) == 1


async def test_put_back_after_it_was_read_in_while_in_the_trash(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    go_on, real = asyncio.Event(), documents_service.run_extraction

    async def waits(*args, **kwargs):
        await go_on.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(documents_service, "run_extraction", waits)
    doc = await add(client)
    await client.delete(f"/api/docs/{doc['id']}")
    go_on.set()
    for _ in range(200):
        (trashed,) = (await client.get("/api/docs/trash")).json()
        if trashed["status"] == "ready":
            break
        await asyncio.sleep(0.02)
    assert trashed["status"] == "ready"
    await asyncio.sleep(0.1)
    assert names(folder) == []
    await client.post(f"/api/docs/{doc['id']}/restore")
    (made,) = await placed(client)
    assert made["library_book_id"] == "Postwar.epub" and names(folder) == ["Postwar.epub"]


def test_a_file_that_comes_during_the_copy_is_not_overwritten(tmp_path):
    (tmp_path / "doc").mkdir()
    (tmp_path / "Books").mkdir()
    stored = tmp_path / "doc" / "source.epub"
    stored.write_bytes(b"ours")

    def progress():
        (tmp_path / "Books" / "Postwar.epub").write_bytes(b"theirs")

    assert library_add._put(tmp_path / "Books", stored, "Postwar", {"Postwar.epub"}, progress=progress) == "Postwar (2).epub"
    assert (tmp_path / "Books" / "Postwar.epub").read_bytes() == b"theirs" and names(tmp_path / "Books") == ["Postwar (2).epub", "Postwar.epub"]


async def test_an_upload_can_be_moved_to_the_folder_later(client, monkeypatch, folder, tmp_path):
    doc = await add(client, library="false", once="true")
    await _wait_until_all_ready(client)
    url = f"/api/docs/{doc['id']}/to-library"
    assert (await client.post(url)).status_code == 409  # no folder

    await _configure_library(client, monkeypatch, folder, tmp_path)
    r = await client.post(url)
    assert r.status_code == 202 and r.json()["ephemeral"] is False
    (made,) = await placed(client)
    assert made["id"] == doc["id"] and made["library_book_id"] == "Postwar.epub"
    assert (await client.post(url)).status_code == 202  # there already
    await asyncio.sleep(0.1)
    assert names(folder) == ["Postwar.epub"]
    assert (await client.post("/api/docs/doc-nope/to-library")).status_code == 404


async def test_a_move_that_fails_is_said(client, monkeypatch, folder, tmp_path):
    doc = await add(client)  # no folder yet
    await _wait_until_all_ready(client)
    await _configure_library(client, monkeypatch, folder, tmp_path)
    real = library_add.os.rename

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(library_add.os, "rename", full)
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)
    await client.post(f"/api/docs/{doc['id']}/to-library")
    async with asyncio.timeout(5):
        name = ""
        while name != "library.not_placed":
            name, data = await sub.queue.get()
    assert data["doc_id"] == doc["id"] and names(folder) == []
    monkeypatch.setattr(library_add.os, "rename", real)
    await client.post("/api/library/sync")  # and tried again
    await placed(client)
    assert names(folder) == ["Postwar.epub"]


async def test_added_again_after_its_file_and_itself_were_thrown_out(client, monkeypatch, folder, tmp_path):
    """#356: it got the trashed book's path, and the next sync deleted it for good."""
    await _configure_library(client, monkeypatch, folder, tmp_path)
    old = await add(client)
    await placed(client)
    (folder / "Postwar.epub").unlink()
    await client.delete(f"/api/docs/{old['id']}")
    new = await add(client)
    (doc,) = await placed(client)
    assert doc["library_book_id"] == "Postwar (2).epub"
    assert (await client.post("/api/library/sync")).json()["deduplicated"] == 0
    assert [d["id"] for d in (await client.get("/api/docs")).json()] == [new["id"]]
    assert [d["id"] for d in (await client.get("/api/docs/trash")).json()] == [old["id"]]


async def test_a_trashed_book_with_the_same_path_lets_go_of_it(client, monkeypatch, folder, tmp_path):
    """A library that has two books with one path already (#356)."""
    await _configure_library(client, monkeypatch, folder, tmp_path)
    old = await add(client)
    await placed(client)
    await client.delete(f"/api/docs/{old['id']}")
    new = await add(client)
    await placed(client)
    (folder / "Postwar (2).epub").unlink()
    await write(client.app.state.db, "UPDATE documents SET library_book_id = 'Postwar.epub' WHERE id = ?", (new["id"],))
    for _ in range(2):
        r = (await client.post("/api/library/sync")).json()
        assert (r["deduplicated"], r["imported"]) == (0, 0)
    (live,) = (await client.get("/api/docs")).json()
    (trashed,) = (await client.get("/api/docs/trash")).json()
    assert (live["id"], live["library_book_id"]) == (new["id"], "Postwar.epub")
    assert (trashed["id"], trashed["library_book_id"]) == (old["id"], None)


async def test_deleted_for_good_during_the_copy_does_not_come_back(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    real, copied, go_on = library_io.run, asyncio.Event(), asyncio.Event()

    async def slow(where, fn, *args, **kw):
        out = await real(where, fn, *args, **kw)
        if fn is library_add._put:
            copied.set()
            await go_on.wait()
        return out

    monkeypatch.setattr(library_io, "run", slow)
    doc = await add(client)
    await asyncio.wait_for(copied.wait(), 10)
    assert names(folder) == ["Postwar.epub"]
    await client.delete(f"/api/docs/{doc['id']}")
    assert (await client.delete(f"/api/docs/trash/{doc['id']}")).status_code == 200
    go_on.set()
    assert (await client.post("/api/library/sync")).json()["imported"] == 0
    assert names(folder) == [] and (await client.get("/api/docs")).json() == []


async def test_a_file_opened_from_the_folder_is_one_library_book(client, monkeypatch, folder, tmp_path):
    """It was "not in your library", and the next sync added it once more, without its place."""
    await _configure_library(client, monkeypatch, folder, tmp_path)
    (folder / "Postwar.epub").write_bytes(_build_epub_bytes())  # not synced yet
    doc = await add(client, reuse="true", opened="true")
    (made,) = await placed(client)
    assert (made["id"], made["library_book_id"], made["ephemeral"]) == (doc["id"], "Postwar.epub", False)
    assert (await client.post("/api/library/sync")).json()["imported"] == 0
    assert len((await client.get("/api/docs")).json()) == 1 and names(folder) == ["Postwar.epub"]


async def test_an_opened_file_that_comes_into_the_folder_later_keeps_its_place(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    doc = await add(client, name="download.epub", reuse="true", opened="true")
    await _wait_until_all_ready(client)
    await asyncio.sleep(0.1)
    assert (await client.get(f"/api/docs/{doc['id']}")).json()["ephemeral"] is True and names(folder) == []
    (folder / "Postwar.epub").write_bytes(_build_epub_bytes())
    r = (await client.post("/api/library/sync")).json()
    assert (r["imported"], r["moved"]) == (0, 1)
    (made,) = (await client.get("/api/docs")).json()
    assert (made["id"], made["library_book_id"], made["ephemeral"]) == (doc["id"], "Postwar.epub", False)


async def test_opening_a_file_that_was_thrown_out_of_the_library_does_not_add_it(client, monkeypatch, folder, tmp_path):
    await _configure_library(client, monkeypatch, folder, tmp_path)
    first = await add(client)
    await placed(client)
    await client.delete(f"/api/docs/{first['id']}")
    await add(client, reuse="true", opened="true")
    await _wait_until_all_ready(client)
    await client.post("/api/library/sync")
    (doc,) = (await client.get("/api/docs")).json()
    assert doc["ephemeral"] is True and doc["library_book_id"] is None
