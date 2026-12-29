"""A folder for each collection (`app/services/library_folders.py`, ADR 52), on
real folders: which folder a book goes in, and that everything can go back."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from app.services.library_folders import folder_name, make_plan
from tests.dbwrite import write
from tests.test_library import (  # noqa: F401 -- fake_extraction is a fixture
    _build_epub_bytes,
    _configure_library,
    _wait_until_all_ready,
    fake_extraction,
)
from tests.test_library_tidy import book, files_in, library, quick, touch  # noqa: F401 -- fixtures


def plan(root: Path, books, collections=(), ignored=(), undo=False):
    wanted = [(name, {f"doc-{p}" for p in paths}) for name, paths in collections]
    return make_plan(root, books, wanted, set(ignored), undo=undo, progress=lambda: None)


def moves(*args, **kw) -> dict[str, str]:
    return dict(f for m in plan(*args, **kw).moves for f in m.files)


@pytest.mark.parametrize(
    ("name", "folder"),
    [("Sci-fi: new", "Sci-fi - new"), ("???", "Collection"), (".x", "x"), ("~$x", "x"), ("a.sdr", "a.sdr_"), ("AC/DC", "AC-DC")],
)
def test_folder_name(name, folder):
    assert folder_name(name) == folder


def test_the_highest_collection_wins_and_other_books_stay(tmp_path):
    touch(tmp_path, "a.epub", "b.epub", "Archive/c.epub")
    books = [book("a.epub"), book("b.epub"), book("Archive/c.epub")]
    history, war = ("History", ["a.epub", "b.epub"]), ("War", ["a.epub"])
    assert moves(tmp_path, books, [history, war]) == {"a.epub": "History/a.epub", "b.epub": "History/b.epub"}
    assert moves(tmp_path, books, [war, history]) == {"a.epub": "War/a.epub", "b.epub": "History/b.epub"}


def test_all_of_a_books_files_go_and_any_kind_of_book(tmp_path):
    touch(tmp_path, "x.epub", "x.mobi", "x.sdr/metadata.epub.lua", "n.md", "p.pdf")
    books = [book("x.epub"), book("x.mobi"), book("n.md"), book("p.pdf")]
    # Only the .mobi is in the collection: it's the same book.
    assert moves(tmp_path, books, [("C", ["x.mobi", "n.md", "p.pdf"])]) == {
        "x.epub": "C/x.epub", "x.mobi": "C/x.mobi", "x.sdr": "C/x.sdr", "n.md": "C/n.md", "p.pdf": "C/p.pdf",
    }


def test_an_existing_folder_is_used_whatever_its_case(tmp_path):
    touch(tmp_path, "a.epub", "history/b.epub", "history/Rome/c.epub")
    books = [book("a.epub"), book("history/b.epub"), book("history/Rome/c.epub")]
    assert moves(tmp_path, books, [("History", [b.path for b in books])]) == {"a.epub": "history/a.epub"}


def test_a_taken_name_gets_a_number_and_loses_it_again(tmp_path):
    touch(tmp_path, "a.epub", "C/a.epub", "D/a (2).epub")
    assert moves(tmp_path, [book("a.epub")], [("C", ["a.epub"])]) == {"a.epub": "C/a (2).epub"}
    numbered = book("D/a (2).epub", placed_folder="D", home_path="Old/a")
    assert moves(tmp_path, [numbered]) == {"D/a (2).epub": "Old/a.epub"}


def test_a_folder_called_like_a_file_is_in_the_way_too(tmp_path):
    touch(tmp_path, "C/a.epub", "a.epub/b.epub")
    placed = book("C/a.epub", placed_folder="C", home_path="a")
    assert moves(tmp_path, [placed]) == {"C/a.epub": "a (2).epub"}


def test_a_book_out_of_its_collections_goes_home_unless_the_user_moved_it(tmp_path):
    touch(tmp_path, "C/a.epub", "Mine/b.epub")
    a = book("C/a.epub", placed_folder="C", home_path="Archive/a")
    b = book("Mine/b.epub", placed_folder="C", home_path="b")
    assert moves(tmp_path, [a, b]) == {"C/a.epub": "Archive/a.epub"}
    # Taken out of C by hand: C doesn't take it back, another collection may.
    assert moves(tmp_path, [b], [("C", [b.path])]) == {}
    (move,) = plan(tmp_path, [b], [("D", [b.path])]).moves
    assert (move.to_path, move.home_path) == ("D/b.epub", "Mine/b")


def test_what_is_left_alone(tmp_path):
    touch(tmp_path, "a.epub", "b.epub", "c.epub", "d.epub", "F")
    touch(tmp_path, "metadata.db", "J/T/h.epub", "J/T/metadata.opf")
    os.symlink(tmp_path / "d.epub", tmp_path / "link.epub")
    books = [
        book("a.epub", ready=False), book("b.epub", trashed=True), book("c.epub"),
        book("J/T/h.epub"), book("link.epub"), book("gone.epub"), book("d.epub"),
    ]
    collections = [("F", ["d.epub"]), ("C", [b.path for b in books if b.path != "d.epub"])]
    result = plan(tmp_path, books, collections, ignored=["c.epub"])
    assert result.moves == []  # "F" is a file: no folder can have that name
    assert (result.pending, result.calibre) == (1, 1)


# ---- through the api ----------------------------------------------------------


async def _start(client, monkeypatch, library, tmp_path) -> dict[str, str]:  # noqa: F811
    await _configure_library(client, monkeypatch, library, tmp_path)
    await client.post("/api/library/sync")
    await _wait_until_all_ready(client)
    return {Path(d["library_book_id"]).name[0]: d["id"] for d in (await client.get("/api/docs")).json()}


async def _collection(client, name: str, *docs: str) -> str:
    cid = (await client.post("/api/collections", json={"name": name})).json()["id"]
    for doc in docs:
        await client.put(f"/api/collections/{cid}/items/{doc}")
    return cid


async def _until(root: Path, *paths: str) -> None:
    for _ in range(150):
        if all((root / p).exists() for p in paths):
            await asyncio.sleep(0.05)  # its row
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{paths} not in {sorted(files_in(root))}")


async def test_off_until_agreed_then_it_follows_the_collections_and_undo_restores_it_all(
    client, monkeypatch, library, tmp_path, fake_extraction, quick  # noqa: F811
):
    before = files_in(library)
    doc = await _start(client, monkeypatch, library, tmp_path)
    history = await _collection(client, "History", doc["x"], doc["y"])
    war = await _collection(client, "War", doc["x"])
    await client.post("/api/library/sync")
    assert (await client.get("/api/settings")).json()["collection_folders"] is False
    assert files_in(library) == before

    await client.put("/api/settings", json={"collection_folders": True})
    await client.post("/api/library/sync")
    assert files_in(library) == before
    preview = (await client.get("/api/library/collection-folders")).json()
    assert (preview["enabled"], preview["confirmed"], len(preview["moves"])) == (True, False, 2)

    assert (await client.post("/api/library/collection-folders")).json() == {"moved": 2, "failed": 0}
    assert set(files_in(library)) == {
        "History/x -- 97b25a.epub", "History/x -- 97b25a.sdr/metadata.epub.lua", "History/y.epub", "z.epub", "metadata.db",
    }
    r = (await client.post("/api/library/sync")).json()
    assert (r["imported"], r["moved"], r["skipped"]) == (0, 0, 3)  # the same books

    # Another order, another name, a book taken out: the files follow.
    await client.put("/api/collections/order", json={"ids": [war, history]})
    await _until(library, "War/x -- 97b25a.sdr", "War/x -- 97b25a.epub")
    await client.patch(f"/api/collections/{war}", json={"name": "Wars"})
    await _until(library, "Wars/x -- 97b25a.epub")
    assert not (library / "War").exists()
    await client.delete(f"/api/collections/{history}/items/{doc['y']}")
    await _until(library, "Archive/y.epub")
    assert not (library / "History").exists()

    preview = (await client.get("/api/library/collection-folders")).json()
    assert preview["moves"] == [] and preview["undoable"] == 1
    assert (await client.post("/api/library/collection-folders/undo")).json() == {"moved": 1, "failed": 0}
    assert files_in(library) == before
    assert (await client.get("/api/settings")).json()["collection_folders"] is False
    await client.post("/api/library/sync")
    assert files_in(library) == before


@pytest.mark.parametrize("first", ["names", "folders"])
async def test_with_tidy_names_each_can_be_undone_on_its_own(
    client, monkeypatch, library, tmp_path, fake_extraction, quick, first  # noqa: F811
):
    before = files_in(library)
    doc = await _start(client, monkeypatch, library, tmp_path)
    await write(client.app.state.db, "UPDATE documents SET title = 'Postwar' WHERE library_book_id LIKE 'x%'")
    await write(client.app.state.db, "UPDATE documents SET title = 'z' WHERE library_book_id NOT LIKE 'x%'")
    await write(client.app.state.db, "DELETE FROM library_moves")
    await _collection(client, "History", doc["x"])
    for path in ["tidy", "collection-folders"] if first == "names" else ["collection-folders", "tidy"]:
        assert (await client.post(f"/api/library/{path}")).json()["failed"] == 0
    assert {"History/Postwar.epub", "History/Postwar.sdr/metadata.epub.lua"} <= set(files_in(library))

    if first == "names":
        assert (await client.post("/api/library/tidy/undo")).json()["failed"] == 0
        assert "History/x -- 97b25a.epub" in files_in(library)
        await client.post("/api/library/collection-folders/undo")
    else:
        assert (await client.post("/api/library/collection-folders/undo")).json()["failed"] == 0
        assert "Postwar.epub" in files_in(library)
        assert (await client.post("/api/library/tidy/undo")).json()["failed"] == 0
    assert files_in(library) == before


async def test_a_book_the_user_moves_out_stays_out(
    client, monkeypatch, library, tmp_path, fake_extraction, quick  # noqa: F811
):
    doc = await _start(client, monkeypatch, library, tmp_path)
    await _collection(client, "C", doc["z"])
    await client.post("/api/library/collection-folders")
    os.rename(library / "C/z.epub", library / "z.epub")
    assert (await client.post("/api/library/sync")).json()["moved"] == 1
    await client.post("/api/library/sync")
    assert (library / "z.epub").exists()
    # Undone, that is forgotten: agreed to again, it goes in again.
    await client.post("/api/library/collection-folders/undo")
    assert len((await client.get("/api/library/collection-folders")).json()["moves"]) == 1


async def test_without_a_library_folder_it_is_a_400(client):
    assert (await client.get("/api/library/collection-folders")).status_code == 400
