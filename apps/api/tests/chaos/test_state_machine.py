"""Chaos: long random sequences of user actions against the whole app
(real scheduler, extraction pool, HTTP fake engine), checked after every
step against a small model of what must be true.

Each run is a seeded sequence of `STEPS` actions picked from: upload,
trash, restore, re-extract, queue (end / position), dequeue, reorder,
voice and speed changes, title/author edits, position updates, bookmarks
(add/delete), collections (create/add/remove/delete), exports
(start/cancel) and audio-mode changes.

The model tracks what the user set and expects the api to report exactly
that: which books are live and which are in the trash, each book's voice,
speed, title, author and position, its bookmarks (which also come back on
restore), collection counts, and a generation queue that only ever holds
live books, with positions 0..n-1. No request may answer 5xx. Every
`SETTLE_EVERY` steps and at the end, generation is allowed to catch up
and every book's audio goes through `invariants.check_doc`.

A failure prints the seed and the full action log; replay with
`CHAOS_SEED=<seed> CHAOS_SEEDS=1`.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import pytest

from app.services import generation
from tests.chaos.conftest import wait_until
from tests.chaos.invariants import check_doc

pytestmark = pytest.mark.chaos

SAMPLES = Path(__file__).resolve().parents[4] / "samples"
BOOKS = ["outline.epub", "outline-plain.epub", "outline.pdf", "outline-notoc.epub"]
BASE = int(os.environ.get("CHAOS_SEED", "1"))
SEEDS = list(range(BASE, BASE + int(os.environ.get("CHAOS_SEEDS", "4"))))
STEPS = int(os.environ.get("CHAOS_STEPS", "70"))
SETTLE_EVERY = 25
STRICT = os.environ.get("CHAOS_STRICT") == "1"
VOICES = ["af_heart", "v1"]
SPEEDS = [0.75, 1.0, 1.25, 1.5, 2.0]
NAMES = ["Ünïcødé ✓", "  spaced  ", "Mrs. O'Neill — vol. 2", "日本語のタイトル", "a" * 200, "x"]


@dataclass
class Book:
    id: str
    sentences: list[str]
    trashed: bool = False
    voice: str = "af_heart"
    speed: float = 1.0
    title: str | None = None
    author: str | None = None
    position: str | None = None
    bookmarks: set[str] = field(default_factory=set)


@dataclass
class Model:
    books: dict[str, Book] = field(default_factory=dict)
    collections: dict[str, set[str]] = field(default_factory=dict)
    exports: list[str] = field(default_factory=list)

    def live(self) -> list[Book]:
        return [b for b in self.books.values() if not b.trashed]

    def trashed(self) -> list[Book]:
        return [b for b in self.books.values() if b.trashed]


class _StampedLog(list):
    def append(self, item: str) -> None:
        super().append(f"{datetime.datetime.now(datetime.UTC).strftime('%H:%M:%S.%f')[:-3]} {item}")


class Run:
    def __init__(self, client, seed: int) -> None:
        self.c = client
        self.seed = seed
        self.rng = random.Random(seed)
        self.m = Model()
        self.log: list[str] = _StampedLog()
        self.problems: list[str] = []

    # -- plumbing ---------------------------------------------------------

    async def req(self, method: str, url: str, **kw):
        r = await self.c.request(method, url, **kw)
        if r.status_code >= 500:
            self.problems.append(f"{method} {url} -> {r.status_code}: {r.text[:300]}")
        return r

    async def wait_ready(self, doc_id: str, timeout: float = 120) -> dict | None:
        async def ready():
            r = await self.c.get(f"/api/docs/{doc_id}")
            if r.status_code != 200:
                return None
            d = r.json()
            return d if d["status"] in ("ready", "failed") else None

        return await wait_until(ready, timeout, 0.05)

    async def sentences_of(self, doc_id: str) -> list[str]:
        chunks = (await self.c.get(f"/api/docs/{doc_id}/chunks")).json()
        chunks = chunks if isinstance(chunks, list) else chunks.get("chunks", [])
        return [s for ch in chunks for s in ch["sentence_ids"]]

    def pick_live(self) -> Book | None:
        live = self.m.live()
        return self.rng.choice(live) if live else None

    # -- actions --------------------------------------------------------------

    async def upload(self):
        if len(self.m.books) >= 6:
            return await self.queue()
        name = self.rng.choice(BOOKS)
        r = await self.req("POST", "/api/docs", files={"file": (name, (SAMPLES / name).read_bytes())})
        if r.status_code != 201:
            self.problems.append(f"upload {name}: {r.status_code} {r.text[:200]}")
            return
        doc_id = r.json()["id"]
        d = await self.wait_ready(doc_id)
        if not d or d["status"] != "ready":
            self.problems.append(f"upload {name}: never ready ({d})")
            return
        self.m.books[doc_id] = Book(doc_id, await self.sentences_of(doc_id), voice=d["voice_id"], speed=d["speed"])
        self.log.append(f"upload {name} -> {doc_id}")

    async def trash(self):
        b = self.pick_live()
        if b:
            r = await self.req("DELETE", f"/api/docs/{b.id}")
            if r.status_code == 204:
                b.trashed = True
            self.log.append(f"trash {b.id} -> {r.status_code}")

    async def restore(self):
        t = self.m.trashed()
        if t:
            b = self.rng.choice(t)
            r = await self.req("POST", f"/api/docs/{b.id}/restore")
            if r.status_code == 200:
                b.trashed = False
            self.log.append(f"restore {b.id} -> {r.status_code}")

    async def reextract(self):
        b = self.pick_live()
        if b:
            r = await self.req("POST", f"/api/docs/{b.id}/reextract", json={})
            self.log.append(f"reextract {b.id} -> {r.status_code}")
            if r.status_code == 202:
                d = await self.wait_ready(b.id)
                if not d or d["status"] != "ready":
                    self.problems.append(f"reextract {b.id}: never ready again ({d and d['status']})")
                b.sentences = await self.sentences_of(b.id)
                # a position the new text no longer has is cleared (by design)
                if b.position is not None and b.position not in b.sentences:
                    b.position = None

    async def queue(self):
        b = self.pick_live()
        if b:
            body = {"doc_id": b.id}
            if self.rng.random() < 0.4:
                body["position"] = self.rng.randint(0, 4)
            r = await self.req("POST", "/api/generation/queue", json=body)
            self.log.append(f"queue {body} -> {r.status_code}")

    async def dequeue(self):
        b = self.pick_live()
        if b:
            r = await self.req("DELETE", f"/api/generation/queue/{b.id}")
            self.log.append(f"dequeue {b.id} -> {r.status_code}")

    async def reorder(self):
        ids = [b.id for b in self.m.live()]
        self.rng.shuffle(ids)
        r = await self.req("POST", "/api/generation/order", json={"doc_ids": ids})
        self.log.append(f"reorder {ids} -> {r.status_code}")

    async def set_voice(self):
        b = self.pick_live()
        if b:
            v = self.rng.choice(VOICES)
            r = await self.req("PATCH", f"/api/docs/{b.id}/settings", json={"voice_id": v})
            if r.status_code == 200:
                b.voice = v
            self.log.append(f"voice {b.id} {v} -> {r.status_code}")

    async def set_speed(self):
        b = self.pick_live()
        if b:
            s = self.rng.choice(SPEEDS)
            r = await self.req("PATCH", f"/api/docs/{b.id}/settings", json={"speed": s})
            if r.status_code == 200:
                b.speed = s
            self.log.append(f"speed {b.id} {s} -> {r.status_code}")

    async def set_details(self):
        b = self.pick_live()
        if b:
            field_name = self.rng.choice(["title", "author"])
            value = self.rng.choice(NAMES)
            r = await self.req("PATCH", f"/api/docs/{b.id}/details", json={field_name: value})
            if r.status_code == 200:
                setattr(b, field_name, r.json()[field_name])  # the api may trim; take what it stored
            self.log.append(f"details {b.id} {field_name}={value!r} -> {r.status_code}")

    async def set_position(self):
        b = self.pick_live()
        if b and b.sentences:
            s = self.rng.choice(b.sentences)
            r = await self.req("PUT", f"/api/docs/{b.id}/position", json={"position_sentence_id": s})
            if r.status_code == 200:
                b.position = s
            self.log.append(f"position {b.id} {s} -> {r.status_code}")

    async def add_bookmark(self):
        b = self.pick_live()
        if b and b.sentences:
            s = self.rng.choice(b.sentences)
            r = await self.req("POST", f"/api/docs/{b.id}/bookmarks", json={"sentence_id": s})
            if r.status_code == 201:
                b.bookmarks.add(r.json()["id"])
            self.log.append(f"bookmark+ {b.id} {s} -> {r.status_code}")

    async def delete_bookmark(self):
        b = self.pick_live()
        if b and b.bookmarks:
            bm = self.rng.choice(sorted(b.bookmarks))
            r = await self.req("DELETE", f"/api/bookmarks/{bm}")
            if r.status_code == 204:
                b.bookmarks.discard(bm)
            self.log.append(f"bookmark- {bm} -> {r.status_code}")

    async def collection(self):
        kind = self.rng.choice(["create", "add", "add", "remove", "delete"])
        if kind == "create" or not self.m.collections:
            r = await self.req("POST", "/api/collections", json={"name": self.rng.choice(NAMES)})
            if r.status_code == 201:
                self.m.collections[r.json()["id"]] = set()
            self.log.append(f"collection create -> {r.status_code}")
            return
        cid = self.rng.choice(sorted(self.m.collections))
        b = self.pick_live()
        if kind == "add" and b:
            r = await self.req("PUT", f"/api/collections/{cid}/items/{b.id}")
            if r.status_code == 200:
                self.m.collections[cid].add(b.id)
        elif kind == "remove" and b:
            r = await self.req("DELETE", f"/api/collections/{cid}/items/{b.id}")
            if r.status_code == 200:
                self.m.collections[cid].discard(b.id)
        elif kind == "delete":
            r = await self.req("DELETE", f"/api/collections/{cid}")
            if r.status_code == 204:
                del self.m.collections[cid]
        else:
            return
        self.log.append(f"collection {kind} {cid} {b.id if b else ''} -> {r.status_code}")

    async def export(self):
        if self.m.exports and self.rng.random() < 0.4:
            job = self.rng.choice(self.m.exports)
            r = await self.req("POST", f"/api/exports/{job}/cancel")
            self.log.append(f"export cancel {job} -> {r.status_code}")
            return
        b = self.pick_live()
        if b:
            r = await self.req("POST", f"/api/docs/{b.id}/exports", json={"format": self.rng.choice(["m4b", "mp3"])})
            if r.status_code == 202:
                self.m.exports.append(r.json()["job_id"])
            self.log.append(f"export {b.id} -> {r.status_code}")

    async def audio_mode(self):
        b = self.pick_live()
        if b:
            mode = self.rng.choice(["stream", "save", "full"])
            r = await self.req("POST", f"/api/docs/{b.id}/audio-mode", json={"mode": mode})
            self.log.append(f"audio-mode {b.id} {mode} -> {r.status_code}")

    ACTIONS: ClassVar[dict[str, int]] = {
        "upload": 3, "trash": 2, "restore": 2, "reextract": 1, "queue": 4, "dequeue": 2, "reorder": 1,
        "set_voice": 2, "set_speed": 2, "set_details": 2, "set_position": 2, "add_bookmark": 3,
        "delete_bookmark": 2, "collection": 3, "export": 1, "audio_mode": 1,
    }

    # -- checks ---------------------------------------------------------------

    async def check(self, step: int) -> None:
        tag = f"after step {step} ({self.log[-1] if self.log else '-'})"
        docs = (await self.req("GET", "/api/docs")).json()
        docs = docs if isinstance(docs, list) else docs.get("items", docs.get("docs", []))
        live_ids = {d["id"] for d in docs}
        want_live = {b.id for b in self.m.live()}
        if live_ids != want_live:
            self.problems.append(f"{tag}: live books {sorted(live_ids)} != model {sorted(want_live)}")
        trash = {d["id"] for d in (await self.req("GET", "/api/docs/trash")).json()}
        want_trash = {b.id for b in self.m.trashed()}
        if trash != want_trash:
            self.problems.append(f"{tag}: trash {sorted(trash)} != model {sorted(want_trash)}")

        by_id = {d["id"]: d for d in docs}
        for b in self.m.live():
            d = by_id.get(b.id)
            if not d:
                continue
            for key, want in (("voice_id", b.voice), ("speed", b.speed), ("position_sentence_id", b.position)):
                if d.get(key) != want:
                    self.problems.append(f"{tag}: {b.id}.{key} = {d.get(key)!r}, model {want!r}")
            for key in ("title", "author"):
                want = getattr(b, key)
                if want is not None and d.get(key) != want:
                    self.problems.append(f"{tag}: {b.id}.{key} = {d.get(key)!r}, model {want!r}")
            bms = (await self.req("GET", f"/api/docs/{b.id}/bookmarks")).json()
            ids = {x["id"] for x in bms} if isinstance(bms, list) else set()
            if ids != b.bookmarks:
                self.problems.append(f"{tag}: {b.id} bookmarks {sorted(ids)} != model {sorted(b.bookmarks)}")

        cols = {c["id"]: c for c in (await self.req("GET", "/api/collections")).json()}
        if set(cols) != set(self.m.collections):
            self.problems.append(f"{tag}: collections {sorted(cols)} != model {sorted(self.m.collections)}")
        for cid, members in self.m.collections.items():
            want = len([d for d in members if d in want_live])
            if cid in cols and cols[cid]["book_count"] != want:
                self.problems.append(f"{tag}: collection {cid} counts {cols[cid]['book_count']}, model {want}")

        gen = (await self.req("GET", "/api/generation")).json()
        queued = [i["doc_id"] for i in gen.get("items", [])]
        stray = [q for q in queued if q not in want_live]
        if stray:
            self.problems.append(f"{tag}: queue holds books that aren't live: {stray}")
        if len(queued) != len(set(queued)):
            self.problems.append(f"{tag}: a book is queued twice: {queued}")
        # Under the queue lock: the app's readers share its one connection,
        # so a mutator halfway through renumbering is visible to them.
        async with generation._queue_lock(self.c.app):
            rows = await self.c.app.state.db.execute_fetchall(
                # trashed books keep their place (hidden), so a restore puts them back
                "SELECT id, queue_position FROM documents WHERE queue_position IS NOT NULL ORDER BY queue_position"
            )
        positions = [r["queue_position"] for r in rows]
        if positions != list(range(len(positions))):
            self.problems.append(f"{tag}: queue positions {positions} aren't 0..n-1")

    async def settle_and_check_audio(self, step: int) -> None:
        """Waits until nothing is generating (no scheduler job running, no
        export active, the queue done or idle), then checks every live
        book's audio. A part still marked `synthesizing` then has no job
        behind it: on a trashed book that's harmless (the job was told to
        drop its result; nothing reads the row while it's in the trash),
        one an export left behind is F-11, anything else is a problem."""

        async def quiet_once() -> bool:
            if any(j["how"] == "running" for k, js in self.trace.items() if k[0] != "status" for j in js):
                return False
            if (await self.c.get("/api/exports")).json():
                return False
            gen = (await self.c.get("/api/generation")).json()
            return not gen.get("active_doc_id") and not gen.get("remaining_total")

        async def idle() -> bool:
            # twice, a beat apart: a queued book can start right after one look
            if not await quiet_once():
                return False
            await asyncio.sleep(0.3)
            return await quiet_once()

        if not await wait_until(idle, 90, 0.1):
            self.problems.append(f"after step {step}: generation never went idle in 90 s")
            return

        rows = await self.c.app.state.db.execute_fetchall(
            "SELECT doc_id, chunk_id, voice_id FROM chunk_audio WHERE status = 'synthesizing'"
        )
        trashed = {b.id for b in self.m.trashed()}
        ignore: dict[str, set[str]] = {}
        for r in rows:
            if r["doc_id"] in trashed:
                continue
            writes = self.trace.get(("status", r["doc_id"], r["chunk_id"], r["voice_id"]), [])
            last = writes[-1]["how"] if writes else "?"
            if " by export." in last and not STRICT:
                ignore.setdefault(r["doc_id"], set()).add(r["chunk_id"])
                continue
            history = [w["how"] for w in writes] + [
                j["how"] for j in self.trace.get(("marks", r["doc_id"]), [])
            ]
            self.problems.append(
                f"after step {step}: {r['doc_id']}/{r['chunk_id']}/{r['voice_id']} still 'synthesizing' "
                f"with nothing running; its history: {history}"
            )

        for b in self.m.live():
            d = (await self.c.get(f"/api/docs/{b.id}")).json()
            found = await check_doc(
                self.c.app.state.db, b.id, d["engine_id"], d["voice_id"], 1.0,
                require_complete=False, ignore=frozenset(ignore.get(b.id, ())),
            )
            for p in found:
                self.problems.append(f"audio after step {step}: {b.id}: {p}")


def _caller(depth: int = 2) -> str:
    f = sys._getframe(depth)
    return f"{Path(f.f_code.co_filename).stem}.{f.f_code.co_name}:{f.f_lineno}"


def _trace(client) -> tuple[dict, object]:
    """Records, for the failure message and for `settle_and_check_audio`:
    each scheduler job (running / returned / raised), every chunk status
    write with the function that made it, and every stop/resume of a
    document in the scheduler."""
    trace: dict = {}
    sched = client.app.state.scheduler
    runner = sched._runner
    original_run_job = runner.run_job

    async def run_job(instance_id, job, reserved):
        entry = {"how": "running"}
        trace.setdefault((job["doc"]["id"], job["chunk"]["id"], job["voice_id"]), []).append(entry)
        try:
            await original_run_job(instance_id, job, reserved)
            entry["how"] = "returned" + (" (book stopped)" if job["doc"]["id"] in sched._deleted_docs else "")
        except BaseException as exc:
            entry["how"] = f"raised {type(exc).__name__}"
            raise

    runner.run_job = run_job

    from app.services import audio_store

    real_set_status = audio_store.set_status

    async def set_status(db, doc_id, chunk_id, engine_id, voice_id, speed, new_status, **kw):
        trace.setdefault(("status", doc_id, chunk_id, voice_id), []).append(
            {"how": f"{new_status} by {_caller()}"}
        )
        return await real_set_status(db, doc_id, chunk_id, engine_id, voice_id, speed, new_status, **kw)

    audio_store.set_status = set_status

    def make(name):
        real = getattr(sched, name)

        def mark(doc_id):
            trace.setdefault(("marks", doc_id), []).append({"how": f"{name} by {_caller()}"})
            return real(doc_id)

        return mark

    for name in ("stop_document", "resume_document"):
        setattr(sched, name, make(name))
    return trace, lambda: setattr(audio_store, "set_status", real_set_status)


@pytest.mark.parametrize("seed", SEEDS)
async def test_random_user_sessions(chaos_client, seed):
    run = Run(chaos_client, seed)
    run.trace, untrace = _trace(chaos_client)
    try:
        await _session(run)
    finally:
        untrace()


async def _session(run: Run) -> None:
    names = list(Run.ACTIONS)
    weights = [Run.ACTIONS[n] for n in names]
    await run.upload()
    for step in range(STEPS):
        action = run.rng.choices(names, weights)[0]
        await getattr(run, action)()
        await run.check(step)
        if step % SETTLE_EVERY == SETTLE_EVERY - 1:
            await run.settle_and_check_audio(step)
        if run.problems:
            break
        await asyncio.sleep(run.rng.choice([0, 0, 0.05, 0.3]))
    if not run.problems:
        await run.settle_and_check_audio(STEPS)
    assert not run.problems, (
        f"seed {run.seed} (replay: CHAOS_SEED={run.seed} CHAOS_SEEDS=1)\n" + "\n".join(run.problems[:15])
        + "\n\nlog:\n" + "\n".join(run.log)
    )
