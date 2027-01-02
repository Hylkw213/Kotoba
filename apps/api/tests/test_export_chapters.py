"""Exports of selected chapters (#92): only those are synthesized, the file
is named after them, they survive a restart, and clients that don't know
about them never see one in place of the whole book."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path

import httpx
import pytest

from app.config import get_docs_dir
from app.routers.exports import _safe_filename
from app.services import export
from tests.fake_engine import FakeEngine
from tests.test_export import _ffprobe_chapters, _insert_doc, _job, _make_ctx, _wait_for_job
from tests.test_exports_list import _submit_export, _wait_for_status, _wire_fake_engine
from tests.dbwrite import write

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not available on this host",
)

DOC = "doc-chapters"
TITLES = ["Down the Hole", "Pool of Tears", "Caucus Race", "The Bill", "Advice"]


def _write_book(doc_id: str = DOC) -> list[dict]:
    """Five chapters, two chunks each; the last one is only a footnote.
    Offsets run through the whole document, like textpipe's."""
    blocks, chunks, chapters, pos = [], [], [], 0
    for c, title in enumerate(TITLES):
        block = {"id": f"b{c}", "chapter_id": f"ch-{c}", "kind": "text", "page": c, "skippable": False}
        if c == 4:
            block.update(kind="footnote", skippable=True)
        start = pos
        for n in range(2):
            text = f"This is part {n} of the chapter called {title}."
            i = len(chunks)
            chunks.append(
                {
                    "id": f"chunk-{i:05d}", "index": i, "chapter_id": f"ch-{c}", "block_id": f"b{c}",
                    "sentence_ids": [f"b{c}:s{n}"], "char_start": pos, "char_end": pos + len(text),
                    "text": text, "normalized_text": text, "text_hash": f"hash-{i}",
                    "gap_before_ms": 1000 if n == 0 and c else 0, "is_heading": False,
                }
            )
            pos += len(text) + 1
        blocks.append({**block, "char_start": start, "char_end": pos - 1})
        chapters.append(
            {"id": f"ch-{c}", "index": c, "title": title, "level": 1, "start_page": c, "block_ids": [f"b{c}"]}
        )
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "text.json").write_text(
        json.dumps({"title": "t", "page_count": 5, "chapters": chapters, "blocks": blocks})
    )
    return chunks


async def _book(client, title: str = "Alice") -> tuple[FakeEngine, list[dict]]:
    engine = await _wire_fake_engine(client, DOC)
    chunks = _write_book()
    await write(client.app.state.db, "UPDATE documents SET title = ? WHERE id = ?", (title, DOC))
    return engine, chunks


def _spoken(engine: FakeEngine) -> list[str]:
    return [text for text, _voice, _speed in engine.synth_calls]


def _texts(chunks: list[dict], *chapter_ids: str) -> list[str]:
    return [c["text"] for c in chunks if c["chapter_id"] in chapter_ids]


async def _post(client, **body):
    return await client.post(f"/api/docs/{DOC}/exports", json={"format": "m4b", **body})


@pytest.mark.parametrize(
    ("picked", "label"), [(["ch-3", "ch-2"], "Chapters 3-4"), (["ch-1", "ch-3"], "Chapters 2, 4")]
)
async def test_only_the_selected_chapters_are_made(data_dir, client, picked, label):
    engine, chunks = await _book(client)
    job_id = await _submit_export(client, DOC, chapter_ids=picked)
    job = await _wait_for_status(client, job_id, "done", "failed")
    assert job["status"] == "done", job

    assert _spoken(engine) == _texts(chunks, *picked)
    want = [TITLES[int(c[-1])] for c in sorted(picked)]
    markers = _ffprobe_chapters(job["result_path"])
    assert [m["tags"]["title"] for m in markers] == want
    assert float(markers[0]["start_time"]) == 0
    timeline = (await client.get(f"/api/exports/{job_id}/timeline")).json()
    assert [c["title"] for c in timeline["chapters"]] == want

    r = await client.get(f"/api/exports/{job_id}/download")
    name = r.headers["content-disposition"]
    assert "Alice" in name and label.replace(" ", "%20").replace(",", "%2C") in name.replace(" ", "%20").replace(",", "%2C")


async def test_whole_book_is_as_before(data_dir, client):
    engine, chunks = await _book(client)
    job_id = await _submit_export(client, DOC)
    job = await _wait_for_status(client, job_id, "done", "failed")
    assert _spoken(engine) == _texts(chunks, "ch-0", "ch-1", "ch-2", "ch-3")
    assert len(_ffprobe_chapters(job["result_path"])) == 4
    row = await _job(client.app.state.db, job_id)
    assert set(json.loads(row["params_json"])) == {"format", "engine_id", "voice_id", "speed", "include_skippable", "reads"}
    r = await client.get(f"/api/exports/{job_id}/download")
    assert 'filename="Alice.m4b"' in r.headers["content-disposition"]


async def test_an_export_of_other_contents_is_outdated(data_dir, client):
    """What is skipped, how the text is read and the title count, not only the voice."""
    _engine, _chunks = await _book(client)
    db = client.app.state.db
    path = get_docs_dir() / DOC / "text.json"
    text = json.loads(path.read_text())
    text["blocks"][3].update(kind="reference", skippable=True)
    path.write_text(json.dumps(text))
    whole = await _submit_export(client, DOC)
    await _wait_for_status(client, whole, "done")
    part = await _submit_export(client, DOC, chapter_ids=["ch-1"])
    await _wait_for_status(client, part, "done")

    async def outdated() -> dict[str, bool]:
        r = await client.get(f"/api/docs/{DOC}/exports?partial=true")
        return {i["job_id"]: i["outdated"] for i in r.json()}

    assert await outdated() == {whole: False, part: False}
    await write(db, "UPDATE documents SET skip_references = 0 WHERE id = ?", (DOC,))
    assert await outdated() == {whole: True, part: False}  # no references in that chapter
    await write(db, "UPDATE documents SET skip_references = 1 WHERE id = ?", (DOC,))
    assert await outdated() == {whole: False, part: False}
    await client.patch(f"/api/docs/{DOC}/details", json={"title": "Alice in Wonderland"})  # in the file's tags
    assert await outdated() == {whole: True, part: True}
    await client.patch(f"/api/docs/{DOC}/details", json={"title": "Alice"})
    assert await outdated() == {whole: False, part: False}

    chunks_path = get_docs_dir() / DOC / "chunks.json"
    chunks = json.loads(chunks_path.read_text())
    chunks[2]["text_hash"] = "in-another-language"
    chunks_path.write_text(json.dumps(chunks))
    assert await outdated() == {whole: True, part: True}

    again = await _submit_export(client, DOC)
    await _wait_for_status(client, again, "done")
    assert (await outdated())[again] is False
    await write(db, "UPDATE documents SET voice_id = 'v2' WHERE id = ?", (DOC,))
    assert (await outdated())[again] is True


async def test_a_running_export_of_other_contents_is_not_given_instead(data_dir, client):
    engine, _chunks = await _book(client)
    engine.slow_synthesize = True
    text_path = get_docs_dir() / DOC / "text.json"
    text = json.loads(text_path.read_text())
    text["blocks"][3].update(kind="reference", skippable=True)
    text_path.write_text(json.dumps(text))
    first = await _submit_export(client, DOC)
    assert await _submit_export(client, DOC) == first
    await write(client.app.state.db, "UPDATE documents SET skip_references = 0 WHERE id = ?", (DOC,))
    second = await _submit_export(client, DOC)
    assert second != first
    assert (await _job(client.app.state.db, first))["status"] == "running"
    for job_id in (first, second):
        await _wait_for_status(client, job_id, "done")


async def test_numbers_count_only_chapters_that_are_read(data_dir, client):
    """With an unread cover page first, the first chapter is still 1."""
    await _book(client)
    path = get_docs_dir() / DOC / "text.json"
    text = json.loads(path.read_text())
    text["blocks"][0].update(kind="metadata", skippable=True)
    path.write_text(json.dumps(text))
    job_id = await _submit_export(client, DOC, chapter_ids=["ch-1", "ch-2"])
    params = json.loads((await _job(client.app.state.db, job_id))["params_json"])
    assert params["chapters_label"] == "Chapters 1-2"
    await _wait_for_status(client, job_id, "done")


async def test_selecting_every_chapter_is_the_whole_book(data_dir, client):
    await _book(client)
    job_id = await _submit_export(client, DOC, chapter_ids=[f"ch-{i}" for i in range(5)])
    assert "chapter_ids" not in json.loads((await _job(client.app.state.db, job_id))["params_json"])
    await _wait_for_status(client, job_id, "done")


@pytest.mark.parametrize(
    ("ids", "status", "says"),
    [([], 422, ""), (["ch-1", "nope"], 400, "nope"), (["ch-4"], 400, "nothing to read")],
)
async def test_bad_selections_start_no_job(data_dir, client, ids, status, says):
    await _book(client)
    r = await _post(client, chapter_ids=ids)
    assert r.status_code == status
    assert says in r.text
    cur = await client.app.state.db.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'export'")
    assert (await cur.fetchone())[0] == 0


async def test_a_running_export_is_only_reused_for_the_same_chapters(data_dir, client):
    await _book(client)
    db = client.app.state.db

    async def running(**body) -> str:
        job_id = (await _post(client, **body)).json()["job_id"]
        await _wait_for_status(client, job_id, "done")
        await write(db, "UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
        return job_id

    part = await running(chapter_ids=["ch-1", "ch-2"])
    whole = await running()
    assert whole != part
    other = await running(chapter_ids=["ch-1"])
    assert other not in (part, whole)
    assert (await _post(client, chapter_ids=["ch-2", "ch-1", "ch-1"])).json()["job_id"] == part
    assert (await _post(client)).json()["job_id"] == whole


async def test_lists_leave_partial_exports_out_unless_asked(data_dir, client):
    """A phone takes the newest finished export for the whole book."""
    await _book(client)
    whole = await _submit_export(client, DOC)
    await _wait_for_status(client, whole, "done")
    part = await _submit_export(client, DOC, chapter_ids=["ch-2", "ch-3"])
    await _wait_for_status(client, part, "done")

    for url in (f"/api/docs/{DOC}/exports", "/api/exports?status=done"):
        assert [i["job_id"] for i in (await client.get(url)).json()] == [whole]
        sep = "&" if "?" in url else "?"
        both = {i["job_id"]: i for i in (await client.get(f"{url}{sep}partial=true")).json()}
        assert set(both) == {whole, part}
        assert (both[part]["chapter_ids"], both[part]["chapters_label"]) == (["ch-2", "ch-3"], "Chapters 3-4")
        assert both[whole]["chapters_label"] is None


async def test_an_interrupted_selection_stays_a_selection(data_dir, tmp_path):
    chunks = _write_book()
    slow = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native", slow_synthesize=True)
    db, bus, mgr = await _make_ctx(tmp_path, [slow])
    await _insert_doc(db, DOC, "Alice")
    ids, label = ["ch-1", "ch-3"], "Chapters 2, 4"
    bg: set = set()
    job_id = await export.create_export(
        db=db, bus=bus, engines=mgr, background_tasks=bg, doc_id=DOC, fmt="m4b", engine_id="kokoro",
        voice_id="v1", speed=1.0, include_skippable=False, chapter_ids=ids, chapters_label=label,
    )
    await asyncio.sleep(0.1)
    for t in list(bg):
        t.cancel()
    await asyncio.gather(*bg, return_exceptions=True)
    assert (await _job(db, job_id))["status"] == "pending"

    assert await export.resume_interrupted_exports(db=db, bus=bus, engines=mgr, background_tasks=set()) == 1
    row = await _wait_for_job(db, job_id)
    assert row["status"] == "done"
    assert set(_spoken(slow)) == set(_texts(chunks, "ch-1", "ch-3"))
    assert [m["tags"]["title"] for m in _ffprobe_chapters(Path(row["result_path"]))] == [TITLES[1], TITLES[3]]
    await db.close()


def test_a_chapter_that_is_gone_is_an_error_not_the_whole_book(data_dir):
    _write_book()
    with pytest.raises(ValueError, match="no longer in this book"):
        export.compute_export_plan(DOC, "kokoro", "v1", 1.0, False, chapter_ids=["ch-1", "old-id"])


@pytest.mark.parametrize(
    ("positions", "label"),
    [
        ([3], "Chapter 3"),
        ([3, 4], "Chapters 3-4"),
        ([1, 3, 4, 5], "Chapters 1, 3-5"),
        (list(range(1, 80, 2)), "40 chapters"),
    ],
)
def test_chapters_label(positions, label):
    assert export.chapters_label(positions) == label


def test_a_long_title_never_pushes_the_chapters_out_of_the_name():
    name = _safe_filename("x" * 200, "Chapters 3-4")
    assert name.endswith("x - Chapters 3-4") and len(name) == 150
    name = _safe_filename("猫" * 200, "Chapters 3-4")
    assert name.endswith("猫 - Chapters 3-4") and len(name.encode()) <= 200


def _refuse(monkeypatch, engine: FakeEngine, *words: str) -> None:
    """The engine turns down every text with one of `words` in it."""
    real = engine.handle

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/synthesize" and any(w in json.loads(request.content)["text"] for w in words):
            return httpx.Response(400, json={"detail": "can't say this"})
        return real(request)

    monkeypatch.setattr(engine, "handle", handle)


async def test_a_chapter_without_any_audio_is_left_out(data_dir, tmp_path, client, monkeypatch):
    engine, _ = await _book(client)
    _refuse(monkeypatch, engine, TITLES[1])
    job_id = await _submit_export(client, DOC)
    job = await _wait_for_status(client, job_id, "done", "failed")
    assert job["status"] == "done", job
    chapters = _ffprobe_chapters(Path(job["result_path"]))
    assert [m["tags"]["title"] for m in chapters] == [TITLES[0], TITLES[2], TITLES[3]]
    timeline = (await client.get(f"/api/exports/{job_id}/timeline")).json()
    assert [c["title"] for c in timeline["chapters"]] == [TITLES[0], TITLES[2], TITLES[3]]


async def test_nothing_the_engine_can_say_is_told_in_words(data_dir, tmp_path, client, monkeypatch):
    engine, _ = await _book(client)
    _refuse(monkeypatch, engine, "chapter")
    job = await _wait_for_status(client, await _submit_export(client, DOC), "done", "failed")
    assert job["status"] == "failed"
    assert "no part of it could be made into audio" in job["message"] and "can't say this" in job["message"]


async def test_the_uncompressed_book_isnt_put_in_the_systems_temp_folder(data_dir, tmp_path, client, monkeypatch):
    """`/tmp` is memory on many Linux systems; a long book takes gigabytes."""
    await _book(client)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "not-there"))
    job = await _wait_for_status(client, await _submit_export(client, DOC), "done", "failed")
    assert job["status"] == "done", job
    folder = Path(job["result_path"]).parent
    for _ in range(100):  # the work folder goes just after "done"
        if not any(p.is_dir() for p in folder.iterdir()):
            break
        await asyncio.sleep(0.05)
    assert sorted(p.suffix for p in folder.iterdir()) == [".json", ".m4b"]  # nothing left


async def test_deleting_an_export_that_is_being_made_stops_it(data_dir, tmp_path, client):
    engine, _ = await _book(client)
    engine.slow_synthesize = True
    job_id = await _submit_export(client, DOC)
    while not _spoken(engine):
        await asyncio.sleep(0.02)
    assert (await client.delete(f"/api/exports/{job_id}")).status_code == 204
    said = len(_spoken(engine))
    await asyncio.sleep(1.2)
    assert len(_spoken(engine)) <= said + 1
    assert not list((get_docs_dir() / DOC).glob("exports/*"))
