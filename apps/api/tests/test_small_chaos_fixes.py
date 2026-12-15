"""The smaller chaos findings (docs/chaos-findings-2026-12-14.md): F-6
shutdown noise, F-7 OpenAPI errors, F-9 word timings."""

from __future__ import annotations

import asyncio
import logging
import math
import queue

import pytest

from app.services import background, extraction, shutdown, timings


def test_word_times_are_repaired():
    """F-9: an end before its start, times outside the clip, a NaN, and
    starts going backwards all come out ordered and inside [0, duration]."""
    words = [
        {"s": 0.5, "e": 0.2},
        {"s": -1.0, "e": 9999.0},
        {"s": math.nan, "e": 1.5},
        {"s": 1.2, "e": 1.8},
    ]
    timings.sanitize_word_times(words, 2.0)
    assert [(w["s"], w["e"]) for w in words] == [(0.5, 0.5), (0.5, 2.0), (2.0, 2.0), (2.0, 2.0)]
    for w in words:
        assert 0.0 <= w["s"] <= w["e"] <= 2.0


def test_compute_words_sanitizes_engine_times():
    words, source = timings.compute_words(
        chunk_text="Hello there friend",
        chunk_normalized_text="Hello there friend",
        engine_words=[
            {"w": "Hello", "s": 0.4, "e": 0.1, "char_start": 0, "char_end": 5},
            {"w": "there", "s": 0.2, "e": 50.0, "char_start": 6, "char_end": 11},
            {"w": "friend", "s": 0.9, "e": 1.0, "char_start": 12, "char_end": 18},
        ],
        engine_timing_source="native",
        duration_s=1.0,
    )
    assert source == "native"
    assert [(w["s"], w["e"]) for w in words] == [(0.4, 0.4), (0.4, 1.0), (0.9, 1.0)]


def test_openapi_documents_the_errors_the_api_returns():
    """F-7: every operation declares the `HTTPException` errors, a 422 may
    carry a string detail, and no two operations share an id."""
    from app.main import app

    schema = app.openapi()
    ids = []
    for path_item in schema["paths"].values():
        for op in path_item.values():
            ids.append(op["operationId"])
            for code in ("400", "404", "409", "502"):
                assert code in op["responses"], (op["operationId"], code)
            assert "422" in op["responses"]
    assert len(ids) == len(set(ids))
    upload_422 = schema["paths"]["/api/docs"]["post"]["responses"]["422"]
    refs = upload_422["content"]["application/json"]["schema"]["anyOf"]
    assert {"$ref": "#/components/schemas/ErrorDetail"} in refs


async def test_a_failed_background_task_is_logged_not_left_unretrieved(caplog, monkeypatch):
    """F-6: a background task that fails during shutdown (an extraction
    whose Manager stopped under it) is a debug line, not asyncio's "Task
    exception was never retrieved"."""

    class App:
        class state:
            background_tasks: set = set()

    async def boom():
        raise ConnectionRefusedError("manager gone")

    monkeypatch.setattr(shutdown, "_shutting_down", True)
    caplog.set_level(logging.DEBUG, logger=background.__name__)
    background.track_background_task(App, boom())
    await asyncio.sleep(0.01)
    assert not App.state.background_tasks
    assert any("ended during shutdown" in r.message for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


def test_progress_drain_stops_when_the_manager_is_gone():
    """F-6: the drain thread returns instead of raising when the Manager
    process has gone away."""

    class Gone:
        def get(self):
            raise EOFError

    extraction._drain_progress(Gone(), asyncio.new_event_loop(), lambda item: None)
    q = queue.Queue()
    q.put(None)
    extraction._drain_progress(q, asyncio.new_event_loop(), lambda item: None)


# -- voice ids in request bodies are checked like the audio query params --
# (they become folder names under data/docs/<doc>/audio/)


@pytest.mark.parametrize("voice", ["../../etc", "a/b", "..", "af..x", " af_heart", "a\\b"])
@pytest.mark.parametrize("method,url,field", [
    ("post", "/api/docs/some-doc/exports", {"format": "m4b", "engine_id": "kokoro"}),
    ("patch", "/api/docs/some-doc/settings", {"engine_id": "kokoro"}),
    ("put", "/api/settings", {"default_engine_id": "kokoro"}),
])
async def test_path_like_voice_ids_are_refused(client, voice, method, url, field):
    key = "default_voice_id" if url == "/api/settings" else "voice_id"
    r = await getattr(client, method)(url, json={**field, key: voice})
    assert r.status_code == 422, r.text


async def test_ordinary_voice_ids_still_pass(client):
    r = await client.put("/api/settings", json={"default_engine_id": "kokoro", "default_voice_id": "af_blend_1a2b3c4d"})
    assert r.status_code == 200, r.text
