"""Listening stats: session upsert (no double counting), aggregation, finished
tracking, streak, clear, and the v27 migration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app import db as dbmod
from tests.dbwrite import write


async def add_doc(client, doc_id="d1", title="Book One"):
    await write(
        client.app.state.db,
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (doc_id, title, "f.pdf", "ready", "now"),
    )


def iso(days_ago=0, hour=12):
    d = datetime.now(UTC).replace(hour=hour, minute=0, second=0, microsecond=0) - timedelta(days=days_ago)
    return d.isoformat()


def sess(sid, doc="d1", days_ago=0, listened=600, content=900, **kw):
    start = iso(days_ago)
    end = (datetime.fromisoformat(start) + timedelta(seconds=listened)).isoformat()
    return dict(id=sid, document_id=doc, device="desktop", started_at=start, ended_at=end,
                listened_s=listened, content_s=content, **kw)


async def test_upsert_is_idempotent_and_grows(client):
    await add_doc(client)
    assert (await client.post("/api/stats/sessions", json=sess("session-0001", listened=60))).status_code == 201
    r = await client.post("/api/stats/sessions", json=sess("session-0001", listened=120))
    assert r.status_code == 200 and r.json()["updated"] is True
    # A stale repost (shorter, earlier end) is ignored.
    r = await client.post("/api/stats/sessions", json=sess("session-0001", listened=30))
    assert r.json()["updated"] is False
    s = (await client.get("/api/stats")).json()
    assert s["total_listened_s"] == 120


async def test_validation(client):
    await add_doc(client)
    bad = sess("session-0002")
    bad["device"] = "toaster"
    assert (await client.post("/api/stats/sessions", json=bad)).status_code == 422
    missing = sess("session-0003", doc="nope")
    assert (await client.post("/api/stats/sessions", json=missing)).status_code == 404
    ok = sess("session-0004")
    ok["device"] = "phone:abc123"
    assert (await client.post("/api/stats/sessions", json=ok)).status_code == 201
    await add_doc(client, "d2")
    other = sess("session-0004", doc="d2")
    assert (await client.post("/api/stats/sessions", json=other)).status_code == 409
    assert (await client.get("/api/stats?from=2026-02-01&to=2026-01-01")).status_code == 422
    assert (await client.get("/api/stats?from=nope")).status_code == 422


async def test_a_range_at_the_edge_of_the_calendar(client):
    for query in ("to=0001-01-01", "from=9999-12-30&to=9999-12-31", "from=0001-01-01&to=0001-01-02&tz_offset=60"):
        assert (await client.get(f"/api/stats?{query}")).status_code == 422, query


async def test_per_day_per_book_and_range(client):
    await add_doc(client, "d1", "Alpha")
    await add_doc(client, "d2", "Beta")
    for sid, doc, ago, lis in [("s0000001", "d1", 0, 600), ("s0000002", "d1", 1, 300),
                               ("s0000003", "d2", 1, 1000), ("s0000004", "d2", 30, 5000)]:
        await client.post("/api/stats/sessions", json=sess(sid, doc, ago, lis, lis * 2))
    s = (await client.get("/api/stats")).json()  # last 7 days
    assert len(s["days"]) == 7
    assert s["days"][-1]["listened_s"] == 600 and s["days"][-2]["listened_s"] == 1300
    assert [b["title"] for b in s["books"]] == ["Beta", "Alpha"]
    assert s["books"][0]["listened_s"] == 1000 and s["books"][1]["content_s"] == 1800
    assert s["total_listened_s"] == 1900 and s["total_content_s"] == 3800
    old = (datetime.now(UTC) - timedelta(days=31)).date()
    month = (await client.get(f"/api/stats?from={old}&to={datetime.now(UTC).date()}")).json()
    assert month["total_listened_s"] == 6900


async def test_streak(client):
    await add_doc(client)
    for i, ago in enumerate([0, 1, 2, 4]):  # gap at 3 days ago
        await client.post("/api/stats/sessions", json=sess(f"streak{i:04d}", days_ago=ago))
    assert (await client.get("/api/stats")).json()["streak_days"] == 3


async def test_streak_alive_until_today_ends_and_short_days_dont_count(client):
    await add_doc(client)
    await client.post("/api/stats/sessions", json=sess("alive0001", days_ago=1))
    await client.post("/api/stats/sessions", json=sess("alive0002", days_ago=2))
    await client.post("/api/stats/sessions", json=sess("alive0003", days_ago=0, listened=20, content=20))
    # Today has only 20 s: doesn't count, but yesterday's streak is still alive.
    assert (await client.get("/api/stats")).json()["streak_days"] == 2


async def test_finished_at_via_toggle_and_reached_end(client):
    await add_doc(client, "d1", "One")
    await add_doc(client, "d2", "Two")
    r = await client.patch("/api/docs/d1/settings", json={"finished": True})
    assert r.status_code == 200, r.text
    cur = await client.app.state.db.execute("SELECT finished_at FROM documents WHERE id='d1'")
    stamp = (await cur.fetchone())["finished_at"]
    assert stamp
    await client.patch("/api/docs/d1/settings", json={"finished": True})  # keeps the first date
    cur = await client.app.state.db.execute("SELECT finished_at FROM documents WHERE id='d1'")
    assert (await cur.fetchone())["finished_at"] == stamp
    await client.post("/api/stats/sessions", json=sess("end00001", doc="d2", reached_end=True))
    s = (await client.get("/api/stats")).json()
    assert {f["title"] for f in s["finished"]} == {"One", "Two"}
    assert s["finished_this_year"] == 2
    await client.patch("/api/docs/d1/settings", json={"finished": False})
    s = (await client.get("/api/stats")).json()
    assert {f["title"] for f in s["finished"]} == {"Two"}


async def test_clear(client):
    await add_doc(client)
    await client.post("/api/stats/sessions", json=sess("clear0001", reached_end=True))
    assert (await client.delete("/api/stats")).status_code == 204
    s = (await client.get("/api/stats")).json()
    assert s["total_listened_s"] == 0 and s["books"] == [] and s["finished"] == []


async def test_book_delete_cascades(client):
    await add_doc(client)
    await client.post("/api/stats/sessions", json=sess("casc0001"))
    await write(client.app.state.db, "DELETE FROM documents WHERE id = 'd1'")
    cur = await client.app.state.db.execute("SELECT COUNT(*) FROM listening_sessions")
    assert (await cur.fetchone())[0] == 0


async def test_schema_has_v27_objects(client):
    db = client.app.state.db
    cur = await db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='listening_sessions'")
    assert await cur.fetchone() is not None
    cur = await db.execute("PRAGMA table_info(documents)")
    assert "finished_at" in [r["name"] for r in await cur.fetchall()]
    cur = await db.execute("PRAGMA user_version")
    assert (await cur.fetchone())[0] == dbmod.SCHEMA_VERSION
    assert dbmod.SCHEMA_VERSION >= 27


async def _finished_at(client, doc="d1"):
    cur = await client.app.state.db.execute("SELECT finished_at FROM documents WHERE id = ?", (doc,))
    return (await cur.fetchone())["finished_at"]


async def test_duplicate_replay_does_not_resurrect_finished(client):
    await add_doc(client)
    body = sess("replay001", reached_end=True)
    assert (await client.post("/api/stats/sessions", json=body)).status_code == 201
    assert await _finished_at(client)
    await client.patch("/api/docs/d1/settings", json={"finished": False})
    assert await _finished_at(client) is None
    r = await client.post("/api/stats/sessions", json=body)  # identical replay
    assert r.json()["updated"] is False
    assert await _finished_at(client) is None
    # A genuinely later post still counts.
    later = sess("replay001", listened=900, reached_end=True)
    assert (await client.post("/api/stats/sessions", json=later)).json()["updated"] is True
    assert await _finished_at(client)


async def test_equal_ended_at_is_stale(client):
    await add_doc(client)
    a = sess("equal0001", listened=120)
    await client.post("/api/stats/sessions", json=a)
    b = dict(a, listened_s=60)  # same ended_at, smaller listened_s
    assert (await client.post("/api/stats/sessions", json=b)).json()["updated"] is False
    assert (await client.get("/api/stats")).json()["total_listened_s"] == 120


async def test_concurrent_first_posts_do_not_500(client):
    import asyncio

    await add_doc(client)
    rs = await asyncio.gather(*[client.post("/api/stats/sessions", json=sess("race00001")) for _ in range(4)])
    assert all(r.status_code in (200, 201) for r in rs)
    assert sorted(r.status_code for r in rs).count(201) == 1
    assert (await client.get("/api/stats")).json()["total_listened_s"] == 600


async def test_finished_this_year_is_calendar_year(client):
    await add_doc(client)
    await client.patch("/api/docs/d1/settings", json={"finished": True})
    y = datetime.now(UTC).year - 1
    s = (await client.get(f"/api/stats?from={y}-01-01&to={y}-12-31")).json()
    assert s["finished"] == [] and s["finished_this_year"] == 1
