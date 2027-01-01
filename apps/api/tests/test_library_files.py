"""Collections, details and settings as files in the library folder
(`app/services/library_files.py`, ADR 61): what an edit there does, and what it
can't do."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services import library_files
from app.services.library_files import Shelf, merge_shelves
from tests.dbwrite import write
from tests.test_library import (  # noqa: F401 -- fake_extraction is a fixture
    _build_epub_bytes,
    _configure_library,
    _wait_until_all_ready,
    fake_extraction,
)
from tests.test_library_tidy import library, quick  # noqa: F401 -- fixtures

X, Y, Z = "x -- 97b25a.epub", "Archive/y.epub", "z.epub"


def merged(app, seen, file) -> list[tuple[str | None, str, str]]:
    """Shelves as (id, name, one letter per book)."""
    def shelves(rows):
        return [Shelf(i, n, list(b)) for i, n, b in rows]

    wanted = merge_shelves(shelves(app), shelves(seen), [Shelf(None, n, list(b)) for n, b in file])
    return [(s.id, s.name, "".join(s.books)) for s in wanted]


A, B = ("1", "A", "xy"), ("2", "B", "z")


@pytest.mark.parametrize(
    ("app", "seen", "file", "expected"),
    [
        # Nothing changed in the file: the app's side stays as it is.
        ([("1", "A", "xyz")], [A], [("A", "xy")], [("1", "A", "xyz")]),
        ([], [A], [("A", "xy")], []),
        # A new one, a book more, a book less, another order.
        ([A], [A], [("A", "xy"), ("N", "x")], [A, (None, "N", "x")]),
        ([A], [A], [("A", "xyz")], [("1", "A", "xyz")]),
        ([A], [A], [("A", "y")], [("1", "A", "y")]),
        ([A], [A], [("A", "yx")], [("1", "A", "yx")]),
        ([A, B], [A, B], [("B", "z"), ("A", "xy")], [B, A]),
        # Both sides changed it.
        ([("1", "A", "xyq")], [A], [("A", "yz")], [("1", "A", "yzq")]),
        ([("1", "Mine", "xy")], [A], [("A", "xyz")], [("1", "Mine", "xyz")]),
        # Deleted in the file, unless the app put a book in it since.
        ([A, B], [A, B], [("B", "z")], [B]),
        ([("1", "A", "xyq")], [A], [], [("1", "A", "q")]),
        # Deleted in the app, but a book was added to it in the file.
        ([], [A], [("A", "xyz")], [(None, "A", "z")]),
        # Renamed: the same collection.
        ([A], [A], [("New", "xy")], [("1", "New", "xy")]),
        ([A], [A], [("a", "x")], [("1", "a", "x")]),
        ([A, ("2", "New", "z")], [A], [("new", "xy")], [A, ("2", "New", "z")]),
        # No file seen before (another computer's folder): added together.
        ([A], [], [("a", "z"), ("N", "x")], [("1", "A", "zxy"), (None, "N", "x")]),
    ],
)
def test_merge(app, seen, file, expected):
    assert merged(app, seen, file) == expected
    # Stopped before the files were written: doing it again changes nothing.
    again = [(i or "new", n, b) for i, n, b in expected]
    if all(i for i, _n, _b in expected):
        assert merged(again, seen, file) == expected


# ---- through the api ----------------------------------------------------------


@pytest.fixture(autouse=True)
def by_hand(monkeypatch):
    """The tests take the turns."""
    async def nothing(_self) -> None:
        pass

    monkeypatch.setattr(library_files.LibraryFiles, "run", nothing)


class Folder:
    def __init__(self, client, root: Path) -> None:
        self.client, self.root = client, root

    async def turn(self) -> None:
        await self.client.app.state.library_files.turn()

    def read(self, name: str):
        return json.loads((self.root / ".kotoba" / f"{name}.json").read_text())

    def problems(self) -> list[str]:
        return [p["problem"] for p in self.read("status")["problems"]]

    async def edit(self, name: str, value) -> None:
        text = value if isinstance(value, str) else json.dumps({name: value})
        (self.root / ".kotoba" / f"{name}.json").write_text(text)
        await self.turn()

    async def collections(self) -> dict[str, list[str]]:
        books = {d["id"]: d["library_book_id"] or d["title"] for d in (await self.client.get("/api/docs")).json()}
        return {
            c["name"]: [books[b] for b in c["document_ids"]]
            for c in (await self.client.get("/api/collections")).json()
        }

    async def ids(self) -> dict[str, str]:
        return {d["library_book_id"]: d["id"] for d in (await self.client.get("/api/docs")).json()}


@pytest.fixture
async def folder(client, monkeypatch, library, tmp_path, fake_extraction, quick) -> Folder:  # noqa: F811
    await _configure_library(client, monkeypatch, library, tmp_path)
    await client.post("/api/library/sync")
    await _wait_until_all_ready(client)
    return Folder(client, library)


@pytest.fixture
async def on(folder) -> Folder:
    await folder.client.put("/api/settings", json={"library_files": True})
    await folder.turn()
    return folder


async def test_off_writes_nothing_and_on_writes_it_all(folder):
    assert (await folder.client.get("/api/settings")).json()["library_files"] is True  # the default
    await folder.client.put("/api/settings", json={"library_files": False})
    await folder.turn()
    assert not (folder.root / ".kotoba").exists()
    await folder.client.put("/api/settings", json={"library_files": True})
    await folder.turn()
    assert folder.read("collections") == {"collections": {}}
    assert set(folder.read("books")["books"]) == {X, Y, Z}
    assert "default_speed" in folder.read("settings")["settings"]
    assert folder.read("status")["problems"] == []
    skill = folder.root / ".claude/skills/kotoba-library/SKILL.md"
    assert skill.read_text().startswith("---\nname: kotoba-library\n")
    # None of it is a book.
    assert (await folder.client.post("/api/library/sync")).json()["total"] == 3
    await folder.client.put("/api/settings", json={"library_files": False})
    await folder.turn()
    assert folder.read("status")["on"] is False


async def test_collections_go_both_ways(on):
    await on.edit("collections", {"History": [Y, X], "Empty": []})
    assert await on.collections() == {"History": [Y, X], "Empty": []}
    assert on.read("previous/collections") == {"collections": {}}
    cid = (await on.client.get("/api/collections")).json()[0]["id"]
    await on.client.put(f"/api/collections/{cid}/items/{(await on.ids())[Z]}")
    await on.turn()
    assert on.read("collections")["collections"]["History"] == [Y, X, Z]
    await on.edit("collections", {"Past": [Y, X, Z]})
    assert [(c["id"], c["name"]) for c in (await on.client.get("/api/collections")).json()] == [(cid, "Past")]


async def test_nothing_is_written_when_nothing_changed(on):
    files = [on.root / ".kotoba" / f"{n}.json" for n in ("collections", "books", "settings", "status")]
    before = [f.stat().st_mtime_ns for f in files]
    on.client.app.state.library_files.wake()
    await on.turn()
    await on.turn()
    assert [f.stat().st_mtime_ns for f in files] == before


async def test_a_mistake_changes_nothing_and_stays_to_be_corrected(on):
    await on.edit("collections", {"A": [X]})
    for bad in (
        "{", "[]", '{"collections": []}', '{"collections": {"A": "x"}}', '{"collections": {"A": [], "a": []}}',
        '{"collections": {"A": [], "A": []}}', '{"collections": {" ": []}}', '{"collections": {"\\ud800": []}}',
        '{"collections": {"B": ["nope.epub"]}}', "[" * 100000,
    ):
        await on.edit("collections", bad)
        assert len(on.problems()) == 1, bad
        assert (on.root / ".kotoba/collections.json").read_text() == bad
        assert await on.collections() == {"A": [X]}
    status = (await on.client.get("/api/library/files")).json()
    assert status["problems"][0]["file"] == ".kotoba/collections.json"
    # The other files still count, and the corrected one does again.
    await on.edit("books", {Z: {"author": "Me"}})
    assert on.read("books")["books"][Z]["author"] == "Me"
    await on.edit("collections", {"A": [X], "B": [Z]})
    assert on.problems() == []
    assert await on.collections() == {"A": [X], "B": [Z]}


async def test_a_file_that_is_gone_is_written_again(on):
    await on.edit("collections", {"A": [X]})
    (on.root / ".kotoba/collections.json").unlink()
    await on.turn()
    assert on.read("collections") == {"collections": {"A": [X]}}


async def test_details_and_settings(on):
    await on.edit("books", {X: {"title": "Postwar", "author": "Tony Judt", "series": "S", "series_index": 2}})
    doc = next(d for d in (await on.client.get("/api/docs")).json() if d["library_book_id"] == X)
    assert (doc["title"], doc["author"], doc["series"], doc["series_index"]) == ("Postwar", "Tony Judt", "S", 2)
    assert set(on.read("books")["books"]) == {X, Y, Z}
    await on.edit("settings", {"default_speed": 1.3})
    assert (await on.client.get("/api/settings")).json()["default_speed"] == 1.3
    for name, bad in (
        ("books", {X: {"title": " "}}), ("books", {X: {"language": "ja"}}), ("books", {X: {"series_index": "two"}}),
        ("books", {X: 1}), ("settings", {"default_speed": 99}), ("settings", {"library_folder_path": "/"}),
        ("settings", {"default_speed": None}), ("settings", {"default_engine_id": "nope"}),
    ):
        await on.edit(name, bad)
        assert len(on.problems()) == 1, bad
        (on.root / ".kotoba" / f"{name}.json").unlink()
        await on.turn()
        assert on.problems() == []
    assert (await on.client.get("/api/settings")).json()["default_speed"] == 1.3


async def test_a_book_put_in_with_the_edit_is_read_in_first(on):
    (on.root / "new.epub").write_bytes(_build_epub_bytes() + b"new")
    await on.edit("collections", {"A": ["new.epub", X]})
    assert on.problems() == []
    assert await on.collections() == {"A": ["new.epub", X]}


async def test_books_that_moved_are_found_by_either_name(on):
    await on.edit("collections", {"A": [X]})
    (on.root / "Moved").mkdir()
    os.rename(on.root / Z, on.root / "Moved/z.epub")
    await on.edit("collections", {"A": [X, "Moved/z.epub"]})
    assert await on.collections() == {"A": [X, "Moved/z.epub"]}
    # Written before the move, read after it.
    os.rename(on.root / Y, on.root / "Moved/y.epub")
    await on.client.post("/api/library/sync")
    await on.edit("collections", {"A": [Y]})
    assert on.read("collections") == {"collections": {"A": ["Moved/y.epub"]}}


async def test_books_the_files_dont_show_stay_in_their_collections(on):
    await on.edit("collections", {"A": [X, Y], "B": [Z]})
    ids = await on.ids()
    await write(on.client.app.state.db, "UPDATE documents SET library_book_id = NULL WHERE id = ?", (ids[Y],))
    await on.client.delete(f"/api/docs/{ids[Z]}")
    await on.turn()
    assert on.read("collections") == {"collections": {"A": [X], "B": []}}
    await on.edit("collections", {"B": [X]})
    assert {n: len(b) for n, b in (await on.collections()).items()} == {"A": 1, "B": 1}
    await on.client.post(f"/api/docs/{ids[Z]}/restore")
    assert len((await on.collections())["B"]) == 2


async def test_another_computers_folder_brings_its_collections(on):
    await on.edit("collections", {"A": [X], "B": [Y, "z.epub"]})
    db = on.client.app.state.db
    await write(db, "DELETE FROM library_files")
    await write(db, "DELETE FROM collections")
    files = on.read("collections")["collections"]
    await on.edit("collections", {**files, "C": ["gone.epub", Z]})
    assert on.problems() == []
    assert await on.collections() == {"A": [X], "B": [Y, Z], "C": [Z]}


async def test_a_restored_library_wins_from_the_files(on):
    await on.edit("collections", {"A": [X]})
    await on.client.app.state.library_files.library_was_restored()
    on.client.app.state.library_files.wake()
    await on.edit("collections", {"Oops": [X, Y]})
    assert await on.collections() == {"A": [X]}
    assert on.read("collections") == {"collections": {"A": [X]}}
    assert on.read("previous/collections") == {"collections": {"Oops": [X, Y]}}


async def test_an_edit_made_during_a_turn_is_kept(on, monkeypatch):
    path = on.root / ".kotoba/collections.json"
    write_if_unchanged = library_files._write_if_unchanged

    def saved_just_now(root, name, was, data):
        monkeypatch.setattr(library_files, "_write_if_unchanged", write_if_unchanged)
        path.write_text(json.dumps({"collections": {"A": [X], "B": [Y]}}))
        return write_if_unchanged(root, name, was, data)

    monkeypatch.setattr(library_files, "_write_if_unchanged", saved_just_now)
    await on.edit("collections", {"A": [X]})
    await on.turn()
    assert await on.collections() == {"A": [X], "B": [Y]}


@pytest.mark.parametrize("linked", [".kotoba", ".kotoba/previous", ".claude", ".claude/skills", ".kotoba/skill"])
async def test_links_out_of_the_folder_are_not_followed(folder, tmp_path, linked):
    outside = tmp_path / "outside"
    outside.mkdir()
    (folder.root / linked).parent.mkdir(exist_ok=True)
    os.symlink(outside, folder.root / linked)
    await folder.client.put("/api/settings", json={"library_files": True})
    for _ in range(2):
        try:
            await folder.turn()
            await folder.edit("collections", {"A": [X]}) if linked != ".kotoba" else None
        except library_files.BadFile:
            pass
    assert list(outside.iterdir()) == []


async def test_a_linked_file_is_refused(on, tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text('{"collections": {"Secret": []}}')
    path = on.root / ".kotoba/collections.json"
    path.unlink()
    os.symlink(secret, path)
    await on.turn()
    assert len(on.problems()) == 1
    assert await on.collections() == {}
    assert secret.read_text() == '{"collections": {"Secret": []}}'


async def test_a_skill_link_the_user_deleted_stays_away(on):
    link = on.root / ".claude/skills/kotoba-library"
    link.unlink()
    await on.edit("collections", {"A": []})
    assert not os.path.lexists(link)
