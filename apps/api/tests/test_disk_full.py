"""A full disk is said so, in plain words (#243).

Preparing used to stop without a word, the player waited forever, an upload
showed a raw "Internal Server Error", and the scheduler backed the engine
off as if it were broken. Every test here fakes ENOSPC (or EDQUOT) where a
file is written; no disk is really filled."""

from __future__ import annotations

import errno
import json
import os
import shutil
from pathlib import Path

import httpx
import pytest

from app.config import EngineConfig, get_docs_dir
from app.db import open_db
from app.engine_schemas import SynthesizeMeta, SynthesizeResponse
from app.services import audio_store, disk_space
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import Scheduler
from tests.dbwrite import write
from tests.fake_engine import FakeEngine, make_wav_b64
from tests.test_scheduler import insert_doc, make_chunk, write_doc_files

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


@pytest.fixture(autouse=True)
def _fresh_disk_state():
    disk_space.reset()
    yield
    disk_space.reset()


def _enospc(code: int = errno.ENOSPC) -> OSError:
    return OSError(code, os.strerror(code))


# -- telling a full disk from other errors -----------------------------------


@pytest.mark.parametrize(
    "exc, full",
    [
        (_enospc(), True),
        (_enospc(errno.EDQUOT), True),
        (audio_store.AudioWriteError(_enospc()), True),
        (RuntimeError("ffmpeg failed (exit 228): ... No space left on device"), True),
        (RuntimeError("ffmpeg failed (exit 1): Invalid data found"), False),
        (_enospc(errno.EROFS), False),
        (FileNotFoundError(errno.ENOENT, "gone"), False),
        (ValueError("nope"), False),
    ],
)
def test_is_disk_full(exc, full):
    assert disk_space.is_disk_full(exc) is full


def test_a_full_disk_is_found_in_the_cause_chain():
    try:
        try:
            raise _enospc()
        except OSError as inner:
            raise RuntimeError("couldn't do it") from inner
    except RuntimeError as outer:
        assert disk_space.is_disk_full(outer)


def test_the_message_is_plain_and_names_the_free_space(monkeypatch):
    monkeypatch.setattr(disk_space, "free_bytes", lambda *_: 3 * 1024 * 1024)
    text = disk_space.describe()
    assert text.startswith("The disk is full: free some space")
    assert "3 MB free" in text


async def test_listeners_hear_when_the_disk_fills_and_when_there_is_room_again():
    heard: list[bool] = []

    async def listener() -> None:
        heard.append(disk_space.current() is not None)

    disk_space.add_listener(listener)
    await disk_space.report_full()
    await disk_space.report_full()  # still full: no news
    await disk_space.report_ok()
    await disk_space.report_ok()  # still fine: no news
    assert heard == [True, False]


# -- the scheduler: not the engine's fault, and it goes on by itself ---------


@needs_ffmpeg
@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
async def test_a_full_disk_doesnt_back_the_engine_off_and_preparing_resumes(data_dir, tmp_path, monkeypatch, code):
    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    mgr = EngineManager(bus, [cfg], transport=httpx.MockTransport(engine.handle))
    sched = Scheduler(db, bus, mgr)
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])

    real_write_bytes = Path.write_bytes

    def full_disk(self, data):
        if self.name.endswith(".opus.tmp"):
            raise OSError(code, os.strerror(code), str(self))
        return real_write_bytes(self, data)

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        monkeypatch.setattr(Path, "write_bytes", full_disk)
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row is not None
        assert row["status"] == "pending" and row["attempts"] == 0, dict(row)
        # Not the engine's fault: no engine back-off ...
        assert "kokoro" not in sched._engine_backoff_until
        assert "kokoro" not in sched._engine_backoff_delay
        # ... but the queue waits a little before trying again.
        assert sched._dispatcher.hold_remaining("kokoro") > 0
        full = disk_space.current()
        assert full is not None and full.message.startswith("The disk is full")

        # Room again: the next try lands, and the notice goes away.
        monkeypatch.setattr(Path, "write_bytes", real_write_bytes)
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row is not None
        assert row["status"] == "ready", dict(row)
        assert disk_space.current() is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@needs_ffmpeg
async def test_a_read_only_folder_waits_too_but_isnt_called_a_full_disk(data_dir, tmp_path, monkeypatch):
    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    mgr = EngineManager(bus, [cfg], transport=httpx.MockTransport(engine.handle))
    sched = Scheduler(db, bus, mgr)
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    real_write_bytes = Path.write_bytes

    def read_only(self, data):
        if self.name.endswith(".opus.tmp"):
            raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(self))
        return real_write_bytes(self, data)

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        monkeypatch.setattr(Path, "write_bytes", read_only)
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())
        assert "kokoro" not in sched._engine_backoff_until
        assert sched._dispatcher.hold_remaining("kokoro") > 0
        # Said as what it is (#244), not as a full disk.
        state = disk_space.current()
        assert state is not None and state.kind == "not_writable", state
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# -- the HTTP side: 507 with plain words, not a 500 ---------------------------


async def test_generation_state_says_the_disk_is_full(client):
    assert (await client.get("/api/generation")).json()["disk_full"] is None
    await disk_space.report_full()
    body = (await client.get("/api/generation")).json()
    assert body["disk_full"]["message"].startswith("The disk is full"), body
    await disk_space.report_ok()
    assert (await client.get("/api/generation")).json()["disk_full"] is None


async def test_a_full_disk_publishes_the_generation_state(client):
    """The player learns of it from the `generation.queue` event, without
    polling."""
    bus = client.app.state.bus
    sub = await bus.subscribe("*")
    try:
        await disk_space.report_full()
        seen = []
        while not sub.queue.empty():
            seen.append(sub.queue.get_nowait())
        states = [data for event, data in seen if event == "generation.queue"]
        assert states and states[-1]["disk_full"] is not None, seen
    finally:
        await bus.unsubscribe("*", sub)


async def test_an_upload_to_a_full_disk_says_so_and_leaves_nothing_behind(client, monkeypatch):
    real_open = Path.open

    class _FullFile:
        def __init__(self, f):
            self._f = f

        def write(self, _data):
            raise OSError(errno.ENOSPC, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._f.close()
            return False

    def open_full(self, mode="r", *args, **kwargs):
        f = real_open(self, mode, *args, **kwargs)
        if self.name.startswith("source.") and "w" in mode:
            return _FullFile(f)
        return f

    monkeypatch.setattr(Path, "open", open_full)
    r = await client.post("/api/docs", files={"file": ("book.txt", b"Hello there. " * 400, "text/plain")})
    assert r.status_code == 507, r.text
    assert r.json()["detail"].startswith("The disk is full"), r.text
    assert disk_space.current() is not None
    docs = get_docs_dir()
    assert not docs.exists() or not any(p.name.startswith("doc-") for p in docs.iterdir())


DOC_ID = "doc-full-test"
CHUNK = {"id": "chunk-00000", "text": "Hello there friend", "text_hash": "hash-1"}


@needs_ffmpeg
@pytest.mark.parametrize("temp_full", [False, True])
async def test_the_player_plays_what_is_made_on_a_full_disk(client, monkeypatch, temp_full):
    """Without saving the padded copy; only with no room anywhere it says why not."""
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (DOC_ID, "t", "f.pdf", "ready", "now"),
    )
    doc_dir = get_docs_dir() / DOC_ID
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps([CHUNK]))
    synth = SynthesizeResponse(
        sample_rate=24000, duration_s=1.0, audio_wav_b64=make_wav_b64(1.0),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=CHUNK["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=CHUNK["text_hash"],
    )

    # What ffmpeg says when it can't write the padded file (exit 228).
    real_exec = audio_store.asyncio.create_subprocess_exec

    async def ffmpeg_on_a_full_disk(*args, **kwargs):
        out = next((a for a in args if str(a).endswith(".tmp") or temp_full and str(a).endswith("part.webm")), None)
        if out is None:
            return await real_exec(*args, **kwargs)
        return await real_exec(
            "sh", "-c", "cat >/dev/null; echo 'Error: No space left on device' >&2; exit 228", **kwargs
        )

    monkeypatch.setattr(audio_store.asyncio, "create_subprocess_exec", ffmpeg_on_a_full_disk)
    r = await client.get(f"/api/docs/{DOC_ID}/audio/{CHUNK['id']}.webm?e=kokoro&v=af_heart&s=1.0")
    if not temp_full:
        assert r.status_code == 200 and r.content.startswith(b"\x1a\x45\xdf\xa3")  # WebM
        assert disk_space.current() is None  # nothing waits
        assert not list(audio_store.chunk_audio_dir(DOC_ID, "kokoro", "af_heart", 1.0).glob("*.tmp"))
        return
    assert r.status_code == 507, r.text
    assert r.json()["detail"].startswith("The disk is full"), r.text
    assert disk_space.current() is not None
