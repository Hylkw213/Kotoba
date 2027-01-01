"""Naming the books in the library folder after their titles (`app/services/library_tidy.py`,
ADR 50): the names, the plan, the renames and undoing them, on real folders."""

from __future__ import annotations

import asyncio
import errno
import os
from pathlib import Path

import pytest

from app.services import library_sync, library_tidy
from app.services.library_tidy import Book, make_plan, safe_name
from tests.dbwrite import write
from tests.test_library import (  # noqa: F401 -- fake_extraction is a fixture
    _build_epub_bytes,
    _configure_library,
    _wait_until_all_ready,
    fake_extraction,
)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("The Big Short: Inside the Doomsday Machine", "The Big Short - Inside the Doomsday Machine"),
        ("3:10 to Yuma", "3-10 to Yuma"),
        ("AC/DC", "AC-DC"),
        ('What "If"?', "What 'If'"),
        ("../../etc/passwd", "-..-etc-passwd"),
        (".hidden", "hidden"),
        ("Wait...", "Wait"),
        ("con", "con_"),
        ("a\nb\x00c", "a b c"),
        ("???", ""),
        ("..", ""),
    ],
)
def test_safe_name(title, expected):
    assert safe_name(title) == expected


def test_safe_name_is_never_too_long():
    for text in ("word " * 100, "x" * 500, "书" * 300):
        name = safe_name(text)
        assert name and len(name) <= 120 and len(name.encode()) <= 200


# ---- the plan ----------------------------------------------------------------


def book(path: str, title: str = "Postwar", **kw) -> Book:
    defaults = {"doc_id": f"doc-{path}", "title_by_hand": False, "ready": True, "trashed": False, "placed_path": None}
    return Book(title=title, path=path, **{**defaults, **kw})


def touch(root: Path, *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(path.encode())


def plan(root: Path, *books: Book, ignored: set[str] = frozenset()):  # type: ignore[assignment]
    return make_plan(root, list(books), set(ignored), progress=lambda: None)


def targets(root: Path, *books: Book, **kw) -> list[str]:
    return [m.to_path for m in plan(root, *books, **kw).moves]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("x -- 97b25a.epub", "Postwar.epub"),
        ("Archive/x.epub", "Archive/Postwar.epub"),
        ("Tony Judt/History/x.epub", "Tony Judt/History/Postwar.epub"),
        ("postwar.epub", "Postwar.epub"),
        ("Postwar.epub", None),
        ("Archive/Postwar (2).epub", None),
    ],
)
def test_a_book_gets_its_title_where_it_is(tmp_path, path, expected):
    touch(tmp_path, path)
    assert targets(tmp_path, book(path)) == ([expected] if expected else [])


def test_other_formats_and_the_koreader_folder_go_along(tmp_path):
    touch(tmp_path, "x.epub", "x.mobi", "x.sdr/metadata.epub.lua", "x2.epub")
    (move,) = plan(tmp_path, book("x.epub")).moves
    assert move.files[0] == ("x.epub", "Postwar.epub")
    assert set(move.files[1:]) == {("x.mobi", "Postwar.mobi"), ("x.sdr", "Postwar.sdr")}


def test_a_taken_name_gets_a_number(tmp_path):
    touch(tmp_path, "a.epub", "b.epub", "postwar.azw")
    assert targets(tmp_path, book("a.epub"), book("b.epub")) == ["Postwar (2).epub", "Postwar (3).epub"]


def test_the_name_of_a_book_whose_file_is_gone_is_taken(tmp_path):
    """Two books with one path are one to a sync, which deletes the other (#356)."""
    touch(tmp_path, "x.epub")
    gone = book("Postwar.epub", trashed=True)
    assert targets(tmp_path, book("x.epub"), gone, ignored={"Postwar.epub"}) == ["Postwar (2).epub"]


def test_what_is_left_alone(tmp_path):
    touch(tmp_path, "b.pdf", "notes/c.md", "d.epub", "e.epub", "f.epub", "g.epub")
    touch(tmp_path, "metadata.db", "Tony Judt/Postwar (3)/h.epub", "Tony Judt/Postwar (3)/metadata.opf")
    os.symlink(tmp_path / "d.epub", tmp_path / "link.epub")
    result = plan(
        tmp_path,
        book("b.pdf"),
        book("notes/c.md"),
        book("d.epub", ready=False),
        book("e.epub", trashed=True),
        book("f.epub"),
        book("g.epub", placed_path="Postwar.epub"),  # renamed by the user
        book("Tony Judt/Postwar (3)/h.epub"),
        book("link.epub"),
        book("gone.epub"),
        ignored={"f.epub"},
    )
    assert result.moves == []
    assert (result.pdf, result.pending, result.calibre) == (1, 1, 1)


def test_books_not_imported_yet_are_pending(tmp_path):
    touch(tmp_path, "new.epub", "new.mobi", "thrown out.epub", "note.md", "x.epub", "x.mobi")
    assert plan(tmp_path, book("x.epub"), ignored={"thrown out.epub"}).pending == 1


async def test_turning_it_on_before_the_books_are_imported_agrees_to_nothing(
    client, monkeypatch, library, tmp_path, quick
):
    await _configure_library(client, monkeypatch, library, tmp_path)
    await client.put("/api/settings", json={"organize_library": True})
    await asyncio.sleep(0.2)
    preview = (await client.get("/api/library/tidy")).json()
    assert preview["confirmed"] is False and preview["pending"] == 3


def test_a_pdf_goes_once_its_title_was_filled_in(tmp_path):
    touch(tmp_path, "b.pdf")
    assert targets(tmp_path, book("b.pdf", title_by_hand=True)) == ["Postwar.pdf"]


def test_a_book_moved_to_another_folder_still_follows_its_title(tmp_path):
    touch(tmp_path, "Finished/Postwar.epub")
    moved = book("Finished/Postwar.epub", title="Postwar: A History", placed_path="Postwar.epub")
    assert targets(tmp_path, moved) == ["Finished/Postwar - A History.epub"]


# ---- the renames ----------------------------------------------------------------


def files_in(root: Path) -> dict[str, bytes]:
    """Without what services/library_files.py keeps there."""
    files = {p.relative_to(root): p for p in root.rglob("*") if p.is_file()}
    return {rel.as_posix(): p.read_bytes() for rel, p in files.items() if rel.parts[0] not in (".kotoba", ".claude")}


def test_all_of_a_books_files_move_or_none(tmp_path):
    touch(tmp_path, "x.epub", "x.mobi", "Postwar.mobi")
    before = files_in(tmp_path)
    with pytest.raises(FileExistsError):
        library_tidy.move_files(
            tmp_path, [("x.epub", "Postwar.epub"), ("x.mobi", "Postwar.mobi")]
        )
    assert files_in(tmp_path) == before


@pytest.fixture
def library(tmp_path) -> Path:
    root = tmp_path / "books"
    for i, name in enumerate(["x -- 97b25a.epub", "Archive/y.epub", "z.epub"]):
        touch(root, name)
        (root / name).write_bytes(_build_epub_bytes() + b"\0" * i)  # three different books
    touch(root, "x -- 97b25a.sdr/metadata.epub.lua", "metadata.db")
    return root


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(library_sync, "TIDY_DELAY_S", 0.0)


async def _import(client, monkeypatch, library, tmp_path) -> None:
    """The three books, read in; tidying is turned on after that."""
    await _configure_library(client, monkeypatch, library, tmp_path)
    assert (await client.post("/api/library/sync")).status_code == 200
    await _wait_until_all_ready(client)
    await write(
        client.app.state.db,
        "UPDATE documents SET title = CASE WHEN library_book_id LIKE 'x%' THEN 'Postwar' "
        "WHEN library_book_id LIKE '%y.epub' THEN 'Dune: One' ELSE 'z' END",
    )
    await client.put("/api/settings", json={"organize_library": True})


TIDY = {"Postwar.epub", "Postwar.sdr/metadata.epub.lua", "Archive/Dune - One.epub",
        "z.epub", "metadata.db"}


async def _ids(client) -> set[str]:
    return {d["library_book_id"] for d in (await client.get("/api/docs")).json()}


async def test_nothing_moves_until_the_user_agrees_and_undo_restores_it_all(
    client, monkeypatch, library, tmp_path, fake_extraction, quick  # noqa: F811
):
    await _import(client, monkeypatch, library, tmp_path)
    before = files_in(library)

    await client.post("/api/library/sync")
    assert files_in(library) == before
    preview = (await client.get("/api/library/tidy")).json()
    assert preview["enabled"] is True and preview["confirmed"] is False
    assert {(m["from_path"], m["to_path"]) for m in preview["moves"]} == {
        ("x -- 97b25a.epub", "Postwar.epub"),
        ("Archive/y.epub", "Archive/Dune - One.epub"),
    }
    assert preview["undoable"] == 0

    assert (await client.post("/api/library/tidy")).json() == {"moved": 2, "failed": 0}
    after = files_in(library)
    assert set(after) == TIDY and sorted(after.values()) == sorted(before.values())
    assert not (library / "x -- 97b25a.sdr").exists()
    assert await _ids(client) == {"Postwar.epub", "Archive/Dune - One.epub", "z.epub"}

    # The same books, not new ones.
    r = (await client.post("/api/library/sync")).json()
    assert (r["imported"], r["moved"], r["skipped"]) == (0, 0, 3)
    preview = (await client.get("/api/library/tidy")).json()
    assert preview["confirmed"] is True and preview["moves"] == [] and preview["undoable"] == 3

    assert (await client.post("/api/library/tidy/undo")).json() == {"moved": 3, "failed": 0}
    assert files_in(library) == before
    assert (await client.get("/api/settings")).json()["organize_library"] is False
    r = (await client.post("/api/library/sync")).json()
    assert (r["imported"], r["skipped"]) == (0, 3)
    assert files_in(library) == before


async def test_agreed_books_are_tidied_by_themselves(
    client, monkeypatch, library, tmp_path, fake_extraction, quick  # noqa: F811
):
    await _import(client, monkeypatch, library, tmp_path)
    await client.post("/api/library/tidy")
    z = next(d for d in (await client.get("/api/docs")).json() if d["library_book_id"] == "z.epub")
    r = await client.patch(f"/api/docs/{z['id']}/details", json={"title": "Zen"})
    assert r.status_code == 200
    for _ in range(100):
        if (library / "Zen.epub").exists():
            break
        await asyncio.sleep(0.02)
    assert "Zen.epub" in files_in(library)

    # One the user renames afterwards keeps that name.
    (library / "mine").mkdir()
    await asyncio.sleep(0.1)
    os.rename(library / "Zen.epub", library / "mine/zen!.epub")
    r = (await client.post("/api/library/sync")).json()
    assert r["moved"] == 1 and r["imported"] == 0
    assert (library / "mine/zen!.epub").exists()


async def test_an_empty_folder_needs_no_asking_and_off_means_off(client, monkeypatch, tmp_path, fake_extraction, quick):  # noqa: F811
    root = tmp_path / "new"
    root.mkdir()
    await _configure_library(client, monkeypatch, root, tmp_path)
    await client.post("/api/library/sync")
    preview = (await client.get("/api/library/tidy")).json()
    assert (preview["enabled"], preview["confirmed"]) == (False, False)  # off until turned on

    await client.put("/api/settings", json={"organize_library": True})
    await client.post("/api/library/sync")
    assert (await client.get("/api/library/tidy")).json()["confirmed"] is True

    await client.put("/api/settings", json={"organize_library": False})
    touch(root, "a.epub")
    (root / "a.epub").write_bytes(_build_epub_bytes())
    await client.post("/api/library/sync")
    await _wait_until_all_ready(client)
    await write(client.app.state.db, "UPDATE documents SET title = 'A Title'")
    await client.post("/api/library/sync")
    assert set(files_in(root)) == {"a.epub"}

    # On again: the changes are shown first, also in a folder agreed to before.
    await client.put("/api/settings", json={"organize_library": True})
    await client.post("/api/library/sync")
    assert set(files_in(root)) == {"a.epub"}
    preview = (await client.get("/api/library/tidy")).json()
    assert preview["confirmed"] is False and len(preview["moves"]) == 1


async def test_tidy_without_a_folder_is_a_400(client):
    assert (await client.get("/api/library/tidy")).status_code == 400
    assert (await client.post("/api/library/tidy")).status_code == 400


async def test_undo_leaves_a_file_whose_old_name_is_taken(
    client, monkeypatch, library, tmp_path, fake_extraction, quick  # noqa: F811
):
    await _import(client, monkeypatch, library, tmp_path)
    await client.post("/api/library/tidy")
    (library / "x -- 97b25a.epub").write_bytes(b"something else")
    assert (await client.post("/api/library/tidy/undo")).json() == {"moved": 2, "failed": 1}
    assert (library / "x -- 97b25a.epub").read_bytes() == b"something else"
    assert (library / "Postwar.epub").exists()
    assert "Postwar.epub" in await _ids(client)


async def test_undo_can_be_tried_again_when_the_share_dropped(
    client, monkeypatch, library, tmp_path, fake_extraction, quick  # noqa: F811
):
    await _import(client, monkeypatch, library, tmp_path)
    before = files_in(library)
    await client.post("/api/library/tidy")

    lstat = os.lstat

    def dropped(path, *args, **kwargs):
        if Path(path).name == "Postwar.epub":
            raise OSError(errno.EIO, "Input/output error")
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "lstat", dropped)
        assert (await client.post("/api/library/tidy/undo")).status_code == 503
    assert (await client.get("/api/library/tidy")).json()["undoable"] > 0

    assert (await client.post("/api/library/tidy/undo")).json()["failed"] == 0
    assert files_in(library) == before


async def test_undo_skips_a_file_that_is_gone(
    client, monkeypatch, library, tmp_path, fake_extraction, quick  # noqa: F811
):
    await _import(client, monkeypatch, library, tmp_path)
    await client.post("/api/library/tidy")
    (library / "Postwar.epub").unlink()
    assert (await client.post("/api/library/tidy/undo")).json() == {"moved": 2, "failed": 1}
