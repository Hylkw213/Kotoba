"""`services/audio_store.py`: opus encoding, sidecar writing, stale-cache
invalidation via `text_hash`, and atempo-derived speed variants. Requires a
real `ffmpeg` on PATH (verified present in this environment)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from app.engine_schemas import SynthesizeMeta, SynthesizeResponse
from app.services import audio_store, shutdown
from tests.fake_engine import make_wav_b64

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


def _synth_response(duration_s: float = 1.0) -> SynthesizeResponse:
    return SynthesizeResponse(
        sample_rate=24000,
        duration_s=duration_s,
        audio_wav_b64=make_wav_b64(duration_s),
        words=None,
        timing_source="native",
        meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )


def _ffprobe_json(path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, check=True,
    )
    return json.loads(out.stdout)


async def test_write_produces_opus_audio_and_sidecar(data_dir):
    from app.config import get_docs_dir
    # Create the doc directory (as would happen in real usage)
    doc_dir = get_docs_dir() / "doc-1"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "chunk-00000", "text": "Hello world", "text_hash": "hash-a"}
    words = [{"w": "Hello", "s": 0.0, "e": 0.5, "char_start": 0, "char_end": 5}]
    synth = _synth_response(1.0)

    opath = await audio_store.write(
        doc_id="doc-1", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=words, timing_source="native", text_hash=chunk["text_hash"],
    )

    assert opath.exists()
    probe = _ffprobe_json(opath)
    assert probe["streams"][0]["codec_name"] == "opus"
    assert float(probe["format"]["duration"]) > 0.5

    jpath = audio_store.json_path("doc-1", "kokoro", "af_heart", 1.0, chunk["id"])
    assert json.loads(jpath.read_text())["v"] == 2  # compact on disk
    sidecar = audio_store.load_sidecar(jpath)
    assert sidecar["chunk_id"] == chunk["id"]
    assert sidecar["engine_id"] == "kokoro"
    assert sidecar["text_hash"] == "hash-a"
    assert sidecar["words"] == words
    assert sidecar["degraded"] is False

    assert audio_store.status(chunk, "doc-1", "kokoro", "af_heart", 1.0) == "ready"


async def test_status_pending_when_no_file(data_dir):
    chunk = {"id": "chunk-missing", "text": "x", "text_hash": "h"}
    assert audio_store.status(chunk, "doc-1", "kokoro", "af_heart", 1.0) == "pending"


async def test_status_stale_hash_is_treated_as_pending_and_deleted(data_dir):
    from app.config import get_docs_dir
    # Create the doc directory (as would happen in real usage)
    doc_dir = get_docs_dir() / "doc-1"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "chunk-00001", "text": "Hello world", "text_hash": "old-hash"}
    synth = _synth_response(1.0)
    await audio_store.write(
        doc_id="doc-1", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=chunk["text_hash"],
    )
    opath = audio_store.opus_path("doc-1", "kokoro", "af_heart", 1.0, chunk["id"])
    jpath = audio_store.json_path("doc-1", "kokoro", "af_heart", 1.0, chunk["id"])
    assert opath.exists() and jpath.exists()

    # Source re-extracted -> chunk's text_hash changed, but the cached
    # audio (encoded from the old text) is still sitting on disk.
    stale_chunk = {**chunk, "text_hash": "new-hash-after-re-extraction"}
    assert audio_store.status(stale_chunk, "doc-1", "kokoro", "af_heart", 1.0) == "pending"
    assert not opath.exists()
    assert not jpath.exists()


async def test_status_treats_non_base_speed_without_derived_from_marker_as_stale(data_dir):
    """Regression test for the hybrid-speed-removal fix: before it, Kokoro
    synthesized non-1.0 speeds natively, so a `.../kokoro/<voice>/1.5/`
    cache directory could hold real, playable-but-never-derived audio with
    no `derived_from` sidecar marker. `status()` must not serve that file
    as `speed=1.5` any more (native Kokoro speed smears words past ~1.5x)
    -- it must be treated exactly like stale/missing audio, forcing a
    fresh atempo derivation from the 1.0 base on next request."""
    from app.config import get_docs_dir
    doc_dir = get_docs_dir() / "doc-4"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "chunk-00004", "text": "Hello world", "text_hash": "hash-b"}
    synth = _synth_response(1.0)
    # `write()` directly at speed=1.5 -- simulates a pre-fix cached file
    # that was synthesized *natively* at 1.5x, so its sidecar has no
    # `derived_from` marker (only the since-removed atempo derivation set that).
    await audio_store.write(
        doc_id="doc-4", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.5,
        synth=synth, words=[], timing_source="native", text_hash=chunk["text_hash"],
    )
    opath = audio_store.opus_path("doc-4", "kokoro", "af_heart", 1.5, chunk["id"])
    jpath = audio_store.json_path("doc-4", "kokoro", "af_heart", 1.5, chunk["id"])
    assert opath.exists() and jpath.exists()

    assert audio_store.status(chunk, "doc-4", "kokoro", "af_heart", 1.5) == "pending"
    assert not opath.exists()
    assert not jpath.exists()


async def test_status_ready_for_legitimately_derived_variant(data_dir):
    from app.config import get_docs_dir
    doc_dir = get_docs_dir() / "doc-5"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "chunk-00005", "text": "Hello world", "text_hash": "hash-c"}
    synth = _synth_response(2.0)
    await audio_store.write(
        doc_id="doc-5", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=chunk["text_hash"],
    )
    # A variant left on disk by the since-removed ffmpeg atempo derivation:
    # same pair as the base, sidecar tagged `derived_from`.
    base_json = json.loads(audio_store.json_path("doc-5", "kokoro", "af_heart", 1.0, chunk["id"]).read_text())
    d = audio_store.chunk_audio_dir("doc-5", "kokoro", "af_heart", 1.5)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{chunk['id']}.opus").write_bytes(
        audio_store.opus_path("doc-5", "kokoro", "af_heart", 1.0, chunk["id"]).read_bytes()
    )
    (d / f"{chunk['id']}.json").write_text(json.dumps({**base_json, "speed": 1.5, "derived_from": "1.0"}))
    assert audio_store.status(chunk, "doc-5", "kokoro", "af_heart", 1.5) == "ready"
    # the 1.0 base itself is never subject to the derived_from check.
    assert audio_store.status(chunk, "doc-5", "kokoro", "af_heart", 1.0) == "ready"


# -- bulk status resolution (synthesis_summary/readiness_map perf fix) -----


async def test_bulk_file_status_matches_per_chunk_status_for_ready_stale_and_pending(data_dir):
    """`_bulk_file_status` (the batched resolver `synthesis_summary`/
    `readiness_map` use to check a whole document's chunks against one
    directory listing instead of 2 stats + a sidecar parse each) must
    report exactly what individual `status()` calls would -- same
    stale-pair-deletion behavior, via the shared `_chunk_ready` helper, not
    a second implementation of the rule."""
    from app.config import get_docs_dir
    doc_dir = get_docs_dir() / "doc-bulk"
    doc_dir.mkdir(parents=True, exist_ok=True)

    ready_chunk = {"id": "c-ready", "text": "hi", "text_hash": "hash-ready"}
    stale_chunk = {"id": "c-stale", "text": "hi", "text_hash": "hash-stale-new"}
    pending_chunk = {"id": "c-pending", "text": "hi", "text_hash": "hash-pending"}

    synth = _synth_response(1.0)
    await audio_store.write(
        doc_id="doc-bulk", chunk_id="c-ready", engine_id="kokoro", voice_id="v1", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash="hash-ready",
    )
    await audio_store.write(
        doc_id="doc-bulk", chunk_id="c-stale", engine_id="kokoro", voice_id="v1", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash="hash-stale-old",
    )
    # c-pending: never synthesized.

    chunks = [ready_chunk, stale_chunk, pending_chunk]
    result = audio_store._bulk_file_status(chunks, "doc-bulk", "kokoro", "v1", 1.0)

    assert result == {"c-ready": "ready", "c-stale": "pending", "c-pending": "pending"}
    # the stale pair was deleted, exactly like a direct status() call would.
    assert not audio_store.opus_path("doc-bulk", "kokoro", "v1", 1.0, "c-stale").exists()
    assert not audio_store.json_path("doc-bulk", "kokoro", "v1", 1.0, "c-stale").exists()

    for chunk in [ready_chunk, pending_chunk]:
        assert audio_store.status(chunk, "doc-bulk", "kokoro", "v1", 1.0) == result[chunk["id"]]


async def test_sidecar_field_cache_avoids_reparsing_unchanged_sidecar(data_dir, monkeypatch):
    """A repeat `status()` check against an unchanged sidecar must not
    re-open/re-parse its JSON -- `synthesis_summary`/`readiness_map`
    re-resolve every chunk's status on every poll, so this cache (keyed by
    `(path, mtime_ns, size)`) is what keeps a mostly-ready document's
    repeat checks cheap instead of re-reading the whole ready prefix from
    disk every time."""
    from pathlib import Path

    from app.config import get_docs_dir

    doc_dir = get_docs_dir() / "doc-cache"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "c0", "text": "hi", "text_hash": "hash-0"}
    synth = _synth_response(1.0)
    await audio_store.write(
        doc_id="doc-cache", chunk_id="c0", engine_id="kokoro", voice_id="v1", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash="hash-0",
    )

    # First call primes the cache.
    assert audio_store.status(chunk, "doc-cache", "kokoro", "v1", 1.0) == "ready"

    calls = {"n": 0}
    real_read_text = Path.read_text

    def counting_read_text(self, *args, **kwargs):
        if self.suffix == ".json":
            calls["n"] += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)

    for _ in range(5):
        assert audio_store.status(chunk, "doc-cache", "kokoro", "v1", 1.0) == "ready"

    assert calls["n"] == 0


async def test_rewrite_and_stale_removal_invalidate_cached_padded_files(data_dir):
    from app.config import get_docs_dir

    (get_docs_dir() / "doc-1").mkdir(parents=True, exist_ok=True)
    args = dict(doc_id="doc-1", engine_id="kokoro", voice_id="af_heart", speed=1.0)
    kw = dict(synth=_synth_response(1.0), words=[], timing_source="native")
    await audio_store.write(chunk_id="c1", text_hash="h1", **args, **kw)
    wpath = await audio_store.ensure_padded("doc-1", "kokoro", "af_heart", 1.0, "c1", "webm", 350)
    assert wpath.exists()

    # Rewrite (re-synthesis) drops the stale padded files.
    await audio_store.write(chunk_id="c1", text_hash="h2", **args, **kw)
    assert not wpath.exists()

    # Stale-hash removal in status() drops it too.
    wpath = await audio_store.ensure_padded("doc-1", "kokoro", "af_heart", 1.0, "c1", "webm", 350)
    assert wpath.exists()
    chunk = {"id": "c1", "text_hash": "h3"}
    assert audio_store.status(chunk, "doc-1", "kokoro", "af_heart", 1.0) == "pending"
    assert not wpath.exists()


def _populate_stale_dir(n: int):
    """n chunks in one dir, odd ones stale (sidecar hash differs), each with
    pad + webm derived files. Returns (chunks, stale_ids, ready_ids)."""
    d = audio_store.chunk_audio_dir("doc", "eng", "voice", 1.0)
    d.mkdir(parents=True)
    chunks, stale, ready = [], [], []
    for i in range(n):
        cid = f"c{i:05d}"
        (d / f"{cid}.opus").write_bytes(b"o")
        (d / f"{cid}.json").write_text(json.dumps({"text_hash": "old" if i % 2 else "h"}))
        (d / f"{cid}.webm").write_bytes(b"w")
        (d / f"{cid}.pad250.webm").write_bytes(b"w")
        (d / f"{cid}.pad400.opus").write_bytes(b"w")
        chunks.append({"id": cid, "text_hash": "h"})
        (stale if i % 2 else ready).append(cid)
    return chunks, stale, ready


def test_bulk_status_many_stale_chunks_is_not_quadratic(data_dir, monkeypatch):
    import time

    chunks, stale, ready = _populate_stale_dir(2000)
    d = audio_store.chunk_audio_dir("doc", "eng", "voice", 1.0)
    # Counted in directory scans, not seconds (a busy computer took 2.6 s):
    # one listing for the whole batch, not one per stale chunk (1000 here).
    scans = 0
    real_scandir = os.scandir

    def counting_scandir(path=".", /):
        nonlocal scans
        scans += 1
        return real_scandir(path)

    monkeypatch.setattr(audio_store.os, "scandir", counting_scandir)
    t = time.perf_counter()
    out = audio_store._bulk_file_status(chunks, "doc", "eng", "voice", 1.0)
    elapsed = time.perf_counter() - t
    monkeypatch.undo()
    assert scans <= 3, scans
    assert elapsed < 30.0, elapsed  # backstop only
    assert all(out[c] == "pending" for c in stale)
    assert all(out[c] == "ready" for c in ready)
    names = {p.name for p in d.iterdir()}
    for c in stale:
        assert not any(n.startswith(c + ".") for n in names)
    for c in ready:
        assert {f"{c}.opus", f"{c}.json", f"{c}.webm", f"{c}.pad250.webm", f"{c}.pad400.opus"} <= names
    assert len(names) == 5 * len(ready)


def test_single_status_stale_loop_removes_derived_and_is_fast(data_dir, monkeypatch):
    import time

    chunks, stale, ready = _populate_stale_dir(1000)
    d = audio_store.chunk_audio_dir("doc", "eng", "voice", 1.0)
    # "Fast" is asserted as a scan count, not wall time (a loaded CI runner
    # took 3.5 s): the derived-file index is cached per directory mtime, so
    # the loop lists the directory a couple of times, not once per stale
    # chunk (500 here).
    scans = 0
    real_scandir = os.scandir

    def counting_scandir(path=".", /):
        nonlocal scans
        scans += 1
        return real_scandir(path)

    monkeypatch.setattr(audio_store.os, "scandir", counting_scandir)
    t = time.perf_counter()
    res = {c["id"]: audio_store.status(c, "doc", "eng", "voice", 1.0) for c in chunks}
    elapsed = time.perf_counter() - t
    monkeypatch.undo()
    assert scans <= 3, scans
    assert elapsed < 30.0, elapsed  # backstop only
    assert all(res[c] == "pending" for c in stale) and all(res[c] == "ready" for c in ready)
    names = {p.name for p in d.iterdir()}
    assert len(names) == 5 * len(ready)
    assert not any(n.startswith(stale[0] + ".") for n in names)


async def test_bulk_status_reused_while_the_folder_is_unchanged(data_dir, monkeypatch):
    """A whole-book readiness check is remembered per audio folder mtime +
    chunk list, so waiting/finished books cost nothing to poll; any change
    to the folder or the chunk list computes it afresh, and a folder that
    just changed (coarse file times) is not remembered at all."""
    import os
    import time
    from collections import OrderedDict

    from app.config import get_docs_dir

    (get_docs_dir() / "doc-bc").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(audio_store, "_BULK_STATUS_CACHE", OrderedDict())
    synth = _synth_response(1.0)

    async def write(cid: str, h: str) -> None:
        await audio_store.write(
            doc_id="doc-bc", chunk_id=cid, engine_id="kokoro", voice_id="v1", speed=1.0,
            synth=synth, words=[], timing_source="native", text_hash=h,
        )

    def age_folder() -> None:
        d = audio_store.chunk_audio_dir("doc-bc", "kokoro", "v1", 1.0)
        old = time.time() - 10
        os.utime(d, (old, old))

    await write("c1", "h1")
    chunks = [{"id": "c1", "text_hash": "h1"}, {"id": "c2", "text_hash": "h2"}]
    real_list = audio_store._list_ready_pairs

    # Just written: not remembered, a second look lists the folder again.
    calls = []
    monkeypatch.setattr(audio_store, "_list_ready_pairs", lambda *a: calls.append(1) or real_list(*a))
    audio_store._bulk_file_status(chunks, "doc-bc", "kokoro", "v1", 1.0)
    audio_store._bulk_file_status(chunks, "doc-bc", "kokoro", "v1", 1.0)
    assert len(calls) == 2

    # Settled: the second look is the remembered answer.
    age_folder()
    first = audio_store._bulk_file_status(chunks, "doc-bc", "kokoro", "v1", 1.0)
    assert first == {"c1": "ready", "c2": "pending"}
    assert audio_store._bulk_file_status(chunks, "doc-bc", "kokoro", "v1", 1.0) == first
    assert len(calls) == 3

    # A new part changes the folder: seen at once.
    await write("c2", "h2")
    assert audio_store._bulk_file_status(chunks, "doc-bc", "kokoro", "v1", 1.0) == {"c1": "ready", "c2": "ready"}
    assert len(calls) == 4

    # A changed chunk list (re-extraction: new text hash) is not served from it.
    age_folder()
    audio_store._bulk_file_status(chunks, "doc-bc", "kokoro", "v1", 1.0)
    changed = [{"id": "c1", "text_hash": "h1-new"}, {"id": "c2", "text_hash": "h2"}]
    assert audio_store._bulk_file_status(changed, "doc-bc", "kokoro", "v1", 1.0) == {"c1": "pending", "c2": "ready"}


def test_remove_saved_padded_opus_runs_once_and_keeps_everything_else(data_dir):
    shutdown.reset()  # an earlier test's app shutdown leaves it set; the one-off would stop at once
    d = audio_store.chunk_audio_dir("doc-x", "kokoro", "af_heart", 1.0)
    d.mkdir(parents=True)
    for name in ("c-0.opus", "c-0.json", "c-0.pad350.opus", "c-0.pad750.webm", "c-1.pad1350.opus"):
        (d / name).write_bytes(b"12345")
    assert audio_store.remove_saved_padded_opus_sync() == (2, 10)
    assert sorted(p.name for p in d.iterdir()) == ["c-0.json", "c-0.opus", "c-0.pad750.webm"]
    # Ran once: a padded copy made later (re-encode fallback) is left alone.
    (d / "c-2.pad350.opus").write_bytes(b"x")
    assert audio_store.remove_saved_padded_opus_sync() is None
    assert (d / "c-2.pad350.opus").exists()


_OLD_SIDECAR = {
    "chunk_id": "c-0", "engine_id": "kokoro", "voice_id": "af_heart", "speed": 1.0,
    "duration_s": 1.1293333333333333, "timing_source": "native",
    "words": [
        {"char_start": 0, "char_end": 7, "s": 0.015749999999999986, "e": 0.41574999999999995, "w": "PENGUIN"},
        {"char_start": 8, "char_end": 13, "s": 0.41575, "e": 1.0, "w": "BOOKS"},
    ],
    "text_hash": "abc", "degraded": False,
    "meta": {"seed": None, "gen_time_s": 0.9141631289994621, "retries": 0, "degraded": False},
}


def test_sidecar_packs_to_compact_and_unpacks_to_the_old_shape():
    packed = audio_store.pack_sidecar(_OLD_SIDECAR)
    assert len(packed) < len(json.dumps(_OLD_SIDECAR)) * 0.7
    data = json.loads(packed)
    assert data["v"] == 2 and data["words"][0] == [0, 7, 16, 416, "PENGUIN"]
    out = audio_store.unpack_sidecar(data)
    assert "v" not in out
    assert out["words"][0] == {"char_start": 0, "char_end": 7, "s": 0.016, "e": 0.416, "w": "PENGUIN"}
    assert {k: v for k, v in out.items() if k not in ("words", "duration_s", "meta")} == {
        k: v for k, v in _OLD_SIDECAR.items() if k not in ("words", "duration_s", "meta")
    }
    # An old-format file reads unchanged.
    assert audio_store.unpack_sidecar(_OLD_SIDECAR) is _OLD_SIDECAR


def test_sidecar_with_unusual_words_is_kept_verbatim():
    odd = {**_OLD_SIDECAR, "words": [{"w": "x", "s": None, "e": None, "char_start": 0, "char_end": 1}]}
    data = json.loads(audio_store.pack_sidecar(odd))
    assert "v" not in data and data["words"] == odd["words"]


def test_compact_sidecars_rewrites_old_files_once(data_dir):
    shutdown.reset()  # see test_remove_saved_padded_opus_runs_once_and_keeps_everything_else
    d = audio_store.chunk_audio_dir("doc-x", "kokoro", "af_heart", 1.0)
    d.mkdir(parents=True)
    (d / "c-0.json").write_text(json.dumps(_OLD_SIDECAR))
    (d / "c-1.json").write_text(audio_store.pack_sidecar(_OLD_SIDECAR))  # already compact
    n, before, after = audio_store.compact_sidecars_sync()
    assert n == 1 and after < before * 0.7
    assert json.loads((d / "c-0.json").read_text())["v"] == 2
    assert audio_store.read_sidecar("doc-x", "kokoro", "af_heart", 1.0, "c-0")["words"][1]["w"] == "BOOKS"
    assert not [p for p in d.iterdir() if p.suffix == ".tmp"]
    assert audio_store.compact_sidecars_sync() is None


def test_compact_sidecars_never_brings_back_a_deleted_sidecar(data_dir, monkeypatch):
    # The part is deleted (`_remove_pair`, same lock as `remove_tree`) at
    # the worst moment: after the compaction checked the file, just before
    # its rename. Unlocked, the rename put the sidecar back with no audio.
    import pathlib
    import threading

    shutdown.reset()
    d = audio_store.chunk_audio_dir("doc-x", "kokoro", "af_heart", 1.0)
    d.mkdir(parents=True)
    opath, jpath = d / "c-0.opus", d / "c-0.json"
    opath.write_bytes(b"opus")
    jpath.write_text(json.dumps(_OLD_SIDECAR))

    real_replace = pathlib.Path.replace
    deleter: list[threading.Thread] = []

    def replace(self, target):
        if not deleter:
            t = threading.Thread(target=audio_store._remove_pair, args=(opath, jpath))
            deleter.append(t)
            t.start()
            t.join(0.2)  # unlocked it finishes here, before the rename
        return real_replace(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", replace)
    audio_store.compact_sidecars_sync()
    deleter[0].join()
    assert not opath.exists() and not jpath.exists()
    assert not list(d.iterdir())


async def test_readiness_map_reports_a_ready_row_without_audio_as_pending(data_dir):
    """The files can go while the `chunk_audio` row stays (scripts/prune.sh,
    a deleted folder). `/chunks` must then agree with `synthesis_summary`
    (#61), while the states that don't need a file are passed through."""
    import aiosqlite

    ids = ["ready", "degraded", "failed", "synthesizing", "none"]
    chunks = [{"id": i, "text_hash": "h"} for i in ids]
    async with aiosqlite.connect(":memory:") as db:
        db.row_factory = aiosqlite.Row
        await db.execute("CREATE TABLE chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status)")
        await db.executemany(
            "INSERT INTO chunk_audio VALUES ('d', ?, 'kokoro', 'v', 1.0, ?)", [(i, i) for i in ids[:-1]]
        )
        got = await audio_store.readiness_map(db, "d", chunks, "kokoro", "v", 1.0)
    assert got == {
        "ready": "pending", "degraded": "pending", "failed": "failed",
        "synthesizing": "synthesizing", "none": "pending",
    }
