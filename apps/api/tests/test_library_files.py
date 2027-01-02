"""Collections, details and settings as files in the library folder
(`app/services/library_files.py`, ADR 61): what an edit there does, and what it
can't do."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import library_files, library_io, library_scan, library_sync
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


run_by_itself = library_files.LibraryFiles.run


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


# ---- both sides at once --------------------------------------------------------


def test_what_one_side_changed_stays_whatever_the_other_did():
    """Random edits on both sides, against what each of them asked for."""
    rand = random.Random(400)

    def some_books() -> list[str]:
        return rand.sample("uvwxyz", rand.randrange(5))

    def edited(shelves: list[Shelf], in_app: bool) -> list[Shelf]:
        out = [Shelf(s.id, s.name, list(s.books)) for s in shelves]
        for _ in range(rand.randrange(4)):
            what, shelf = rand.randrange(6), rand.choice(out) if out else None
            if what == 0:
                rand.shuffle(out)
            elif what == 1:
                name = rand.choice("ABCDEFG")
                if all(s.name != name for s in out):
                    out.insert(rand.randrange(len(out) + 1), Shelf(f"new {name}" if in_app else None, name, some_books()))
            elif shelf is None:
                continue
            elif what == 2:
                out.remove(shelf)
            elif what == 3:
                rand.shuffle(shelf.books)
            elif what == 4:
                shelf.books = [b for b in shelf.books if rand.random() < 0.6]
            else:
                shelf.books += [b for b in "uvwxyz" if b not in shelf.books and rand.random() < 0.3]
        return out if in_app else [Shelf(None, s.name, s.books) for s in out]

    def says(shelves: list[Shelf]) -> list[tuple[str, list[str]]]:
        return [(s.name, s.books) for s in shelves]

    for _ in range(5000):
        seen = [Shelf(i, "ABCDE"[int(i)], some_books()) for i in rand.sample("01234", rand.randrange(4))]
        app, file = edited(seen, True), edited(seen, False)
        case = (app, seen, file)
        wanted = merge_shelves(*case)
        assert says(merge_shelves(seen, seen, file)) == says(file), case
        assert merge_shelves(app, seen, [Shelf(None, s.name, s.books) for s in seen]) == app, case
        made = [Shelf(s.id or f"made {s.name}", s.name, s.books) for s in wanted]
        assert says(merge_shelves(made, seen, file)) == says(wanted), case  # stopped halfway
        by_name = [{s.name: s for s in side} for side in (app, seen, file, wanted)]
        for name in set.intersection(*(set(side) for side in by_name)):
            a, was, f, got = (side[name] for side in by_name)
            if a.id != was.id:
                continue
            added, removed = set(f.books) - set(was.books), set(was.books) - set(f.books)
            assert set(got.books) == (set(a.books) | added) - removed, case
            if [b for b in f.books if b in was.books] == [b for b in was.books if b in f.books]:
                kept = [b for b in a.books if b in was.books and b in f.books]
                assert [b for b in got.books if b in kept] == kept, case  # the app's order


async def test_a_collection_of_only_uploads_is_renamed(on):
    await on.edit("collections", {"Papers": [Z]})
    await write(on.client.app.state.db, "UPDATE documents SET library_book_id = NULL WHERE library_book_id = ?", (Z,))
    await on.turn()
    await on.edit("collections", {"Articles": []})
    assert {name: len(books) for name, books in (await on.collections()).items()} == {"Articles": 1}


async def test_stopped_before_it_was_remembered(on, monkeypatch):
    """The app's own change, in the file but not in `seen`, is no edit."""
    await on.edit("collections", {"A": [X, Y]})
    client = on.client
    first = (await client.get("/api/collections")).json()[0]["id"]
    await client.patch(f"/api/collections/{first}", json={"name": "B"})
    second = (await client.post("/api/collections", json={"name": "A"})).json()["id"]
    await client.put(f"/api/collections/{second}/items/{(await on.ids())[Z]}")
    files = client.app.state.library_files

    async def killed(_seen) -> None:
        raise RuntimeError

    with monkeypatch.context() as m, pytest.raises(RuntimeError):
        m.setattr(files, "_save_seen", killed)
        await on.turn()
    files.wake()
    await on.turn()
    assert await on.collections() == {"B": [X, Y], "A": [Z]}


# ---- folders and files that are not as they should be -----------------------------


@pytest.mark.parametrize("claude", ["a file", "a link"])
async def test_without_a_place_for_the_skill_the_rest_works(folder, tmp_path, claude):
    """Each turn took the folder for a new one then, and brought back what was
    deleted in the app."""
    if claude == "a file":
        (folder.root / ".claude").write_text("mine")
    else:
        (tmp_path / "dotfiles").mkdir()
        os.symlink(tmp_path / "dotfiles", folder.root / ".claude")
    await folder.turn()
    cid = (await folder.client.post("/api/collections", json={"name": "A"})).json()["id"]
    await folder.turn()
    await folder.client.delete(f"/api/collections/{cid}")
    await folder.turn()
    assert await folder.collections() == {}
    assert folder.read("collections") == {"collections": {}}
    assert folder.problems() == []


async def test_a_file_that_cant_be_written_doesnt_hold_up_the_others(on, monkeypatch):
    """Windows, with the file open in another program."""
    replace = os.replace

    def in_use(src, dst, **kwargs):
        if Path(dst).name == "books.json" and Path(src).name.startswith(".books.json"):
            raise PermissionError(13, "in use")
        replace(src, dst, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", in_use)
        await on.client.patch(f"/api/docs/{(await on.ids())[X]}/details", json={"title": "New"})
        await on.edit("collections", {"A": [Y]})
        cid = (await on.client.get("/api/collections")).json()[0]["id"]
        await on.client.delete(f"/api/collections/{cid}")
        await on.turn()
        assert await on.collections() == {}
        assert [p["file"] for p in on.read("status")["problems"]] == [".kotoba/books.json"]
    await on.turn()
    assert on.read("books")["books"][X]["title"] == "New"
    assert on.problems() == []


async def test_a_share_that_isnt_mounted_is_left_alone(on):
    away = on.root.with_name("away")
    on.root.rename(away)
    on.root.mkdir()
    await on.client.post("/api/collections", json={"name": "Made meanwhile"})
    await on.turn()
    assert list(on.root.iterdir()) == []
    on.root.rmdir()
    away.rename(on.root)
    await on.turn()
    assert await on.collections() == {"Made meanwhile": []}
    assert on.read("collections") == {"collections": {"Made meanwhile": []}}


async def test_a_drive_without_file_rights(folder, monkeypatch):
    def refused(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", refused)
    await folder.turn()
    assert set(folder.read("books")["books"]) == {X, Y, Z}


async def test_a_write_that_got_there_after_all_is_no_edit(on, monkeypatch):
    """The share stopped answering while the file was written."""
    answers = threading.Event()
    put = library_files._put

    def slow(*args):
        answers.wait(10)
        return put(*args)

    collection = (await on.client.post("/api/collections", json={"name": "A"})).json()["id"]
    with monkeypatch.context() as m:
        m.setattr(library_files, "_put", slow)
        m.setattr(library_io, "STALL_TIMEOUT_S", 0.1)
        with pytest.raises(library_scan.LibraryUnreachable):
            await on.turn()
        await on.client.delete(f"/api/collections/{collection}")
        answers.set()
        await _until(lambda: on.read("collections") == {"collections": {"A": []}})
    await on.turn()
    assert await on.collections() == {}
    assert on.read("collections") == {"collections": {}}


@pytest.mark.parametrize("kind", ["folder", "pipe", "unreadable"])
async def test_something_else_by_that_name(on, kind):
    path = on.root / ".kotoba/books.json"
    path.unlink()
    if kind == "folder":
        path.mkdir()
    elif kind == "pipe":
        os.mkfifo(path)
    else:
        path.touch(0o000)
    await on.edit("collections", {"A": [X]})
    assert await on.collections() == {"A": [X]}
    assert len(on.problems()) == 1
    path.rmdir() if kind == "folder" else path.unlink()
    await on.turn()
    assert on.problems() == []


@pytest.mark.skipif(sys.platform != "linux", reason="the open folder can only be looked at on Linux")
def test_a_link_put_there_while_writing_is_not_followed(tmp_path, monkeypatch):
    root, outside = tmp_path / "books", tmp_path / "outside"
    previous = root / ".kotoba/previous"
    previous.mkdir(parents=True)
    outside.mkdir()
    mkstemp = tempfile.mkstemp

    def swapped(**kwargs):
        previous.rename(root / ".kotoba/was")
        os.symlink(outside, previous)
        return mkstemp(**kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", swapped)
    library_files._write(root, "settings.json", b"{}", ".kotoba", "previous")
    assert list(outside.iterdir()) == []


async def test_windows_checks_the_path_instead(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(library_files, "sys", SimpleNamespace(platform="win32"))
    await folder.turn()
    await folder.edit("collections", {"A": [X]})
    assert await folder.collections() == {"A": [X]}
    shutil.rmtree(folder.root / ".kotoba/previous")
    (tmp_path / "outside").mkdir()
    os.symlink(tmp_path / "outside", folder.root / ".kotoba/previous")
    await folder.edit("collections", {"A": [Y]})
    assert len(folder.problems()) == 1
    assert list((tmp_path / "outside").iterdir()) == []


async def test_half_a_character_in_a_name_is_reported(on):
    await on.edit("collections", '{"collections": {"A": ["\\ud800.epub"]}}')
    assert len(on.problems()) == 1
    assert (await on.client.get("/api/library/files")).status_code == 200
    await on.edit("settings", '{"settings": {"\\ud800": 1}}')
    assert len(on.problems()) == 2


async def test_the_skill_is_put_back_but_not_over_the_users_own(on, monkeypatch):
    shutil.rmtree(on.root / ".kotoba")
    await on.turn()
    skill = on.root / ".claude/skills/kotoba-library/SKILL.md"
    assert skill.read_text().startswith("---\nname: kotoba-library\n")
    # Their own version in the place of the link.
    skill.parent.unlink()
    skill.parent.mkdir()
    skill.write_text("mine")
    await on.edit("collections", {"A": []})
    assert skill.read_text() == "mine"


async def test_a_copy_of_the_skill_is_updated_unless_it_was_changed(tmp_path, monkeypatch):
    def no_links(*_args, **_kwargs):
        raise OSError(1, "no links here")

    monkeypatch.setattr(os, "symlink", no_links)
    copy = tmp_path / ".claude/skills/kotoba-library/SKILL.md"
    put = library_files._put_skill(tmp_path, None)
    text = copy.read_bytes()
    copy.write_bytes(b"from an older version")
    library_files._put_skill(tmp_path, hashlib.sha256(b"from an older version").hexdigest())
    assert copy.read_bytes() == text
    copy.write_bytes(b"mine")
    library_files._put_skill(tmp_path, put)
    library_files._put_skill(tmp_path, "an older one")
    assert copy.read_bytes() == b"mine"


# ---- which book is meant ---------------------------------------------------------


async def test_an_accent_stored_the_other_way_is_the_same_name(on):
    (on.root / unicodedata.normalize("NFD", "Café.epub")).write_bytes(_build_epub_bytes() + b"cafe")
    await on.client.post("/api/library/sync")
    await _wait_until_all_ready(on.client)
    await on.turn()
    await on.edit("collections", {"A": [unicodedata.normalize("NFC", "Café.epub")]})
    assert on.problems() == []
    assert len((await on.collections())["A"]) == 1


async def test_undo_finds_books_that_moved_with_the_edit(on):
    """With "A folder for each collection", an edit moves the files, and
    `previous` has their old names."""
    await on.client.put("/api/settings", json={"collection_folders": True})
    await on.client.post("/api/library/collection-folders")
    await on.edit("collections", {"A": [X, Z]})
    await _until(lambda: (on.root / "A" / X).exists() and (on.root / "A" / Z).exists())
    await on.client.post("/api/library/sync")
    await on.turn()
    await on.edit("collections", {"B": [f"A/{X}"]})
    await _until(lambda: (on.root / "B" / X).exists())
    await on.client.post("/api/library/sync")
    await on.turn()
    await on.edit("collections", on.read("previous/collections")["collections"])
    assert on.problems() == []
    assert {name: len(books) for name, books in (await on.collections()).items()} == {"A": 2}


async def _until(there) -> None:
    for _ in range(200):
        if there():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it didn't happen")


async def test_a_new_book_with_the_old_name_of_another(on):
    (on.root / "Moved").mkdir()
    os.rename(on.root / Z, on.root / "Moved/z.epub")
    await on.client.post("/api/library/sync")
    await on.turn()
    (on.root / Z).write_bytes(_build_epub_bytes() + b"another book")
    await on.edit("collections", {"A": [Z]})
    assert await on.collections() == {"A": [Z]}


@pytest.mark.parametrize("why", ["unreachable", "disk full"])
async def test_a_new_folders_collections_wait_for_its_books(on, monkeypatch, why):
    """They were left out of the collections, in the file too, when reading in failed."""
    await write(on.client.app.state.db, "DELETE FROM library_files")
    (on.root / "new.epub").write_bytes(_build_epub_bytes() + b"new")

    async def fails(*_args):
        raise library_scan.LibraryUnreachable(on.root) if why == "unreachable" else OSError(28, "No space left")

    with monkeypatch.context() as m:
        m.setattr(library_sync, "sync_library" if why == "unreachable" else "_import_one", fails)
        on.client.app.state.library_files.wake()
        (on.root / ".kotoba/collections.json").write_text(json.dumps({"collections": {"A": ["new.epub", X]}}))
        for _ in range(2):
            try:
                await on.turn()
            except library_scan.LibraryUnreachable:
                pass
        assert on.read("collections") == {"collections": {"A": ["new.epub", X]}}
    await on.client.post("/api/library/sync")
    await _wait_until_all_ready(on.client)  # a turn may do nothing while a book is read in
    await on.turn()
    assert await on.collections() == {"A": ["new.epub", X]}
    assert on.read("status")["problems"] == []


# ---- two computers with one folder -------------------------------------------------


def from_another_computer(on: Folder, name: str, **changed) -> dict:
    """The file as Kotoba there writes it: what this one has, with `changed`."""
    data = on.read(name)[name]
    for key, value in changed.items():
        if name == "books":
            data[{"x": X, "y": Y, "z": Z}[key]].update(value)
        else:
            data[key] = value
    file = {name: data, "written_by": library_files.stamp("another", name, data)}
    (on.root / ".kotoba" / f"{name}.json").write_text(json.dumps(file))
    return file


async def titles(on: Folder) -> dict[str, str]:
    return {d["library_book_id"]: d["title"] for d in (await on.client.get("/api/docs")).json()}


async def test_another_computers_titles_and_settings_are_no_edit(on):
    await on.edit("books", {X: {"title": "Corrected"}})
    await on.client.put("/api/settings", json={"default_speed": 1.5})
    await on.turn()
    books = from_another_computer(on, "books", x={"title": "As detected", "language": "xx"})
    settings = from_another_computer(on, "settings", default_speed=1.0, a_newer_versions_setting=1)
    for _ in range(3):
        await on.turn()
    assert on.problems() == []
    assert (await titles(on))[X] == "Corrected"
    assert (await on.client.get("/api/settings")).json()["default_speed"] == 1.5
    # Not written over, or the two would go on for ever.
    assert (on.read("books"), on.read("settings")) == (books, settings)

    # An edit in it is only that edit.
    books["books"][Y]["title"] = "By an agent"
    settings["settings"]["skip_back_s"] = 30
    (on.root / ".kotoba/books.json").write_text(json.dumps(books))
    (on.root / ".kotoba/settings.json").write_text(json.dumps(settings))
    await on.turn()
    assert on.problems() == []
    assert {k: v for k, v in (await titles(on)).items() if k in (X, Y)} == {X: "Corrected", Y: "By an agent"}
    now = (await on.client.get("/api/settings")).json()
    assert (now["default_speed"], now["skip_back_s"]) == (1.5, 30)
    assert on.read("books")["books"][X]["title"] == "Corrected"


async def test_another_computers_file_that_was_edited_unseen_is_refused(on):
    await on.edit("books", {X: {"title": "Corrected"}})
    books = from_another_computer(on, "books", x={"title": "As detected"})
    books["books"][Y]["title"] = "By an agent"
    await on.edit("books", json.dumps(books))
    assert "another computer" in on.problems()[0]
    assert (await titles(on))[X] == "Corrected"
    (on.root / ".kotoba/books.json").unlink()
    await on.turn()
    assert on.problems() == []
    assert on.read("books")["books"][X]["title"] == "Corrected"


# ---- no needless work ---------------------------------------------------------------


async def test_an_edit_that_changes_nothing_gets_an_answer(on):
    (on.root / ".kotoba/status.json").unlink()
    await on.edit("collections", '{ "collections": {} }')
    assert on.problems() == []


async def test_nothing_is_read_from_the_library_when_nothing_happened(on, monkeypatch):
    await on.turn()
    await on.turn()

    async def no(*_args):
        raise AssertionError("looked at every book")

    monkeypatch.setattr(library_files, "read_books", no)
    await on.turn()


async def test_files_follow_slowly_while_books_are_read_in(on):
    db = on.client.app.state.db
    await write(db, "UPDATE documents SET status = 'extracting' WHERE library_book_id = ?", (Z,))
    await on.turn()
    before = on.read("collections")
    await on.client.post("/api/collections", json={"name": "From the app"})
    await on.turn()
    assert on.read("collections") == before
    await on.edit("collections", {"From the file": [X]})  # at once, and both are kept
    assert await on.collections() == {"From the file": [X], "From the app": []}


async def test_another_voice_model_needs_its_voice(on):
    await on.edit("settings", {"default_engine_id": "kitten"})
    assert "default_voice_id" in on.problems()[0]
    assert (await on.client.get("/api/settings")).json()["default_engine_id"] == "kokoro"


async def test_the_file_of_a_very_big_library_is_not_too_big(on):
    """Some 25,000 books make 9 MB."""
    await on.edit("collections", '{"collections": {"A": []}' + " " * (9 << 20) + "}")
    assert on.problems() == []


async def test_a_problem_with_the_folder_goes_when_it_is_over(on, monkeypatch):
    files = on.client.app.state.library_files
    monkeypatch.setattr(library_files, "INTERVAL_S", 0.01)
    await on.turn()
    task = asyncio.create_task(run_by_itself(files))
    try:
        (on.root / ".kotoba").chmod(0o000)
        await _until(lambda: files.problems)
        assert files.problems[0].file == ".kotoba"
        (on.root / ".kotoba").chmod(0o755)
        await _until(lambda: not files.problems)
    finally:
        (on.root / ".kotoba").chmod(0o755)
        task.cancel()


async def test_a_deleted_skill_link_stays_away_after_a_failure(on, monkeypatch):
    link = on.root / ".claude/skills/kotoba-library"
    link.unlink()
    with monkeypatch.context() as m:
        m.setattr(library_files, "_put_skill", lambda *_args: os.stat("/nonexistent"))
        await on.edit("collections", {"A": []})
    await on.edit("collections", {"B": []})
    assert not os.path.lexists(link)
