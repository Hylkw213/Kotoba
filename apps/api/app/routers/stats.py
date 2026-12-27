"""Listening stats (listening-features-plan item 9).

- `POST /api/stats/sessions`: upsert a session by its client uuid. The desktop
  re-posts a growing session every minute; the phone queues sessions offline
  and syncs them. A repost can't double count (same id = same row), and a
  stale repost (earlier `ended_at` than stored) is ignored.
- `GET /api/stats?from&to&tz_offset`: per-day totals (zero-filled), per-book
  totals, books finished in the range, books finished this year, and the
  current streak. `from`/`to` are inclusive local days (YYYY-MM-DD).
- `DELETE /api/stats`: "Clear listening history": deletes every session and
  forgets when books were finished.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.db import Database
from app.models import ListeningSession, Stats, StatsBook, StatsDay, StatsFinished
from app.services.documents import fetch_doc_row
from app.services import stats as svc
from app.services.events import GLOBAL_TOPIC
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, tags=["stats"])

_TITLE = "COALESCE(NULLIF(d.title_override, ''), d.title)"


def _parse_day(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, f"{name} must be YYYY-MM-DD") from None


@router.post("/api/stats/sessions", status_code=201)
async def upsert_session(body: ListeningSession, request: Request, response: Response) -> dict:
    db: Database = request.app.state.db
    await fetch_doc_row(db, body.document_id)
    started = svc.normalize_ts(body.started_at)
    ended = svc.normalize_ts(body.ended_at)
    if started is None or ended is None:
        raise HTTPException(422, "started_at and ended_at must be ISO timestamps")
    if problem := svc.session_problem(started, ended):
        raise HTTPException(422, problem)
    async with db.transaction() as tx:
        # Atomic first-post: a concurrent duplicate loses the INSERT (DO NOTHING)
        # and takes the update path instead of hitting the primary key.
        cur = await tx.execute(
            "INSERT INTO listening_sessions (id, document_id, device, started_at, ended_at, listened_s, "
            "content_s, start_sentence_id, end_sentence_id) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO NOTHING",
            (body.id, body.document_id, body.device, started, ended, body.listened_s, body.content_s,
             body.start_sentence_id, body.end_sentence_id),
        )
        advanced = cur.rowcount == 1  # inserted
        if not advanced:
            cur = await tx.execute("SELECT document_id FROM listening_sessions WHERE id = ?", (body.id,))
            existing = await cur.fetchone()
            if existing is not None and existing["document_id"] != body.document_id:
                raise HTTPException(409, "session id belongs to another book")
            response.status_code = 200
            # Only a strictly later `ended_at` is a real update; an equal one is a
            # duplicate replay (and must not shrink/grow the stats).
            cur = await tx.execute(
                "UPDATE listening_sessions SET device = ?, started_at = ?, ended_at = ?, listened_s = ?, "
                "content_s = ?, start_sentence_id = ?, end_sentence_id = ? WHERE id = ? AND ended_at < ?",
                (body.device, started, ended, body.listened_s, body.content_s,
                 body.start_sentence_id, body.end_sentence_id, body.id, ended),
            )
            advanced = cur.rowcount == 1
            if not advanced:
                return {"id": body.id, "updated": False}
        if body.reached_end:  # only when this post inserted or advanced the row
            await tx.execute(
                "UPDATE documents SET finished_at = ? WHERE id = ? AND finished_at IS NULL", (ended, body.document_id)
            )
    await request.app.state.bus.publish(GLOBAL_TOPIC, "stats.changed", {"doc_id": body.document_id})
    return {"id": body.id, "updated": True}


@router.get("/api/stats", response_model=Stats)
async def get_stats(
    request: Request,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    tz_offset: int = Query(default=0, ge=-840, le=840),
) -> Stats:
    db: Database = request.app.state.db
    tz = timezone(timedelta(minutes=tz_offset))
    today = datetime.now(tz).date()
    d1 = _parse_day(to, "to") if to else today
    try:
        d0 = _parse_day(from_, "from") if from_ else d1 - timedelta(days=6)
        lo, hi = svc.day_bounds_utc(d0, d1, tz_offset)
    except OverflowError:  # year 1 or 9999
        raise HTTPException(422, "from and to are too far away") from None
    if d0 > d1:
        raise HTTPException(422, "from must not be after to")
    if (d1 - d0).days >= svc.MAX_RANGE_DAYS:
        raise HTTPException(422, f"range is limited to {svc.MAX_RANGE_DAYS} days")

    # The streak needs history before the range, so read a generous window:
    # the range plus up to a year back (a longer streak is reported as 365+).
    lo_streak, _ = svc.day_bounds_utc(min(d0, today - timedelta(days=365)), today, tz_offset)
    cur = await db.execute(
        # Intentionally no `d.deleted_at` filter: listening history outlives a trashed book.
        f"SELECT s.document_id, s.started_at, s.listened_s, s.content_s, {_TITLE} AS title "
        "FROM listening_sessions s JOIN documents d ON d.id = s.document_id "
        "WHERE s.started_at >= ? ORDER BY s.started_at",
        (min(lo, lo_streak),),
    )
    by_day: dict[date, list[float]] = defaultdict(lambda: [0.0, 0.0])
    books: dict[str, dict] = {}
    for r in await cur.fetchall():
        day = svc.local_day(r["started_at"], tz_offset)
        if day is None:
            continue
        by_day[day][0] += r["listened_s"]
        by_day[day][1] += r["content_s"]
        if lo <= r["started_at"] < hi:
            b = books.setdefault(
                r["document_id"],
                dict(title=r["title"], listened_s=0.0, content_s=0.0, sessions=0, last=""),
            )
            b["listened_s"] += r["listened_s"]
            b["content_s"] += r["content_s"]
            b["sessions"] += 1
            b["last"] = max(b["last"], r["started_at"])

    days = []
    d = d0
    while d <= d1:
        listened, content = by_day.get(d, [0.0, 0.0])
        days.append(StatsDay(date=d.isoformat(), listened_s=round(listened, 1), content_s=round(content, 1)))
        d += timedelta(days=1)

    cur = await db.execute(
        f"SELECT d.id, d.finished_at, {_TITLE} AS title FROM documents d "
        "WHERE d.finished_at IS NOT NULL AND d.deleted_at IS NULL ORDER BY d.finished_at"
    )
    finished, this_year = [], 0  # "this year" = the current calendar year in the client's tz
    for r in await cur.fetchall():
        day = svc.local_day(r["finished_at"], tz_offset)
        if day is None:
            continue
        if day.year == today.year:
            this_year += 1
        if d0 <= day <= d1:
            finished.append(StatsFinished(document_id=r["id"], title=r["title"], finished_at=r["finished_at"]))

    return Stats(
        from_date=d0.isoformat(),
        to_date=d1.isoformat(),
        days=days,
        books=[
            StatsBook(document_id=k, title=v["title"], listened_s=round(v["listened_s"], 1),
                      content_s=round(v["content_s"], 1), sessions=v["sessions"], last_listened_at=v["last"])
            for k, v in sorted(books.items(), key=lambda kv: -kv[1]["listened_s"])
        ],
        total_listened_s=round(sum(x.listened_s for x in days), 1),
        total_content_s=round(sum(x.content_s for x in days), 1),
        finished=finished,
        finished_this_year=this_year,
        streak_days=svc.streak({k: v[0] for k, v in by_day.items()}, today),
    )


@router.delete("/api/stats", status_code=204)
async def clear_stats(request: Request) -> Response:
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        await tx.execute("DELETE FROM listening_sessions")
        await tx.execute("UPDATE documents SET finished_at = NULL")
    await request.app.state.bus.publish(GLOBAL_TOPIC, "stats.changed", {"doc_id": None})
    return Response(status_code=204)
