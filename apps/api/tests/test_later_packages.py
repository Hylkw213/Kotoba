"""Opening books while the voice, the sentence model and the rest are still
being downloaded (ADR 58)."""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from app.services import later_packages, quick_sentences
from app.services.extraction import QUICK_SENTENCES


@pytest.fixture
def setting_up(monkeypatch, tmp_path):
    later = tmp_path / "later"
    later.mkdir()
    (later / "came_later.py").write_text("HERE = True\n")
    monkeypatch.setenv("KOTOBA_SETUP_PENDING", "1")
    monkeypatch.setenv("KOTOBA_LATER_PACKAGES", str(later))
    monkeypatch.setenv("KOTOBA_ENGINE_STARTS_LATER", "1")
    # Whatever `begin` and `arrived` change is put back.
    monkeypatch.setenv(later_packages.SENTENCES_ENV, "auto")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(later_packages, "_state", later_packages._State())
    yield later
    sys.modules.pop("came_later", None)


def test_a_normal_start_waits_for_nothing(monkeypatch):
    monkeypatch.delenv("KOTOBA_SETUP_PENDING", raising=False)
    monkeypatch.setattr(later_packages, "_state", later_packages._State())
    later_packages.begin()
    called = []
    later_packages.when_there(lambda: called.append(1))
    assert called == [1] and not later_packages.pending()


async def test_a_normal_start_keeps_the_processes_that_read_books(monkeypatch, client):
    from app import startup
    from app.services import extraction_pool

    renewed = []
    monkeypatch.setattr(extraction_pool, "renew_pool", lambda: renewed.append(1))
    async with startup.AsyncExitStack() as stop:
        monkeypatch.setattr(extraction_pool, "shutdown_pool", lambda: None)
        monkeypatch.setattr(startup, "_stop_background_tasks", lambda _app: asyncio.sleep(0))
        await startup._start_extraction(client.app, stop)
    assert renewed == []


def test_packages_can_be_imported_once_they_are_there(setting_up):
    later_packages.begin()
    assert os.environ[later_packages.SENTENCES_ENV] == "punkt"
    called = []
    later_packages.when_there(lambda: called.append(1))
    with pytest.raises(ModuleNotFoundError):
        import came_later  # noqa: F401  # pyright: ignore[reportMissingImports] -- made by the fixture
    assert called == []
    later_packages.arrived()
    later_packages.arrived()  # said twice: once is enough
    import came_later as there  # pyright: ignore[reportMissingImports] -- made by the fixture

    assert there.HERE and called == [1]
    assert later_packages.SENTENCES_ENV not in os.environ
    assert sys.path[-1] == str(setting_up) and sys.path.count(str(setting_up)) == 1


@pytest.fixture
def fresh_processes():
    """The ones kept from other tests have the sentence model loaded."""
    from app.services import extraction_pool

    if extraction_pool._pool is not None:
        extraction_pool._pool.shutdown(wait=False)
        extraction_pool._pool = None


@pytest.fixture
def quickly(monkeypatch):
    monkeypatch.setattr(quick_sentences, "POLL_S", 0.02)
    monkeypatch.setattr(quick_sentences, "IN_USE_POLL_S", 0.02)


async def _until(check, timeout=30.0):
    async with asyncio.timeout(timeout):
        while not await check():
            await asyncio.sleep(0.05)


async def _add(client, data_dir):
    book = "Dr. Smith vs. the U.S. mail. He waited.\n\nIt came at 3.14 sharp.\n" * 3
    r = await client.post("/api/docs", files={"file": ("a.txt", book.encode(), "text/plain")})
    doc_id = r.json()["id"]

    async def ready():
        return (await client.get(f"/api/docs/{doc_id}")).json()["status"] == "ready"

    await _until(ready)
    return doc_id, data_dir / "docs" / doc_id / QUICK_SENTENCES, ready


async def test_a_book_added_meanwhile_opens_and_is_read_in_again_later(setting_up, fresh_processes, quickly, client, data_dir):
    doc_id, mark, ready = await _add(client, data_dir)
    assert mark.exists()
    text = (await client.get(f"/api/docs/{doc_id}/text")).json()
    assert all(b["sentences"] for b in text["blocks"])

    assert (await client.put("/api/setup")).status_code == 204

    async def done():
        return not mark.exists() and await ready()

    await _until(done)


async def test_a_book_gets_its_voice_after_it_was_read_in_again(setting_up, fresh_processes, quickly, client, data_dir, monkeypatch):
    """The engine said which languages it speaks while the book was not ready."""
    _doc_id, mark, ready = await _add(client, data_dir)
    fitted = []

    async def fit(_app):
        fitted.append(not mark.exists() and await ready())

    monkeypatch.setattr("app.services.doc_language.run_fit_voices", fit)
    await client.put("/api/setup")

    async def done():
        return bool(fitted)

    await _until(done)
    assert fitted == [True]


async def test_reading_it_in_again_never_takes_a_book_away(setting_up, fresh_processes, quickly, client, data_dir, monkeypatch):
    doc_id, mark, ready = await _add(client, data_dir)
    text = (await client.get(f"/api/docs/{doc_id}/text")).json()
    go_on = asyncio.Event()
    tries = []

    async def fails(*_args):
        tries.append(1)
        await go_on.wait()
        raise RuntimeError("no luck")

    monkeypatch.setattr("app.services.extraction_pool.run_in_pool", fails)
    await client.put("/api/setup")

    async def started():
        return bool(tries)

    await _until(started)
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    assert (doc["status"], doc["readable"]) == ("extracting", True)
    go_on.set()
    await _until(ready)
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    assert (doc["readable"], doc["error"]) == (True, None)
    assert (await client.get(f"/api/docs/{doc_id}/text")).json() == text
    assert mark.exists()
    await asyncio.sleep(0.3)
    assert len(tries) == 1, "not over and over"


async def test_a_book_someone_is_reading_is_left_alone(setting_up, fresh_processes, quickly, client, data_dir):
    doc_id, mark, ready = await _add(client, data_dir)
    first = (await client.get(f"/api/docs/{doc_id}/text")).json()["blocks"][0]["sentences"][0]["id"]
    r = await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": first, "position_offset_s": 0})
    assert r.status_code == 200, r.text
    await client.put("/api/setup")
    await asyncio.sleep(0.5)
    assert mark.exists() and await ready()


async def test_a_book_that_is_open_is_left_alone(setting_up, fresh_processes, quickly, client, data_dir):
    """Also when nobody turned a page for long: it can wait for the voice."""
    doc_id, mark, ready = await _add(client, data_dir)
    bus = client.app.state.bus
    reader = await bus.subscribe(f"doc:{doc_id}")
    await client.put("/api/setup")
    await asyncio.sleep(0.5)
    assert mark.exists() and await ready()
    await bus.unsubscribe(f"doc:{doc_id}", reader)

    async def done():
        return not mark.exists() and await ready()

    await _until(done)


async def test_a_voice_model_waits_as_long_as_the_packages_take(setting_up, client, monkeypatch):
    from app.services import voice_models

    monkeypatch.setattr(voice_models, "START_TIMEOUT_S", 0.5)
    models = client.app.state.models
    unreachable = 0

    async def no_answer(engine_id):
        nonlocal unreachable
        unreachable += 1
        return {"availability": "unreachable"}

    monkeypatch.setattr(models.engines, "fresh_status", no_answer)
    needed = asyncio.create_task(models._wait_started("kitten"))
    await asyncio.sleep(1.5)
    assert not needed.done() and unreachable
    await client.put("/api/setup")
    await asyncio.wait_for(needed, 10)  # from now on it counts


async def test_who_waits_already_gives_up_on_an_engine_that_never_comes(setting_up, client, monkeypatch):
    from app.services import engines as engines_module

    monkeypatch.setattr(engines_module, "STARTING_GRACE_S", 0.5)
    back = asyncio.create_task(client.app.state.engines.wait_until_back("kokoro"))
    await asyncio.sleep(1.5)
    assert not back.done()
    await client.put("/api/setup")
    assert await asyncio.wait_for(back, 10) is False


async def test_the_voice_is_loading_until_it_is_there(setting_up, client):
    engines = client.app.state.engines
    engines._first_answer_until -= 1000  # long after an engine that is only starting would have answered

    async def kokoro():
        await engines._refresh(engines.configs["kokoro"])
        return next(e for e in (await client.get("/api/engines")).json() if e["id"] == "kokoro")

    assert (await kokoro())["availability"] == "loading"
    await client.put("/api/setup")
    engines._starting_until = 0.0  # nothing starts it here
    assert (await kokoro())["availability"] == "unreachable"


async def test_what_needs_a_missing_package_says_so(setting_up, client):
    async def needs_it():
        import came_later  # pyright: ignore[reportMissingImports] -- made by the fixture

        return came_later.HERE

    routes = client.app.router.routes
    client.app.add_api_route("/api/_test_later", needs_it)
    added = routes.pop()
    routes.insert(0, added)  # before the one that answers any other path
    try:
        r = await client.get("/api/_test_later")
        assert r.status_code == 503 and "still downloading" in r.json()["detail"]
        await client.put("/api/setup")
        assert (await client.get("/api/_test_later")).json() is True
    finally:
        routes.remove(added)
