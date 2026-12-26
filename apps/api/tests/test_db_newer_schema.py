"""#317: a library written by a newer Kotoba (a higher `PRAGMA user_version`
than this version's SCHEMA_VERSION) is refused, unless the user forced a
downgrade (KOTOBA_ALLOW_NEWER_SCHEMA=1, set by the desktop app)."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from app.config import allow_newer_schema
from app.db import SCHEMA_VERSION, NewerLibraryError, open_db
from tests.dbwrite import write

NEWER = SCHEMA_VERSION + 2


async def _make(path, version: int) -> None:
    db = await open_db(path)
    try:
        await write(db, f"PRAGMA user_version = {version}")
    finally:
        await db.close()


async def _user_version(path) -> int:
    db = await open_db(path, allow_newer=True)
    try:
        cur = await db.execute("PRAGMA user_version")
        return (await cur.one())[0]
    finally:
        await db.close()


async def test_newer_library_is_refused(tmp_path):
    path = tmp_path / "db.sqlite"
    await _make(path, NEWER)
    with pytest.raises(NewerLibraryError) as err:
        await open_db(path)
    assert err.value.found == NEWER and err.value.known == SCHEMA_VERSION
    # The desktop app matches this wording (apps/desktop/src/startfailure.js).
    assert f"library format {NEWER}; this version knows up to {SCHEMA_VERSION}" in str(err.value)
    # Refusing changes nothing.
    assert await _user_version(path) == NEWER


async def test_forced_opens_with_a_warning_and_keeps_the_format(tmp_path, caplog):
    path = tmp_path / "db.sqlite"
    await _make(path, NEWER)
    with caplog.at_level(logging.WARNING, logger="app.db"):
        db = await open_db(path, allow_newer=True)
    try:
        cur = await db.execute("SELECT id FROM settings WHERE id = 1")
        assert (await cur.one())[0] == 1
    finally:
        await db.close()
    assert any("FORCED" in r.getMessage() and str(NEWER) in r.getMessage() for r in caplog.records)
    # The newer version must still see its own format when it comes back.
    assert await _user_version(path) == NEWER


async def test_same_or_older_library_opens_as_before(tmp_path, caplog):
    path = tmp_path / "db.sqlite"
    await _make(path, SCHEMA_VERSION)
    with caplog.at_level(logging.WARNING, logger="app.db"):
        db = await open_db(path)
        await db.close()
    assert not any("FORCED" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("", False), ("0", False), ("yes", False), ("1", True)])
def test_flag_is_only_an_explicit_1(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("KOTOBA_ALLOW_NEWER_SCHEMA", raising=False)
    else:
        monkeypatch.setenv("KOTOBA_ALLOW_NEWER_SCHEMA", value)
    assert allow_newer_schema() is expected


async def test_api_refuses_to_start_on_a_newer_library(tmp_path, monkeypatch):
    from app.config import get_db_path
    from app.main import app

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("KOTOBA_ALLOW_NEWER_SCHEMA", raising=False)
    await _make(get_db_path(), NEWER)
    with pytest.raises(NewerLibraryError):
        with TestClient(app):
            pass


def test_health_reports_the_library_format(tmp_path, monkeypatch):
    """The desktop's version picker (#320) compares a release's format with this."""
    from app.main import app

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("KOTOBA_ALLOW_NEWER_SCHEMA", raising=False)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").json()["library"] == {"schema": SCHEMA_VERSION, "known": SCHEMA_VERSION}


async def test_health_reports_a_forced_newer_library(tmp_path, monkeypatch):
    from app.config import get_db_path
    from app.main import app

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KOTOBA_ALLOW_NEWER_SCHEMA", "1")
    await _make(get_db_path(), NEWER)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").json()["library"] == {"schema": NEWER, "known": SCHEMA_VERSION}
