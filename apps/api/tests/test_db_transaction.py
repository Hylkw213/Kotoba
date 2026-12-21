"""`app/db.py`'s `Database`: one file, two connections — the reader
(existing reads, and until the writes move into transactions, legacy
writes) and the writer (`transaction()`'s `BEGIN IMMEDIATE` ... `COMMIT` /
`ROLLBACK`).

The contract under test: a database change that fails halfway must never
be saved. A real file database in `tmp_path`, opened via `open_db`."""

from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest

from app.db import open_db


async def test_transaction_commits_and_the_reader_sees_it(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);")
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (id, v) VALUES (1, 5)")
        assert [r[0] for r in await db.execute_fetchall("SELECT v FROM t")] == [5]
    finally:
        await db.close()


async def test_a_change_that_fails_halfway_saves_nothing(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);")
        with pytest.raises(ValueError):
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (id, v) VALUES (1, 1)")
                await tx.execute("INSERT INTO t (id, v) VALUES (2, 2)")
                raise ValueError("the second write fails")
        # And not after a later, unrelated transaction.
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (id, v) VALUES (3, 3)")
        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t ORDER BY v")] == [3]
    finally:
        await db.close()

    reopened = await open_db(tmp_path / "t.sqlite")
    try:
        assert [r["v"] for r in await reopened.execute_fetchall("SELECT v FROM t ORDER BY v")] == [3]
    finally:
        await reopened.close()


async def test_cancellation_rolls_back_and_the_next_transaction_works(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);")

        released = asyncio.Event()

        async def run() -> None:
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (id, v) VALUES (1, 1)")
                released.set()
                await asyncio.Event().wait()  # parked until cancelled

        task = asyncio.create_task(run())
        await released.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t")] == []
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (id, v) VALUES (2, 2)")
        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t")] == [2]
    finally:
        await db.close()


async def test_a_second_cancellation_while_rolling_back(tmp_path, monkeypatch):
    db = await open_db(tmp_path / "t.sqlite")
    rolling_back, go_on = asyncio.Event(), asyncio.Event()
    real_rollback = db._rollback

    async def slow_rollback() -> None:
        rolling_back.set()
        await go_on.wait()
        await real_rollback()

    monkeypatch.setattr(db, "_rollback", slow_rollback)
    try:
        await db.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);")

        released = asyncio.Event()

        async def run() -> None:
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (id, v) VALUES (1, 1)")
                released.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(run())
        await released.wait()
        task.cancel()  # delivered in the body, starts the rollback
        await rolling_back.wait()
        for _ in range(2):  # these land while the rollback runs
            task.cancel()
            await asyncio.sleep(0.01)
            assert not task.done()
            assert db._transaction_lock().locked()
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Still rolled back, and the lock is released.
        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t")] == []
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (id, v) VALUES (2, 2)")
        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t")] == [2]
    finally:
        await db.close()


async def test_two_transactions_at_once_and_no_lost_updates(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript(
            "CREATE TABLE counter (id INTEGER PRIMARY KEY, n INTEGER NOT NULL);"
            "INSERT INTO counter (id, n) VALUES (1, 0);"
        )

        # The second waits for the first: its body runs only after the
        # first one's has finished.
        first_end = 0.0
        second_start = 0.0

        async def first() -> None:
            nonlocal first_end
            async with db.transaction() as tx:
                await tx.execute("UPDATE counter SET n = n + 1 WHERE id = 1")
                await asyncio.sleep(0.3)
                first_end = time.monotonic()

        async def second() -> None:
            nonlocal second_start
            await asyncio.sleep(0.1)  # let the first get in
            async with db.transaction() as tx:
                second_start = time.monotonic()
                await tx.execute("UPDATE counter SET n = n + 1 WHERE id = 1")

        await asyncio.wait_for(asyncio.gather(first(), second()), timeout=10)
        assert second_start >= first_end
        assert [r["n"] for r in await db.execute_fetchall("SELECT n FROM counter WHERE id = 1")] == [2]

        # A read-then-increment done by 20 concurrent tasks loses no update.
        await db.execute("UPDATE counter SET n = 0 WHERE id = 1")
        await db.commit()

        async def bump() -> None:
            async with db.transaction() as tx:
                cur = await tx.execute("SELECT n FROM counter WHERE id = 1")
                n = (await cur.fetchone())["n"]
                await asyncio.sleep(0.002)  # widen the read-modify-write window
                await tx.execute("UPDATE counter SET n = ? WHERE id = 1", (n + 1,))

        await asyncio.wait_for(asyncio.gather(*(bump() for _ in range(20))), timeout=30)
        assert [r["n"] for r in await db.execute_fetchall("SELECT n FROM counter WHERE id = 1")] == [20]
    finally:
        await db.close()


async def test_the_reader_does_not_see_uncommitted_and_does_not_block(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);")

        started = asyncio.Event()

        async def hold() -> None:
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (id, v) VALUES (1, 1)")
                started.set()
                await asyncio.Event().wait()  # held open until cancelled

        task = asyncio.create_task(hold())
        try:
            await started.wait()
            async with asyncio.timeout(2):
                # The reader doesn't see the uncommitted row...
                assert await db.execute_fetchall("SELECT v FROM t") == []
                # ... and its reads are not blocked by the open transaction
                # (`execute` works as an async context manager too).
                async with db.execute("SELECT 1") as cur:
                    assert (await cur.fetchone())[0] == 1
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        # Rolled back by the cancellation, so still nothing.
        assert await db.execute_fetchall("SELECT v FROM t") == []
    finally:
        await db.close()


async def test_nested_use_raises_and_the_outer_is_rolled_back(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);")

        async def outer() -> None:
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO t (id, v) VALUES (1, 1)")
                async with db.transaction() as tx2:  # nested: error
                    await tx2.execute("INSERT INTO t (id, v) VALUES (2, 2)")

        with pytest.raises(RuntimeError):
            await outer()

        # The outer change is rolled back when the error propagates.
        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t")] == []

        # And the next transaction works.
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (id, v) VALUES (3, 3)")
        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t")] == [3]
    finally:
        await db.close()


async def test_foreign_keys_are_enforced_on_the_writer(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript(
            "CREATE TABLE parents (id INTEGER PRIMARY KEY);"
            "CREATE TABLE children (id INTEGER PRIMARY KEY, "
            "parent_id INTEGER NOT NULL REFERENCES parents(id));"
        )
        with pytest.raises(sqlite3.IntegrityError):
            async with db.transaction() as tx:
                await tx.execute("INSERT INTO children (id, parent_id) VALUES (1, 99)")
        # The failed insert rolled back with the transaction, and a
        # valid one succeeds.
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO parents (id) VALUES (99)")
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO children (id, parent_id) VALUES (1, 99)")
        assert [r["id"] for r in await db.execute_fetchall("SELECT id FROM children")] == [1]
    finally:
        await db.close()


async def test_close_closes_both_connections(tmp_path):
    db = await open_db(tmp_path / "t.sqlite")
    await db.close()
    # Both connections are closed, not just the first.
    with pytest.raises(ValueError, match="no active connection"):
        await db.execute("SELECT 1")
    with pytest.raises(ValueError, match="no active connection"):
        await db._writer.execute("SELECT 1")
    # ... and closing again is a no-op.
    await db.close()


async def test_a_failing_rollback_does_not_hide_the_original_error(tmp_path, monkeypatch):
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await db.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER NOT NULL);")

        async def broken() -> None:
            raise sqlite3.OperationalError("disk I/O error")

        with monkeypatch.context() as patch:
            patch.setattr(db, "_rollback", broken)
            with pytest.raises(ValueError, match="the real problem"):
                async with db.transaction() as tx:
                    await tx.execute("INSERT INTO t (id, v) VALUES (1, 1)")
                    raise ValueError("the real problem")

        # Still open on the writer: the next BEGIN fails and cleans it up.
        with pytest.raises(sqlite3.OperationalError):
            async with db.transaction():
                pass
        async with db.transaction() as tx:
            await tx.execute("INSERT INTO t (id, v) VALUES (2, 2)")
        assert [r["v"] for r in await db.execute_fetchall("SELECT v FROM t")] == [2]
    finally:
        await db.close()
