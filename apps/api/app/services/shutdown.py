"""Process-shutdown flag and child-process helpers shared by the ffmpeg
spawners (export.py, audio_store.py).

The desktop app stops the api by SIGTERM-ing its whole process group, so
children spawned normally die at the same instant as uvicorn -- before the
lifespan gets to cancel tasks -- and their callers see a spurious failure.
Children are therefore spawned with `start_new_session=True` (they don't
get the group signal) and killed/reaped explicitly when the awaiting task
is cancelled. `mark_shutting_down()` is set at the very start of lifespan
shutdown so any failure after that point is treated as an interruption."""
from __future__ import annotations

import asyncio

_shutting_down = False


def mark_shutting_down() -> None:
    global _shutting_down
    _shutting_down = True


def reset() -> None:
    global _shutting_down
    _shutting_down = False


def is_shutting_down() -> bool:
    return _shutting_down


async def kill_and_reap(proc: asyncio.subprocess.Process) -> None:
    """Kill `proc` if still running and wait for it. Shielded so a second
    cancellation can't skip the reap."""
    if proc.returncode is not None:
        return
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    await asyncio.shield(proc.wait())
