"""`GZipMiddleware(minimum_size=1024)` (see `app/main.py`): a large JSON
response (`/api/docs/{id}/chunks`) gets gzip-compressed when the client
asks for it and decodes back to identical JSON either way; an `.opus`
response is excluded by content-type regardless of size; and the
never-ending SSE stream (`/api/docs/{id}/events`) still streams unbuffered
with the middleware installed -- it's excluded by content-type
(`text/event-stream`, Starlette's `GZipMiddleware.DEFAULT_EXCLUDED_
CONTENT_TYPES`) same as `audio/*`.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time

import httpx
import pytest

from app.services import audio_store
from tests.conftest import PAPER_PDF, read_sse


async def _poll_ready(client: httpx.AsyncClient, doc_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"/api/docs/{doc_id}")
        doc = r.json()
        if doc["status"] in ("ready", "failed"):
            return doc
        await asyncio.sleep(0.2)
    raise TimeoutError(f"document {doc_id} did not finish extracting in {timeout}s")


async def test_chunks_gzip_with_accept_encoding_identical_without(client):
    with PAPER_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("paper.pdf", f, "application/pdf")})
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    doc = await _poll_ready(client, doc_id)
    assert doc["status"] == "ready", doc

    r_gzip = await client.get(f"/api/docs/{doc_id}/chunks", headers={"accept-encoding": "gzip"})
    assert r_gzip.status_code == 200
    assert r_gzip.headers.get("content-encoding") == "gzip"
    gzip_body = r_gzip.json()
    assert len(gzip_body["chunks"]) > 0

    r_identity = await client.get(f"/api/docs/{doc_id}/chunks", headers={"accept-encoding": "identity"})
    assert r_identity.status_code == 200
    assert "content-encoding" not in r_identity.headers
    identity_body = r_identity.json()

    assert gzip_body == identity_body


def _real_opus(seconds: float = 2.0) -> bytes:
    """A real Ogg/Opus tone: serving a chunk pads it with trailing silence
    (`audio_store.ensure_padded`), which parses the stream, so fake bytes no
    longer get through."""
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000",
         "-t", str(seconds), "-c:a", "libopus", "-b:a", "48k", "-ac", "1", "-ar", "24000", "-f", "ogg", "pipe:1"],
        capture_output=True, check=True,
    ).stdout


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")
async def test_opus_response_not_gzip_encoded(client):
    """A ready `.opus` chunk is `audio/ogg` -- `GZipMiddleware` excludes
    `audio/*` by content-type (see `app/main.py`'s comment on the
    middleware), so it must never come back `content-encoding: gzip` even
    though gzip is requested and the body clears `minimum_size`."""
    with PAPER_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("paper.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    doc = await _poll_ready(client, doc_id)
    assert doc["status"] == "ready", doc

    r = await client.get(f"/api/docs/{doc_id}/chunks")
    chunk = r.json()["chunks"][0]

    # Write the sidecar directly (bypassing a real engine) -- same pattern
    # as `test_documents.py::test_reextract_preserves_cached_audio_
    # for_unchanged_chunk_text`. The tone is well past `minimum_size=1024`
    # so a passing test proves content-type exclusion, not just smallness.
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", "af_heart", 1.0)
    d.mkdir(parents=True, exist_ok=True)
    opus = _real_opus()
    assert len(opus) > 4096
    (d / f"{chunk['id']}.opus").write_bytes(opus)
    (d / f"{chunk['id']}.json").write_text(
        json.dumps(
            {
                "chunk_id": chunk["id"],
                "engine_id": "kokoro",
                "voice_id": "af_heart",
                "speed": 1.0,
                "duration_s": 1.0,
                "timing_source": "none",
                "words": [],
                "text_hash": chunk["text_hash"],
                "degraded": False,
                "meta": {"degraded": False},
            }
        ),
        encoding="utf-8",
    )
    assert audio_store.status(chunk, doc_id, "kokoro", "af_heart", 1.0) == "ready"

    r = await client.get(
        f"/api/docs/{doc_id}/audio/{chunk['id']}.opus",
        params={"e": "kokoro", "v": "af_heart", "s": "1.0"},
        headers={"accept-encoding": "gzip"},
    )
    assert r.status_code == 200
    assert r.headers.get("content-type", "").startswith("audio/")
    assert "content-encoding" not in r.headers
    # Served padded (so not byte-equal to the file), but still plain Ogg.
    assert r.content.startswith(b"OggS")
    assert len(r.content) >= len(opus)


async def test_sse_stream_still_unbuffered_with_gzip_middleware_installed(client):
    """`text/event-stream` is also excluded from `GZipMiddleware` by
    content-type -- confirms the never-ending `/api/docs/{id}/events`
    stream still streams events as they arrive (not buffered/hung waiting
    for a response that never completes) with the middleware in the
    pipeline. See `tests/conftest.py::read_sse` for why this drives the
    ASGI app directly rather than `httpx.AsyncClient`."""
    with PAPER_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("paper.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]

    status, events = await read_sse(
        client.app,
        f"/api/docs/{doc_id}/events",
        stop_events={"extract.done", "extract.failed"},
        timeout=30.0,
    )
    assert status == 200
    seen = [e for e, _ in events]
    assert "extract.done" in seen, events
