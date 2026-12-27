"""`POST /api/shutdown` (app/routers/lifecycle.py): the desktop app's clean
stop on Windows. The real exit (SIGINT to this process) is swapped out."""
from __future__ import annotations

import asyncio

import pytest

from app.routers import lifecycle

TOKEN = "s3cret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def exits(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(lifecycle, "request_exit", lambda: calls.append(1))
    return calls


async def _settle() -> None:
    await asyncio.sleep(lifecycle.EXIT_DELAY_S + 0.2)


async def test_shutdown_is_not_there_without_a_launch_token(client, exits):
    r = await client.post("/api/shutdown")
    assert r.status_code == 404
    await _settle()
    assert exits == []


async def test_shutdown_needs_the_token(client, monkeypatch, exits):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    r = await client.post("/api/shutdown")
    assert r.status_code == 401
    r = await client.post("/api/shutdown", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    await _settle()
    assert exits == []


async def test_shutdown_with_the_token_answers_then_exits(client, monkeypatch, exits):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    r = await client.post("/api/shutdown", headers=AUTH)
    assert r.status_code == 202
    # Answered first; the exit follows a moment later.
    assert exits == []
    await _settle()
    assert exits == [1]


async def test_shutdown_is_post_only(client, monkeypatch, exits):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    r = await client.get("/api/shutdown", headers=AUTH)
    assert r.status_code in (404, 405)
    await _settle()
    assert exits == []


async def test_an_always_on_server_can_restart_it(client, monkeypatch, exits):
    monkeypatch.setenv("KOTOBA_CAN_RESTART", "1")
    assert (await client.post("/api/shutdown")).status_code == 202
    await _settle()
    assert exits == [1]
