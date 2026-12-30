"""The one-time checks have a worker process of their own (book_checks.py).
A thread stands in for the process here."""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool

import pytest

from app.services import body_start, book_checks, doc_language, extraction_pool, startup_repairs, text_damage
from tests.dbwrite import write


class _Worker(ThreadPoolExecutor):
    def __init__(self) -> None:
        super().__init__(max_workers=1)
        self.dead = self.closed = False

    def submit(self, fn, /, *args, **kwargs):
        if self.dead:
            raise BrokenProcessPool("it is dead")
        return super().submit(fn, *args, **kwargs)

    def shutdown(self, wait=True, *, cancel_futures=False):
        self.closed = True
        super().shutdown(wait=wait, cancel_futures=cancel_futures)


@pytest.fixture
def workers(monkeypatch):
    made: list[_Worker] = []

    def new() -> _Worker:
        made.append(_Worker())
        return made[-1]

    monkeypatch.setattr(book_checks, "_new_pool", new)
    return made


def _dies():
    raise BrokenProcessPool("killed")


async def test_one_worker_for_all_checks_until_the_last_is_done(workers):
    busy, most = 0, 0
    first_done = asyncio.Event()

    def look() -> int:
        nonlocal busy, most
        busy += 1
        most = max(most, busy)
        busy -= 1
        return threading.get_ident()

    @book_checks.with_worker
    async def check(books: int, wait: bool) -> set[int]:
        used = {await book_checks.run(look) for _ in range(books)}
        if wait:
            await first_done.wait()
            assert not workers[0].closed, "the other check still needs it"
            used.add(await book_checks.run(look))
        return used

    async def short() -> set[int]:
        used = await check(3, False)
        first_done.set()
        return used

    used = await asyncio.gather(check(3, True), short())
    assert len(workers) == 1 and len(used[0] | used[1]) == 1 and most == 1
    assert workers[0].closed and book_checks._pool is None


async def test_nothing_to_check_starts_nothing(workers):
    @book_checks.with_worker
    async def check() -> None:
        pass

    await check()
    assert workers == []


async def test_a_worker_that_dies_is_replaced_and_leaves_imports_alone(workers, monkeypatch):
    monkeypatch.setattr(extraction_pool, "get_pool", lambda: pytest.fail("the imports' workers"))

    @book_checks.with_worker
    async def check() -> None:
        with pytest.raises(book_checks.NoAnswer):
            await book_checks.run(_dies)
        assert workers[0].closed
        assert await book_checks.run(int, "5") == 5
        workers[1].dead = True  # between two books
        with pytest.raises(book_checks.NoAnswer):
            await book_checks.run(int, "6")
        assert await book_checks.run(int, "7") == 7
        with pytest.raises(ValueError):  # the check itself, not its worker
            await book_checks.run(int, "seven")
        assert len(workers) == 3

    await check()
    assert all(w.closed for w in workers)


async def test_no_process_to_be_had_is_no_answer(monkeypatch):
    def none_left():
        raise OSError("cannot allocate memory")

    monkeypatch.setattr(book_checks, "_new_pool", none_left)
    with pytest.raises(book_checks.NoAnswer):
        await book_checks.run(int, "5")


async def test_a_cancelled_check_ends_its_worker(workers):
    go, begun = threading.Event(), asyncio.Event()

    @book_checks.with_worker
    async def check() -> None:
        begun.set()
        await book_checks.run(go.wait, 10)

    task = asyncio.create_task(check())
    await begun.wait()
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert workers[0].closed and book_checks._pool is None
    go.set()


@pytest.mark.parametrize(
    "check", [body_start.backfill, doc_language.backfill, startup_repairs.backfill_normalization_fixes, text_damage.backfill]
)
async def test_the_checks_leave_the_import_workers_alone(client, data_dir, monkeypatch, check):
    """A book that kills its check would fail the import of another one."""
    used = []

    async def import_worker(fn, *args):
        used.append(fn)
        return fn(*args)

    monkeypatch.setattr(extraction_pool, "run_in_pool", import_worker)
    monkeypatch.setattr(book_checks, "_new_pool", _Worker, raising=False)
    folder = data_dir / "docs" / "doc-1"
    folder.mkdir(parents=True)
    text = {"title": "T", "page_count": 1, "language": "en", "chapters": [], "blocks": []}
    (folder / "text.json").write_text(json.dumps(text))
    (folder / "chunks.json").write_text(json.dumps([{"id": "c0", "index": 0, "text": "A.", "normalized_text": "A.", "text_hash": "old"}]))
    db = client.app.state.db
    await write(
        db, "INSERT INTO documents (id, title, filename, status, created_at) VALUES ('doc-1', 'T', 't.txt', 'ready', 'now')"
    )
    await check(db, data_dir / "docs")
    [row] = await db.execute_fetchall("SELECT text_damaged, body_start_version, language_version FROM documents")
    [chunk] = json.loads((folder / "chunks.json").read_text())
    assert any(v is not None for v in tuple(row)) or chunk["text_hash"] != "old", "it was checked"
    assert used == []
