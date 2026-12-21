"""`start_task` (app/services/background.py)."""

import asyncio
import gc
import weakref

from app.services.background import start_task


async def test_a_started_task_survives_garbage_collection():
    done = asyncio.Event()

    async def work():
        # Only this coroutine refers to the future it waits for, so nothing
        # outside the loop keeps the pair alive.
        fut = asyncio.get_running_loop().create_future()
        ref = weakref.ref(fut)
        asyncio.get_running_loop().call_later(0.05, lambda: (f := ref()) and f.set_result(None))
        await fut
        done.set()

    start_task(work())
    await asyncio.sleep(0)
    gc.collect()
    await asyncio.wait_for(done.wait(), 2)
