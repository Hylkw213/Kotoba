"""The phone's models against the api (#165).

`apps/mobile/lib/protocol/` is written by hand: its defaults for what an
older computer doesn't send would also hide a field that was renamed here.
So every answer the phone reads (the allowlist in
`apps/desktop/src/phone/server.js`) has an example in
`apps/mobile/test/fixtures/api/`, and the phone's `api_contract_test.dart`
parses each one and compares the values.

An example is made from the api's own model. `_example` fills in every field,
never with its default, so a new or renamed field changes the file by itself.
Answers without a model come from the real route.

This test fails when the files are out of date. `just generate-phone-fixtures`
writes them; a change in them makes CI run the phone's tests.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import types
import typing
import zlib
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

import pytest
from pydantic import BaseModel
from pydantic_core import PydanticUndefined
from textpipe.types import Block, Chunk, DocumentText

from app.config import EngineConfig, get_docs_dir
from app.engine_schemas import Voice, WordTiming
from app.models import (
    Bookmark, Collection, Document, ExportStarted, ExportTimeline, GenerationState, Job, Settings,
)
from app.routers import audio, phone
from app.routers.exports import ExportListItem
from app.services import audio_store
from tests.conftest import read_sse
from tests.dbwrite import write
from tests.fake_engine import FakeEngine, make_transport
from tests.test_learning_words import make_dictionary

FIXTURES = Path(__file__).parents[3] / "apps/mobile/test/fixtures/api"
UPDATE = os.environ.get("UPDATE_PHONE_FIXTURES") == "1"


def _number(name: str) -> int:
    """The same for a name every time, and different between names."""
    return 10 + zlib.crc32(name.encode()) % 980


def _value(name: str, t: Any, default: Any) -> Any:
    if isinstance(t, typing.TypeAliasType):
        t = t.__value__
    origin, args = get_origin(t), get_args(t)
    if origin is typing.Annotated:
        return _value(name, args[0], default)
    if origin in (Union, types.UnionType):
        return _value(name, next(a for a in args if a is not type(None)), default)
    if origin is Literal:
        return [a for a in args if a != default][-1]
    if origin is list:
        return [_value(name, args[0] if args else str, None)]
    if origin is tuple:
        return tuple(_value(f"{name}{i}", a, None) for i, a in enumerate(args) if a is not ...)
    if origin is dict:
        return {f"{name}-key": _value(name, args[1], None)}
    if t is bool:
        return default is not True
    if t is int:
        return _number(name)
    if t is float:
        return _number(name) + 0.25
    if t is str:
        n = _number(name)
        return f"2026-01-02T{n // 60:02}:{n % 60:02}:00+00:00" if name.endswith("_at") else f"{name}-{n}"
    if isinstance(t, type) and issubclass(t, BaseModel):
        return _example(t)
    if t is Any:
        return f"{name}-any"
    raise TypeError(f"no example for {name}: {t!r}")


def _example[M: BaseModel](model: type[M], **given: Any) -> M:
    unknown = given.keys() - model.model_fields.keys()
    assert not unknown, f"{model.__name__} has no field {unknown}"
    hints = typing.get_type_hints(model)
    values = {}
    for name, field in model.model_fields.items():
        default = None if field.default is PydanticUndefined else field.default
        values[name] = given[name] if name in given else _value(name, hints[name], default)
        for limit in field.metadata:
            if (most := getattr(limit, "le", None)) is not None and name not in given:
                values[name] = min(values[name], most)
        assert name in given or field.is_required() or values[name] != field.get_default(call_default_factory=True), (
            f"{model.__name__}.{name} is its default: the phone could miss it unnoticed"
        )
    return model(**values)


def _dump(value: Any) -> Any:
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value.model_dump(mode="json")


def _phone_settings() -> list[str]:
    """The desktop passes only these on to the phone."""
    js = (Path(__file__).parents[2] / "desktop/src/phone/server.js").read_text(encoding="utf-8")
    lists = re.findall(r"const PHONE_(?:READ_)?SETTINGS = (\[[^\]]+\]);", js)
    assert len(lists) == 2
    names = [name for found in lists for name in json.loads(found)]
    assert not set(names) - Settings.model_fields.keys()
    return names


def _from_models() -> dict[str, Any]:
    return {
        "bookmarks": _dump([_example(Bookmark)]),
        "collections": _dump([_example(Collection)]),
        "docs": _dump([_example(Document)]),
        "durations": _dump(_example(audio.ChunkDurationsResponse)),
        "export_started": _dump(_example(ExportStarted)),
        "exports": _dump([_example(ExportListItem, progress_snapshot={"stage": "encoding"})]),
        "generation": _dump(_example(GenerationState)),
        "job": _dump(_example(Job)),
        "settings": {k: v for k, v in _dump(_example(Settings)).items() if k in _phone_settings()},
        "synthesis": _dump(_example(audio.SynthesisProgressResponse)),
        "timeline": _dump(_example(ExportTimeline)),
    }


async def _text_and_chunks(client) -> dict[str, Any]:
    """`/text` and `/chunks` serve the files textpipe's models are saved to."""
    d = get_docs_dir() / "doc1"
    d.mkdir(parents=True)
    text = _example(DocumentText).model_dump(mode="json")
    block = text["blocks"][0]
    block |= {"kind": "image", "text": "abcdef", "image_path": "images/ab12.png", "emphasis": [
        {"start": 1, "end": 3, "style": "italic"}, {"start": 4, "end": 6, "style": "bold"},
    ]}
    # The book leaves footnotes out, so this one's part is `skipped`.
    text["blocks"].append(_example(Block, id="footnote", kind="footnote", emphasis=[]).model_dump(mode="json"))
    chunk = _example(Chunk, block_id="footnote").model_dump(mode="json")
    (d / "text.json").write_text(json.dumps(text), encoding="utf-8")
    (d / "chunks.json").write_text(json.dumps([chunk]), encoding="utf-8")
    await write(
        client.app.state.db,
        "INSERT INTO documents (id, title, filename, status, created_at, skip_footnotes) "
        "VALUES ('doc1', 'A book', 'a.epub', 'ready', '2026-01-01', 1)",
    )
    return {
        "text": (await client.get("/api/docs/doc1/text")).json(),
        "chunks": (await client.get("/api/docs/doc1/chunks")).json(),
    }


def _bundle(tmp_path: Path) -> dict[str, Any]:
    """A part's word timings as they are kept on disk and sent, and the
    download that carries many parts."""
    path = tmp_path / "chunk.json"
    word = _example(WordTiming).model_dump()
    path.write_text(audio_store.pack_sidecar({"chunk_id": "c1", "duration_s": 2.5, "words": [word]}), encoding="utf-8")
    meta = audio._read_meta(audio_store.load_sidecar(path), 250)
    frames = (
        audio._bundle_frame({"id": "c1", "status": "ready"}, b"sound", meta)
        + audio._bundle_frame({"id": "c2", "status": "pending"})
        + audio._bundle_frame({"id": "c3", "status": "failed", "error": "error-c3"})
    )
    return {"timings": json.loads(meta), "bundle": {"base64": base64.b64encode(frames).decode()}}


async def _learning(client) -> dict[str, Any]:
    """Language learning: a book's translation and words, a look-up, the list."""
    db = client.app.state.db
    await client.put("/api/settings", json={"languages_read": ["en"]})
    text = json.loads((get_docs_dir() / "doc1" / "text.json").read_text(encoding="utf-8"))
    chapter, block = text["chapters"][0], text["blocks"][0]
    block |= {"kind": "text", "text": "学习中文。", "char_start": 0, "char_end": 5, "chapter_id": chapter["id"]}
    block["sentences"] = [block["sentences"][0] | {"id": "s1", "text": block["text"], "char_start": 0, "char_end": 5}]
    chapter["block_ids"] = [block["id"]]
    book = get_docs_dir() / "zh1"
    book.mkdir()
    (book / "text.json").write_text(json.dumps(text | {"chapters": [chapter], "blocks": [block]}), encoding="utf-8")
    (book / "reference.json").write_text(json.dumps({
        "kind": "translation", "language": "en", "reference_document_id": None,
        "chapters": {}, "matches": [[["s1"], ["r1"], "Learning Chinese.", 0.9]],
    }), encoding="utf-8")
    await write(db, "INSERT INTO documents (id, title, filename, status, created_at, language, learning) "
                    "VALUES ('zh1', 'A Chinese book', 'z.epub', 'ready', '2026-01-01', 'zh', 1)")
    await write(db, "INSERT INTO book_references (document_id, language, status, created_at, updated_at) "
                    "VALUES ('zh1', 'en', 'ready', '2026-01-01', '2026-01-01')")
    made = [("学习", "xuéxí", "verb", ["to learn", "to study"], 1.0), ("中文", "zhōng wén", None, ["Chinese"], 1.0)]
    make_dictionary("zh", "en", made)
    saved = {"status": "known", "saved": True, "surface": "学习", "reading": "xuéxí", "definition": "to learn",
             "note": "a note", "document_id": "zh1", "sentence_id": "s1", "sentence": "学习中文。", "reference": "Learning Chinese."}
    assert (await client.put("/api/words/zh/学习", json=saved)).status_code == 200
    out = {
        "reference": (await client.get("/api/docs/zh1/reference")).json(),
        "learning_models": (await client.get("/api/learning/models")).json(),
        "dictionary": (await client.get("/api/learning/dictionaries/zh")).json(),
        "dictionaries": [d for d in (await client.get("/api/learning/dictionaries")).json() if d["learning"] == "zh"],
        "reference_text": (await client.get("/api/docs/zh1/reference/text")).json(),
        "chapter_words": (await client.get("/api/docs/zh1/words", params={"chapter": chapter["id"]})).json(),
        "word_lookup": (await client.get("/api/words/lookup", params={"language": "zh", "word": "学习"})).json(),
        "words": (await client.get("/api/words", params={"saved": True})).json(),
    }
    for word in (out["words"][0], out["word_lookup"]["saved"]):
        word["created_at"] = word["updated_at"] = word["synced_at"] = "2026-01-02T03:04:00+00:00"
    return out


async def _engines(client, tmp_path: Path, monkeypatch) -> dict[str, Any]:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    # The phone leaves out a mix of voices that isn't installed.
    hidden = _example(Voice, id="hidden", installed=False).model_dump(mode="json")
    voice = _example(Voice, blend=None, installed=True).model_dump(mode="json")
    fake = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True, device="cpu", voices=[hidden, voice])
    mgr = client.app.state.engines
    if mgr._poll_task is not None:
        mgr._poll_task.cancel()
        mgr._poll_task = None
    mgr._client = mgr._client.__class__(timeout=mgr._client.timeout, transport=make_transport([fake]))
    mgr.configs = {"kokoro": EngineConfig(
        id="kokoro", display_name="Kokoro (example)", url="http://kokoro:1", coresident=True, default_voice=voice["id"],
        languages=["en-US", "nl"], speed={"cpu": 5}, download_mb={"cpu": 330},
    )}
    mgr._cache = {}
    client.app.state.models.unavailable = []
    return {"engines": (await client.get("/api/engines")).json(), "models": (await client.get("/api/models")).json()}


async def _remote(client) -> dict[str, Any]:
    """What the phone reads from `GET /api/phone/remote`: the desktop's
    player, then a command."""
    playing = _example(phone.NowPlayingIn, speed=1.5).model_dump()
    assert (await client.put("/api/desktop/now-playing", json=playing)).status_code == 200
    stream = asyncio.create_task(read_sse(client.app, "/api/phone/remote", max_events=2))
    while not (await client.get("/api/phone/remote-status")).json()["connected"]:
        await asyncio.sleep(0.01)
    command = _example(phone.CommandIn, speed=1.5).model_dump()
    assert (await client.post("/api/phone/command", json=command)).status_code == 202
    _, events = await stream
    out = [{"event": name, "data": json.loads(data)} for name, data in events]
    out[0]["data"]["updated_at"] = "2026-01-02T03:04:00+00:00"
    out[1]["data"]["id"] = "command-1"
    return {"remote": out}


@pytest.fixture
async def answers(client, tmp_path, monkeypatch) -> dict[str, Any]:
    return (
        _from_models()
        | _bundle(tmp_path)
        | await _text_and_chunks(client)
        | await _engines(client, tmp_path, monkeypatch)
        | await _remote(client)
        | await _learning(client)
    )


async def test_the_phones_examples_are_up_to_date(answers):
    texts = {f"{n}.json": json.dumps(v, indent=2, ensure_ascii=False) + "\n" for n, v in answers.items()}
    if UPDATE:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for old in FIXTURES.glob("*.json"):
            old.unlink()
        for name, text in texts.items():
            (FIXTURES / name).write_text(text, encoding="utf-8")
    committed = {f.name: f.read_text(encoding="utf-8") for f in FIXTURES.glob("*.json")}
    stale = sorted(n for n in texts.keys() | committed.keys() if texts.get(n) != committed.get(n))
    assert not stale, (
        f"{', '.join(stale)}: the phone reads these answers and they changed. "
        "Run `just generate-phone-fixtures`, then the phone's tests, and commit both."
    )


def test_a_renamed_field_changes_the_example():
    class Before(BaseModel):
        title: str | None = None

    class After(BaseModel):
        name: str | None = None

    assert _dump(_example(Before)).keys() == {"title"}
    assert _dump(_example(After)).keys() == {"name"}
