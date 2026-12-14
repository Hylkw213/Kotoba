"""Chaos level 3 (in-process part): an extraction worker process dies
(OOM killer, a pdfium segfault) and the api has to keep importing books."""

from __future__ import annotations

import asyncio
import os
import signal
import time
from pathlib import Path

import pytest

from app.services import extraction

pytestmark = pytest.mark.chaos

SAMPLE = Path(__file__).resolve().parents[4] / "samples" / "outline.epub"


async def _upload_and_wait(client, timeout=120.0) -> dict:
    r = await client.post("/api/docs", files={"file": ("outline.epub", SAMPLE.read_bytes(), "application/epub+zip")})
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        doc = (await client.get(f"/api/docs/{doc_id}")).json()
        if doc["status"] in ("ready", "failed", "error"):
            return doc
        await asyncio.sleep(0.1)
    raise TimeoutError(doc_id)


@pytest.mark.xfail(strict=False, reason="known: F-3 broken extraction pool (docs/chaos-findings-2026-12-14.md)")
async def test_imports_keep_working_after_a_worker_dies(client):
    await worker_death_scenario(client)


async def worker_death_scenario(client):
    first = await _upload_and_wait(client)
    assert first["status"] == "ready", first

    pool = extraction.get_pool()
    pids = list(pool._processes)  # noqa: SLF001 - the point is to kill one
    assert pids, "no live extraction workers"
    os.kill(pids[0], signal.SIGKILL)
    await asyncio.sleep(0.5)

    second = await _upload_and_wait(client)
    third = await _upload_and_wait(client)
    assert (second["status"], third["status"]) == ("ready", "ready"), (
        f"after one worker died: second={second['status']} {second.get('error')!r}, "
        f"third={third['status']} {third.get('error')!r}"
    )
