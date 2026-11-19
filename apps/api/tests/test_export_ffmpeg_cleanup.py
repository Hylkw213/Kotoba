"""Process hygiene of export.py's ffmpeg runners and partial-output cleanup."""

from __future__ import annotations

import asyncio
import shutil

import pytest

from app.config import get_docs_dir
from app.services import export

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
