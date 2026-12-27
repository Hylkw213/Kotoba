"""Process hygiene of export.py's ffmpeg runners and partial-output cleanup."""

from __future__ import annotations

import asyncio
import shutil

import pytest

from app.config import get_docs_dir
from app.services import export
from tests.dbwrite import write

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


class _Lines:
    """Async-iterable stdout yielding one complete progress block, then hanging."""

    def __init__(self, hang: bool = True):
        self._lines = [b"out_time_us=1000000\n", b"progress=continue\n"]
        self._hang = hang

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._lines:
            return self._lines.pop(0)
        if self._hang:
            await asyncio.Event().wait()
        raise StopAsyncIteration


class _Stderr:
    async def read(self):
        await asyncio.Event().wait()


class FakeProc:
    def __init__(self):
        self.returncode = None
        self.stdout = _Lines()
        self.stderr = _Stderr()
        self.killed = False
        self.waited = False
        self._done = asyncio.Event()

    def kill(self):
        self.killed = True
        self.returncode = -9
        self._done.set()

    async def wait(self):
        await self._done.wait()
        self.waited = True
        return self.returncode

    async def communicate(self):
        await asyncio.Event().wait()


def _patch_proc(monkeypatch) -> FakeProc:
    proc = FakeProc()

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(export.asyncio, "create_subprocess_exec", fake_exec)
    return proc


async def test_encode_on_progress_raising_kills_and_reaps(monkeypatch):
    proc = _patch_proc(monkeypatch)

    async def boom(_s: float) -> None:
        raise RuntimeError("db closed")

    with pytest.raises(RuntimeError, match="db closed"):
        await asyncio.wait_for(export._run_ffmpeg_encode(["x"], on_progress=boom), 5)
    assert proc.killed and proc.waited


async def test_encode_cancellation_kills_and_reaps(monkeypatch):
    proc = _patch_proc(monkeypatch)

    async def slow(_s: float) -> None:
        await asyncio.Event().wait()

    task = asyncio.create_task(export._run_ffmpeg_encode(["x"], on_progress=slow))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert proc.killed and proc.waited


async def test_run_ffmpeg_cancellation_kills_and_reaps(monkeypatch):
    proc = _patch_proc(monkeypatch)
    task = asyncio.create_task(export._run_ffmpeg(["x"]))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert proc.killed and proc.waited


async def test_already_exited_process_is_not_killed(monkeypatch):
    proc = FakeProc()
    proc.returncode = 0
    await export._kill_and_reap(proc)
    assert not proc.killed


@pytest.mark.parametrize("exc", [RuntimeError("encode failed"), asyncio.CancelledError()])
async def test_assemble_failure_leaves_no_partial_output(data_dir, monkeypatch, exc):
    out_dir = get_docs_dir() / "doc-1" / "exports"
    seen: list = []

    async def partial_then_fail(args, **kwargs):
        from pathlib import Path

        out = Path(args[-1])
        out.write_bytes(b"partial")
        seen.append(out)
        raise exc

    monkeypatch.setattr(export, "_run_ffmpeg_encode", partial_then_fail)
    with pytest.raises(type(exc)):
        await export._assemble(
            doc_id="doc-1", title="T", chunks=[], chapter_titles={}, engine_id="e", voice_id="v",
            speed=1.0, fmt="mp3", job_id="j",
        )
    assert seen and not seen[0].exists()
    assert list(out_dir.iterdir()) == []


@needs_ffmpeg
async def test_real_ffmpeg_on_progress_raising_leaves_no_child(tmp_path):
    out = tmp_path / "o.mp3"

    async def boom(_s: float) -> None:
        raise RuntimeError("db closed")

    with pytest.raises(RuntimeError, match="db closed"):
        await export._run_ffmpeg_encode(
            ["-f", "lavfi", "-i", "sine=duration=30", "-c:a", "libmp3lame", str(out)], on_progress=boom
        )


async def test_orphan_sweep_removes_only_old_unreferenced_export_files(data_dir, tmp_path):
    """Export files no job references (deleted mid-download on Windows, or
    left by a hard stop mid-encode) are removed once old; referenced ones
    and fresh ones (an export still encoding) are kept."""
    import os
    import time

    from app.db import open_db
    from app.services import export as export_mod

    out = data_dir / "docs" / "doc-1" / "exports"
    out.mkdir(parents=True)
    kept, orphan, fresh = out / "exp-kept.m4b", out / "exp-orphan.mp3", out / "exp-fresh.m4b"
    for f in (kept, orphan, fresh, export_mod.timeline_path_for(kept), export_mod.timeline_path_for(orphan)):
        f.write_bytes(b"x")
    old = time.time() - 2 * export_mod.ORPHAN_MIN_AGE_S
    for f in out.iterdir():
        if f != fresh:
            os.utime(f, (old, old))
    db = await open_db(tmp_path / "t.sqlite")
    try:
        await write(
            db,
            "INSERT INTO jobs (id, doc_id, kind, status, progress, result_path, created_at) VALUES ('j', 'doc-1', 'export', 'done', 1, ?, 'now')",
            (str(kept),),
        )
        await write(
            db,
            "INSERT INTO jobs (id, doc_id, kind, status, progress, created_at) VALUES ('w', 'doc-1', 'export', 'pending', 0, 'now')",
        )
        for job in ("w", "gone"):  # the working folder of one that goes on, and of a cancelled one
            (out / f".parts-{job}" / "tmp").mkdir(parents=True)
            os.utime(out / f".parts-{job}", (old, old))
        assert await export_mod.sweep_orphan_exports(db) == 3
    finally:
        await db.close()
    assert sorted(f.name for f in out.iterdir()) == [
        ".parts-w", "exp-fresh.m4b", "exp-kept.m4b", "exp-kept.m4b.timeline.json",
    ]
