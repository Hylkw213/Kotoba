"""Listening stats aggregation (see `routers/stats.py`). Days are local days:
callers pass `tz_offset_min` (minutes east of UTC, like `-getTimezoneOffset()`
in JS) and a session belongs to the day it *started* on."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

# A day counts towards the streak with at least this much listening, so an
# accidental tap on play doesn't extend (or save) a streak.
STREAK_MIN_S = 60.0
MAX_RANGE_DAYS = 400


def parse_ts(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def normalize_ts(value: str) -> str | None:
    dt = parse_ts(value)
    try:
        return dt.astimezone(UTC).isoformat() if dt else None
    except OverflowError:  # year 1 or 9999, a time zone away from UTC
        return None


# Bounds of a believable listening session (#270): none before this, none
# ending further ahead of this computer's clock than a phone's clock can be
# off by.
EARLIEST_SESSION = datetime(2000, 1, 1, tzinfo=UTC)
CLOCK_SLACK = timedelta(days=1)


def session_problem(started: str, ended: str) -> str | None:
    """What's impossible about a session with these normalized times."""
    start, end = datetime.fromisoformat(started), datetime.fromisoformat(ended)
    if start < EARLIEST_SESSION:
        return f"started_at must not be before {EARLIEST_SESSION.year}"
    if end > datetime.now(UTC) + CLOCK_SLACK:
        return "ended_at must not be in the future"
    if end < start:
        return "ended_at must not be before started_at"
    return None


def local_day(ts: str, tz_offset_min: int) -> date | None:
    dt = parse_ts(ts)
    if dt is None:
        return None
    return dt.astimezone(timezone(timedelta(minutes=tz_offset_min))).date()


def day_bounds_utc(d0: date, d1: date, tz_offset_min: int) -> tuple[str, str]:
    """UTC isoformat bounds [start of d0, start of d1 + 1 day) in the local tz."""
    tz = timezone(timedelta(minutes=tz_offset_min))
    lo = datetime(d0.year, d0.month, d0.day, tzinfo=tz)
    nxt = d1 + timedelta(days=1)
    hi = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
    return lo.astimezone(UTC).isoformat(), hi.astimezone(UTC).isoformat()


def streak(listened_by_day: dict[date, float], today: date) -> int:
    """Consecutive qualifying days ending today, or yesterday if today has
    nothing yet (the streak is still alive until the day is over)."""
    d = today if listened_by_day.get(today, 0.0) >= STREAK_MIN_S else today - timedelta(days=1)
    n = 0
    while listened_by_day.get(d, 0.0) >= STREAK_MIN_S:
        n += 1
        d -= timedelta(days=1)
    return n
