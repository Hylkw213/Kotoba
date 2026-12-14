"""Chaos level 5: requests that race each other on the whole app (real
scheduler, real extraction pool, the HTTP fake engine). Each test fires
the racing requests with `asyncio.gather`, in an order picked by a seeded
RNG, then lets things settle and checks the outcome is one you could get
by running the same requests one at a time, plus the shared invariants.
"""

from __future__ import annotations

import asyncio
import os
import random
from pathlib import Path

import pytest

from tests.chaos.conftest import wait_until
from tests.chaos.invariants import check_doc

pytestmark = pytest.mark.chaos

SAMPLES = Path(__file__).resolve().parents[4] / "samples"
SEEDS = list(range(int(os.environ.get("CHAOS_SEED", "1")), int(os.environ.get("CHAOS_SEED", "1")) + 3))


async def upload(client, name: str) -> str:
    r = await client.post("/api/docs", files={"file": (name, (SAMPLES / name).read_bytes())})
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    async def ready():
        d = (await client.get(f"/api/docs/{doc_id}")).json()
        return d if d["status"] in ("ready", "failed") else None

    d = await wait_until(ready, 120)
    assert d and d["status"] == "ready", d
    return doc_id


async def synthesis(client, doc_id: str) -> dict:
    return (await client.get(f"/api/docs/{doc_id}/synthesis")).json()


async def settled(client, doc_id: str, timeout: float = 120) -> dict:
    async def done():
        s = await synthesis(client, doc_id)
        return s if not s.get("pending") and not s.get("synthesizing") else None

    s = await wait_until(done, timeout)
    assert s, f"{doc_id} never settled: {await synthesis(client, doc_id)}"
    return s


async def invariants(client, doc_id: str) -> list[str]:
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    return await check_doc(client.app.state.db, doc_id, doc["engine_id"], doc["voice_id"], doc["speed"])


async def gather_shuffled(rng: random.Random, *coros):
    coros = list(coros)
    rng.shuffle(coros)
    return await asyncio.gather(*coros, return_exceptions=True)


@pytest.mark.parametrize("seed", SEEDS)
async def test_delete_and_restore_while_generating(chaos_client, seed):
    client, rng = chaos_client, random.Random(seed)
    doc_id = await upload(client, "paper.pdf")
    await client.post("/api/generation/queue", json={"doc_id": doc_id})
    await wait_until(lambda: _ready_at_least(client, doc_id, rng.randint(1, 20)), 60, 0.02)

    await client.delete(f"/api/docs/{doc_id}")
    calls_at_delete = len(client.engine.synth_calls)
    await asyncio.sleep(1.5)
    # In-flight requests may land; nothing new may start for a trashed book.
    assert len(client.engine.synth_calls) - calls_at_delete <= 3, "still generating a trashed book"
    s = await synthesis(client, doc_id) if (await client.get(f"/api/docs/{doc_id}")).status_code == 200 else None
    assert s is None, "a trashed book is still visible"

    r = await client.post(f"/api/docs/{doc_id}/restore")
    assert r.status_code == 200, r.text
    await client.post("/api/generation/queue", json={"doc_id": doc_id})
    s = await settled(client, doc_id)
    assert s["ready"] + s["degraded"] == s["total"], s
    assert not await invariants(client, doc_id)


async def _ready_at_least(client, doc_id, n):
    s = await synthesis(client, doc_id)
    return (s.get("ready") or 0) >= n


@pytest.mark.parametrize("seed", SEEDS)
async def test_voice_change_mid_generation(chaos_client, seed):
    client, rng = chaos_client, random.Random(seed)
    doc_id = await upload(client, "paper.pdf")
    await client.post("/api/generation/queue", json={"doc_id": doc_id})
    await wait_until(lambda: _ready_at_least(client, doc_id, rng.randint(1, 30)), 60, 0.02)

    results = await gather_shuffled(
        rng,
        client.patch(f"/api/docs/{doc_id}/settings", json={"voice_id": "v1"}),
        client.patch(f"/api/docs/{doc_id}/settings", json={"voice_id": "af_heart"}),
        client.patch(f"/api/docs/{doc_id}/settings", json={"voice_id": "v1"}),
    )
    assert all(not isinstance(r, Exception) and r.status_code == 200 for r in results), results
    final_voice = (await client.get(f"/api/docs/{doc_id}")).json()["voice_id"]
    s = await settled(client, doc_id)
    assert s["voice_id"] == final_voice
    assert s["ready"] + s["degraded"] == s["total"], s
    assert not await invariants(client, doc_id)


@pytest.mark.parametrize("seed", SEEDS)
async def test_queue_operations_racing(chaos_client, seed):
    client, rng = chaos_client, random.Random(seed)
    docs = [await upload(client, n) for n in ("outline.epub", "outline-plain.epub", "outline-notoc.epub", "outline.pdf")]
    ops = []
    for _ in range(40):
        kind = rng.choice(["queue", "queue_at", "dequeue", "batch", "order"])
        d = rng.choice(docs)
        if kind == "queue":
            ops.append(client.post("/api/generation/queue", json={"doc_id": d}))
        elif kind == "queue_at":
            ops.append(client.post("/api/generation/queue", json={"doc_id": d, "position": rng.randint(0, 3)}))
        elif kind == "dequeue":
            ops.append(client.delete(f"/api/generation/queue/{d}"))
        elif kind == "batch":
            ops.append(client.post("/api/generation/queue/batch", json={"doc_ids": rng.sample(docs, 2)}))
        else:
            ops.append(client.post("/api/generation/order", json={"doc_ids": rng.sample(docs, len(docs))}))
    results = await gather_shuffled(rng, *ops)
    errors = [r for r in results if isinstance(r, Exception) or r.status_code >= 500]
    assert not errors, errors

    rows = await client.app.state.db.execute_fetchall(
        "SELECT id, queue_position, background_synthesis FROM documents WHERE deleted_at IS NULL"
    )
    queued = sorted(r["queue_position"] for r in rows if r["background_synthesis"])
    assert queued == list(range(len(queued))), f"queue positions not 0..n-1: {[dict(r) for r in rows]}"
    state = (await client.get("/api/generation")).json()
    assert [i["doc_id"] for i in state["items"]] == [
        r["id"] for r in sorted((r for r in rows if r["background_synthesis"]), key=lambda r: r["queue_position"])
    ]


@pytest.mark.parametrize("seed", SEEDS)
async def test_reextract_while_generating(chaos_client, seed):
    client, rng = chaos_client, random.Random(seed)
    doc_id = await upload(client, "outline.epub")
    await client.post("/api/generation/queue", json={"doc_id": doc_id})
    await wait_until(lambda: _ready_at_least(client, doc_id, rng.randint(1, 8)), 60, 0.02)
    r = await client.post(f"/api/docs/{doc_id}/reextract", json={})
    assert r.status_code in (202, 409), r.text

    async def ready():
        d = (await client.get(f"/api/docs/{doc_id}")).json()
        return d if d["status"] in ("ready", "failed") else None

    assert (await wait_until(ready, 120))["status"] == "ready"
    await client.post("/api/generation/queue", json={"doc_id": doc_id})
    s = await settled(client, doc_id)
    assert s["ready"] + s["degraded"] == s["total"], s
    assert not await invariants(client, doc_id)


@pytest.mark.parametrize("seed", SEEDS)
async def test_position_updates_racing(chaos_client, seed):
    client, rng = chaos_client, random.Random(seed)
    doc_id = await upload(client, "outline.epub")
    chunks = (await client.get(f"/api/docs/{doc_id}/chunks")).json()
    sentence_ids = [sid for c in (chunks if isinstance(chunks, list) else chunks["chunks"]) for sid in c["sentence_ids"]]
    picks = [rng.choice(sentence_ids) for _ in range(20)]
    results = await gather_shuffled(
        rng, *[client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": s}) for s in picks]
    )
    assert all(not isinstance(r, Exception) and r.status_code == 200 for r in results), results
    final = (await client.get(f"/api/docs/{doc_id}")).json()["position_sentence_id"]
    assert final in picks


@pytest.mark.parametrize("seed", SEEDS)
async def test_export_while_deleting(chaos_client, seed):
    client, rng = chaos_client, random.Random(seed)
    doc_id = await upload(client, "outline.epub")
    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await asyncio.sleep(rng.uniform(0, 1.5))
    await client.delete(f"/api/docs/{doc_id}")

    async def finished():
        j = (await client.get(f"/api/jobs/{job_id}")).json()
        return j if j.get("status") in ("done", "failed", "cancelled") else None

    job = await wait_until(finished, 90)
    assert job, f"export job stuck after its book was deleted: {(await client.get(f'/api/jobs/{job_id}')).json()}"
    from app.config import get_data_dir

    leftovers = [str(p) for p in get_data_dir().rglob("*.tmp")] + [str(p) for p in get_data_dir().rglob("*.part")]
    assert not leftovers, leftovers
