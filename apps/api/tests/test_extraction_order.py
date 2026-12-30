"""Which waiting book's text is read next (`extraction_pool._Slots`)."""

from __future__ import annotations

import asyncio

from app.services import extraction_pool
from tests.dbwrite import write


async def _start(slots, order, doc_id):
    async def read():
        async with slots.hold(doc_id):
            order.append(doc_id)
            await asyncio.sleep(0)

    task = asyncio.create_task(read())
    await asyncio.sleep(0)
    return task


async def test_the_opened_book_goes_first_and_the_rest_keeps_its_order():
    slots, order = extraction_pool._Slots(1), []
    async with slots.hold("busy"):
        tasks = [await _start(slots, order, d) for d in "abcd"]
        slots.open("c")
        slots.open("not waiting")
        assert order == []
    await asyncio.gather(*tasks)
    assert order == ["c", "a", "b", "d"]


async def test_no_more_at_once_than_there_are_slots():
    slots, order = extraction_pool._Slots(2), []
    async with slots.hold("x"):
        async with slots.hold("y"):
            task = await _start(slots, order, "a")
            assert order == []
        await task
    assert slots._free == 2


async def test_a_cancelled_book_gives_its_place_back():
    slots, order = extraction_pool._Slots(1), []
    async with slots.hold("busy"):
        waiting = await _start(slots, order, "a")
        called = await _start(slots, order, "b")
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
    called.cancel()  # its turn has come, but it hasn't run yet
    await asyncio.gather(called, return_exceptions=True)
    assert order == []
    async with asyncio.timeout(1), slots.hold("c"):
        pass


async def test_a_place_freed_while_the_next_book_is_being_cancelled():
    slots, order = extraction_pool._Slots(1), []
    async with slots.hold("busy"):
        first = await _start(slots, order, "a")
        second = await _start(slots, order, "b")
        first.cancel()  # still in line until its task runs
    await asyncio.gather(first, second, return_exceptions=True)
    assert order == ["b"]
    assert slots._free == 1


async def test_an_opened_book_starts_at_once_in_an_extra_place():
    slots, order = extraction_pool._Slots(1, extra=1), []
    async with slots.hold("busy"):
        tasks = [await _start(slots, order, d) for d in "abcd"]
        done = asyncio.Event()

        async def read_opened():
            async with slots.hold("opened"):
                order.append("opened")
                await done.wait()

        opened = asyncio.create_task(read_opened())
        await asyncio.sleep(0)
        slots.open("opened")
        await asyncio.sleep(0)
        assert order == ["opened"]  # while "busy" is still being read
        slots.open("c")  # the extra place is taken: first in line
        await asyncio.sleep(0)
        assert order == ["opened"]
        done.set()
        await opened
        await tasks[2]
        await asyncio.sleep(0.01)
        # The extra place went to the other opened book, not to the rest.
        assert order == ["opened", "c"]
    await asyncio.gather(*tasks)
    assert order == ["opened", "c", "a", "b", "d"]
    assert (slots._free, slots._extra_used) == (1, 0)


async def test_cancelling_a_book_in_an_extra_place():
    slots, order = extraction_pool._Slots(1, extra=1), []
    async with slots.hold("busy"):
        task = await _start(slots, order, "a")
        slots.open("a")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert (slots._free, slots._extra_used) == (0, 0)
    assert slots._free == 1


async def test_without_room_one_book_at_a_time():
    room = False
    slots, order = extraction_pool._Slots(3, room=lambda busy, starting: room), []
    async with slots.hold("x"):
        tasks = [await _start(slots, order, d) for d in "abc"]
        assert order == []
        slots.open("b")  # the user doesn't wait for memory
        await asyncio.sleep(0)
        assert order == ["b"]
        room = True  # the next one to come lets the line go on, in order
        tasks.append(await _start(slots, order, "d"))
        await asyncio.gather(*tasks)
        assert order == ["b", "a", "c", "d"]
    assert slots._free == 3


async def test_the_line_moves_on_without_room():
    slots, order = extraction_pool._Slots(2, room=lambda busy, starting: False), []
    async with slots.hold("x"):
        tasks = [await _start(slots, order, d) for d in "ab"]
    await asyncio.gather(*tasks)
    assert order == ["a", "b"]
    assert slots._free == 2


async def test_read_next_endpoint(client, monkeypatch):
    slots, order = extraction_pool._Slots(1), []
    monkeypatch.setattr(extraction_pool, "_slots", slots)
    await write(
        client.app.state.db,
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES ('b', 'B', 'b.pdf', 'uploaded', '2026')"
    )
    async with slots.hold("busy"):
        tasks = [await _start(slots, order, d) for d in "ab"]
        assert (await client.post("/api/docs/b/read-next")).status_code == 204
    await asyncio.gather(*tasks)
    assert order == ["b", "a"]
    assert (await client.post("/api/docs/nope/read-next")).status_code == 404
