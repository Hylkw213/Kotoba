"""`POST .../audio/bundle`: many chunks in one response for the phone's
download. Each part must be byte-for-byte what the `.opus` route serves,
with the `.json` route's meta, and not-ready parts must say pending /
failed like those routes' 404 / 410."""

from __future__ import annotations

import json
import shutil
import struct

import pytest

from app.config import get_docs_dir
from app.services import audio_store
from tests.test_audio_router_webm import CHUNK, DOC_ID, _seed_doc, _write_ready_audio

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")

URL = f"/api/docs/{DOC_ID}/audio/bundle?e=kokoro&v=af_heart"
OTHER = {"id": "chunk-00001", "text": "Second one", "text_hash": "hash-2"}
FAILED = {"id": "chunk-00002", "text": "Third one", "text_hash": "hash-3"}


def parse(body: bytes) -> list[tuple[dict, bytes, bytes]]:
    out, i = [], 0
    while i < len(body):
        (n,) = struct.unpack(">I", body[i : i + 4])
        head = json.loads(body[i + 4 : i + 4 + n])
        i += 4 + n
        audio = body[i : i + head["audio"]]
        i += head["audio"]
        meta = body[i : i + head["meta"]]
        i += head["meta"]
        out.append((head, audio, meta))
    return out


async def _seed_three(client):
    await _seed_doc(client)
    (get_docs_dir() / DOC_ID / "chunks.json").write_text(json.dumps([CHUNK, OTHER, FAILED]))
    await _write_ready_audio(duration_s=1.0)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, FAILED["id"], "kokoro", "af_heart", 1.0, "failed", error="boom"
    )


async def test_bundle_matches_the_single_part_routes(client):
    await _seed_three(client)
    ids = [CHUNK["id"], OTHER["id"], FAILED["id"], "chunk-99999"]
    r = await client.post(URL, json={"chunk_ids": ids})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-kotoba-bundle")
    parts = parse(r.content)
    assert [h["id"] for h, _, _ in parts] == ids
    assert [h["status"] for h, _, _ in parts] == ["ready", "pending", "failed", "failed"]
    assert parts[2][0]["error"] == "boom"

    head, audio, meta = parts[0]
    single = await client.get(f"/api/docs/{DOC_ID}/audio/{CHUNK['id']}.opus?e=kokoro&v=af_heart&s=1.0")
    words = await client.get(f"/api/docs/{DOC_ID}/audio/{CHUNK['id']}.json?e=kokoro&v=af_heart&s=1.0")
    assert audio == single.content
    assert json.loads(meta) == words.json()
    assert json.loads(meta)["playback_duration_s"] > 1.0  # the trailing pause


async def test_bundle_pads_cold_parts_once_and_caches_them(client):
    await _seed_three(client)
    r1 = await client.post(URL, json={"chunk_ids": [CHUNK["id"]]})
    padded = list((get_docs_dir() / DOC_ID).rglob("*.pad*.opus"))
    assert len(padded) == 1
    r2 = await client.post(URL, json={"chunk_ids": [CHUNK["id"]]})
    assert parse(r1.content)[0][1] == parse(r2.content)[0][1] == padded[0].read_bytes()


async def test_bundle_404_for_missing_document(client):
    r = await client.post(
        "/api/docs/doc-nope/audio/bundle?e=kokoro&v=af_heart", json={"chunk_ids": ["chunk-00000"]}
    )
    assert r.status_code == 404


async def test_bundle_limits_its_size(client):
    await _seed_three(client)
    r = await client.post(URL, json={"chunk_ids": [f"chunk-{i:05d}" for i in range(201)]})
    assert r.status_code == 422
