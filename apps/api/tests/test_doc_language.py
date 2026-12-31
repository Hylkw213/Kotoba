"""Document language: Document.language, the startup backfill, and the
first-extraction switch to a voice in the book's language
(app/services/doc_language.py)."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from app import config
from app.services import doc_language, extraction_pool, startup_repairs
from app.services.events import REMOTE_TOPIC
from tests.dbwrite import write

SPANISH = (
    "El hombre que vivía en la casa de la colina no tenía ningún amigo, pero "
    "todos los días salía al jardín y hablaba con los pájaros que llegaban "
    "desde el bosque para comer las semillas que él les dejaba en el suelo. "
) * 5

VOICES = [
    {"id": "af_heart", "language": "en-US"},
    {"id": "bf_emma", "language": "en-GB"},
    {"id": "ef_dora", "language": "es", "installed": False},
    {"id": "em_alex", "language": "es", "installed": True},
    {"id": "my_mix", "language": "es", "blend": [{"voice": "em_alex", "weight": 1}]},
    {"id": "pf_dora", "language": "pt-BR"},
]

run_the_check = startup_repairs.run_normalization_fixes  # `client` replaces it


class FakeEngines:
    def __init__(self, voices=VOICES, fail=False):
        self._voices, self._fail = voices, fail

    async def voices(self, engine_id):
        if self._fail:
            raise RuntimeError("unreachable")
        return self._voices


# ---- pick_voice -------------------------------------------------------------


def test_pick_voice_prefers_installed_preset_in_catalog_order():
    assert doc_language.pick_voice(VOICES, "es", "af_heart") == "em_alex"


def test_pick_voice_falls_back_to_uninstalled():
    voices = [v for v in VOICES if v["id"] != "em_alex"]
    assert doc_language.pick_voice(voices, "es-ES", "af_heart") == "ef_dora"


def test_pick_voice_matches_by_primary_subtag():
    assert doc_language.pick_voice(VOICES, "pt", "af_heart") == "pf_dora"
    # An English book on a British voice is not a mismatch.
    assert doc_language.pick_voice(VOICES, "en-US", "bf_emma") is None
    assert doc_language.pick_voice(VOICES, "en", "af_heart") is None


def test_a_norwegian_book_tagged_nb_matches_the_models_no_voices():
    """EPUBs say nb/nn; every voice model says "no". A book stored with the
    old tag must still find a Norwegian voice."""
    voices = [{"id": "no_Savannah", "language": "no"}, {"id": "en-US_Savannah", "language": "en-US"}]
    assert doc_language.primary("nb-NO") == "no"
    assert doc_language.same_language("nn", "no")
    assert doc_language.pick_voice(voices, "nb", "en-US_Savannah") == "no_Savannah"


def test_pick_voice_none_when_unknown_or_unsupported():
    assert doc_language.pick_voice(VOICES, None, "af_heart") is None
    assert doc_language.pick_voice(VOICES, "de", "af_heart") is None
    assert doc_language.pick_voice([], "es", "af_heart") is None


def test_pick_voice_treats_missing_language_field_as_english():
    assert doc_language.pick_voice([{"id": "old"}], "en", "old") is None


# ---- choose_voice, store_voice --------------------------------------------------------


async def _add_doc(db, doc_id, engine_id="kokoro", voice_id="af_heart"):
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id) "
        "VALUES (?, 'T', 'f.epub', 'ready', 'now', ?, ?)",
        (doc_id, engine_id, voice_id),
    )


async def _voice(db, doc_id):
    cur = await db.execute("SELECT voice_id FROM documents WHERE id = ?", (doc_id,))
    return (await cur.fetchone())[0]


async def _pick(db, engines, doc_id, language):
    """Chooses and stores, like an extraction. The new voice id, or None."""
    choice = await doc_language.choose_voice(db, engines, doc_id, language)
    if choice is None:
        return None
    async with db.transaction() as tx:
        assert await doc_language.store_voice(tx, doc_id, choice)
    return choice.voice_id


async def test_a_voice_picked_while_the_engines_were_asked_is_kept(client):
    db = client.app.state.db
    await _add_doc(db, "d1")

    class Slow(FakeEngines):
        async def voices(self, engine_id):
            # Would hang if a transaction were open while an engine is asked.
            async with asyncio.timeout(5):
                await write(db, "UPDATE documents SET voice_id = 'bf_emma' WHERE id = 'd1'")
            return await super().voices(engine_id)

    choice = await doc_language.choose_voice(db, Slow(), "d1", "es")
    assert choice is not None and choice.voice_id == "em_alex"
    async with db.transaction() as tx:
        assert not await doc_language.store_voice(tx, "d1", choice)
    assert await _voice(db, "d1") == "bf_emma"


async def test_auto_pick_switches_default_voice(client):
    db = client.app.state.db
    await _add_doc(db, "d1")
    assert await _pick(db, FakeEngines(), "d1", "es") == "em_alex"
    assert await _voice(db, "d1") == "em_alex"


async def test_auto_pick_keeps_hand_picked_voice(client):
    db = client.app.state.db
    await _add_doc(db, "d1", voice_id="bf_emma")
    assert await _pick(db, FakeEngines(), "d1", "es") is None
    assert await _voice(db, "d1") == "bf_emma"


async def test_auto_pick_no_change_when_engine_unreachable_or_language_unknown(client):
    db = client.app.state.db
    await _add_doc(db, "d1")
    assert await _pick(db, FakeEngines(fail=True), "d1", "es") is None
    assert await _pick(db, FakeEngines(), "d1", None) is None
    assert await _pick(db, None, "d1", "es") is None
    assert await _voice(db, "d1") == "af_heart"


# ---- Document.language + backfill -------------------------------------------


ENGLISH = (
    "The old man who lived in the house on the hill had no friends, but every "
    "day he went out into the garden and talked to the birds that came from "
    "the forest to eat the seeds that he left for them on the ground. "
) * 2


def _write_text_json(doc_id, *, language="missing", chapters=(("One", SPANISH),)):
    """A text.json as an older extraction wrote it: chapters without a
    `language`, and the document's `language` only if given."""
    d = config.get_docs_dir() / doc_id
    d.mkdir(parents=True, exist_ok=True)
    out_chapters, blocks, pos = [], [], 0
    for i, (title, txt) in enumerate(chapters):
        out_chapters.append(dict(id=f"ch{i}", index=i, title=title, level=1, start_page=i + 1, block_ids=[f"b{i}"]))
        blocks.append(dict(
            id=f"b{i}", chapter_id=f"ch{i}", kind="text", page=i + 1, text=txt,
            char_start=pos, char_end=pos + len(txt),
            sentences=[dict(id=f"s{i}", block_id=f"b{i}", char_start=pos, char_end=pos + len(txt))],
        ))
        pos += len(txt) + 2
    data = {"title": "T", "page_count": len(chapters), "chapters": out_chapters, "blocks": blocks}
    if language != "missing":
        data["language"] = language
    (d / "text.json").write_text(json.dumps(data))


def _chapter_languages(doc_id):
    data = json.loads((config.get_docs_dir() / doc_id / "text.json").read_text())
    return [c.get("language", "absent") for c in data["chapters"]]


async def test_backfill_reads_stored_or_detects_and_never_touches_voice(client):
    db = client.app.state.db
    await _add_doc(db, "stored")
    await _add_doc(db, "old")  # text.json from before textpipe stored a language
    await _add_doc(db, "unknown")
    _write_text_json("stored", language="fr")
    _write_text_json("old", chapters=(("One", ENGLISH), ("Uno", SPANISH * 2)))
    _write_text_json("unknown", language=None, chapters=(("Tiny", "Hi."),))

    assert await doc_language.backfill(db, config.get_docs_dir()) == 3
    docs = {d["id"]: d for d in (await client.get("/api/docs")).json()}
    assert docs["stored"]["language"] == "fr"
    assert docs["old"]["language"] == "es"  # most words, not first chapter
    assert docs["unknown"]["language"] is None
    assert {d["voice_id"] for d in docs.values()} == {"af_heart"}
    assert _chapter_languages("old") == ["en", "es"]
    assert _chapter_languages("stored") == ["es"]
    assert _chapter_languages("unknown") == [None]

    # Done once: a second run has nothing left to do.
    assert await doc_language.backfill(db, config.get_docs_dir()) == 0


async def test_backfill_v1_adds_chapter_languages_but_keeps_document_language(client):
    db = client.app.state.db
    await _add_doc(db, "v1")
    await write(db, "UPDATE documents SET language = 'en-GB', language_version = 1 WHERE id = 'v1'")
    _write_text_json("v1", language="en-GB", chapters=(("One", ENGLISH), ("Uno", SPANISH * 3)))

    assert await doc_language.backfill(db, config.get_docs_dir()) == 1
    doc = (await client.get("/api/docs/v1")).json()
    assert doc["language"] == "en-GB"  # from metadata originally: not re-guessed
    assert _chapter_languages("v1") == ["en", "es"]


async def test_backfill_leaves_a_text_json_rewritten_meanwhile(client, monkeypatch):
    """A re-extraction that replaces text.json while the backfill works
    wins: the backfill's copy is dropped, not written over it."""
    import os

    doc_dir = config.get_docs_dir() / "race"
    _write_text_json("race")
    real_replace = os.replace
    path = doc_dir / "text.json"
    original_stat = path.stat().st_mtime_ns

    from textpipe import pipeline

    real_detect = pipeline.detect_languages

    def detect_then_reextract(*args, **kwargs):
        out = real_detect(*args, **kwargs)
        path.write_text(path.read_text().replace('"title": "T"', '"title": "New"'))
        os.utime(path, ns=(original_stat + 10**9, original_stat + 10**9))
        return out

    monkeypatch.setattr(pipeline, "detect_languages", detect_then_reextract)
    doc_language.backfill_text_json(doc_dir, None, has_row_language=True)
    assert json.loads(path.read_text())["title"] == "New"
    assert _chapter_languages("race") == ["absent"]
    assert not any(p.name.endswith(".lang-tmp") for p in doc_dir.iterdir())
    assert os.replace is real_replace


DUTCH = (
    "Het was laat in de herfst toen de vreemdeling voor het eerst in het dorp kwam. Niemand wist "
    "waar hij vandaan kwam, en hij leek het ook aan niemand te willen vertellen. Hij huurde een "
    "kamer boven de bakkerij en bracht de meeste dagen door met wandelen langs de rivier. "
)


async def test_backfill_v3_corrects_an_old_misreading_but_not_the_voice(client):
    """The pre-v3 detector read Dutch as French; a book it labelled "fr"
    (row and chapters) is relabelled "nl", and its voice stays."""
    db = client.app.state.db
    await _add_doc(db, "dutch", voice_id="ff_siwis")
    await write(db, "UPDATE documents SET language = 'fr', language_version = 2 WHERE id = 'dutch'")
    _write_text_json("dutch", language="fr", chapters=(("Een", DUTCH), ("Twee", DUTCH)))
    path = config.get_docs_dir() / "dutch" / "text.json"
    data = json.loads(path.read_text())
    for ch in data["chapters"]:
        ch["language"] = "fr"  # what the old detector wrote per chapter
    path.write_text(json.dumps(data))

    assert await doc_language.backfill(db, config.get_docs_dir()) == 1
    doc = (await client.get("/api/docs/dutch")).json()
    assert doc["language"] == "nl"
    assert doc["voice_id"] == "ff_siwis"
    assert _chapter_languages("dutch") == ["nl", "nl"]


async def test_backfill_v3_keeps_a_language_the_old_detector_also_knew(client):
    """A metadata "en" on a mostly-Spanish book: both are languages the old
    detector knew, so nothing says the stored one is wrong."""
    db = client.app.state.db
    await _add_doc(db, "meta")
    await write(db, "UPDATE documents SET language = 'en', language_version = 2 WHERE id = 'meta'")
    _write_text_json("meta", language="en", chapters=(("Uno", SPANISH * 2),))

    await doc_language.backfill(db, config.get_docs_dir())
    assert (await client.get("/api/docs/meta")).json()["language"] == "en"
    assert _chapter_languages("meta") == ["es"]


# ---- preferred voice per language -------------------------------------------


def test_pick_voice_uses_preferred_voice_for_the_language():
    assert doc_language.pick_voice(VOICES, "es", "af_heart", "ef_dora") == "ef_dora"
    # A blend is fine when the user chose it.
    assert doc_language.pick_voice(VOICES, "es", "af_heart", "my_mix") == "my_mix"


def test_pick_voice_ignores_a_stale_or_wrong_language_preference():
    assert doc_language.pick_voice(VOICES, "es", "af_heart", "gone") == "em_alex"
    assert doc_language.pick_voice(VOICES, "es", "af_heart", "pf_dora") == "em_alex"


async def test_auto_pick_uses_settings_preference(client):
    db = client.app.state.db
    await write(
        db,
        "UPDATE settings SET preferred_voices_json = ? WHERE id = 1",
        (json.dumps({"kokoro": {"es": "ef_dora"}}),),
    )
    await _add_doc(db, "d1")
    assert await _pick(db, FakeEngines(), "d1", "es-MX") == "ef_dora"


async def test_a_voice_chosen_for_the_default_voices_language_wins(client):
    """English is in Settings' list too: an English book then gets the
    voice chosen for English instead of the default voice."""
    db = client.app.state.db
    await write(db, "UPDATE settings SET preferred_voices_json = ? WHERE id = 1", (json.dumps({"kokoro": {"en": "bf_emma"}}),))
    await _add_doc(db, "d1")
    assert await _pick(db, FakeEngines(), "d1", "en-US") == "bf_emma"
    # Already on it: nothing to change.
    await _add_doc(db, "d2", voice_id="bf_emma")
    await write(db, "UPDATE settings SET default_voice_id = 'bf_emma' WHERE id = 1")
    assert await _pick(db, FakeEngines(), "d2", "en") is None


class TwoEngines(FakeEngines):
    """Kokoro plus a voice model that also speaks Spanish."""

    class _Cfg:
        def __init__(self, optional):
            self.optional = optional

    configs = {"kokoro": _Cfg(False), "zonos": _Cfg(True)}

    async def voices(self, engine_id):
        if engine_id == "zonos":
            return [{"id": "es_Lucia", "language": "es"}]
        return await super().voices(engine_id)


async def test_a_voice_chosen_on_another_engine_moves_the_book_there_when_that_model_is_downloaded(client, monkeypatch):
    db = client.app.state.db
    await write(db, "UPDATE settings SET preferred_voices_json = ? WHERE id = 1", (json.dumps({"zonos": {"es": "es_Lucia"}}),))
    await _add_doc(db, "d1")
    # Zonos isn't downloaded: Kokoro's own Spanish voice.
    monkeypatch.setattr(doc_language, "_model_downloaded", lambda cfg: False)
    choice = await doc_language.choose_voice(db, TwoEngines(), "d1", "es")
    assert (choice.engine_id, choice.voice_id) == ("kokoro", "em_alex")
    monkeypatch.setattr(doc_language, "_model_downloaded", lambda cfg: True)
    choice = await doc_language.choose_voice(db, TwoEngines(), "d1", "es")
    assert (choice.engine_id, choice.voice_id) == ("zonos", "es_Lucia")


async def test_a_voice_chosen_on_a_model_that_waits_for_the_graphics_card_counts(client, monkeypatch):
    db = client.app.state.db
    await write(db, "UPDATE settings SET preferred_voices_json = ? WHERE id = 1", (json.dumps({"voxcpm": {"es": "mine"}}),))
    await _add_doc(db, "d1")
    monkeypatch.setenv("KOTOBA_CARD_LATER", "1")
    for downloaded, wanted in ((False, ("kokoro", "em_alex")), (True, ("voxcpm", "mine"))):
        monkeypatch.setattr(doc_language, "_model_downloaded", lambda cfg, there=downloaded: there)
        choice = await doc_language.choose_voice(db, FakeEngines(), "d1", "es")
        assert (choice.engine_id, choice.voice_id) == wanted


async def test_settings_preferred_voices_roundtrip_and_validation(client, monkeypatch):
    monkeypatch.setattr(client.app.state.engines, "voices", FakeEngines().voices)
    assert (await client.get("/api/settings")).json()["preferred_voices"] == {}

    r = await client.put("/api/settings", json={"preferred_voices": {"kokoro": {"ES": "ef_dora", "pt-BR": "pf_dora"}}})
    assert r.status_code == 200, r.text
    assert r.json()["preferred_voices"] == {"kokoro": {"es": "ef_dora", "pt": "pf_dora"}}
    assert (await client.get("/api/settings")).json()["preferred_voices"] == {"kokoro": {"es": "ef_dora", "pt": "pf_dora"}}

    for bad in (
        {"kokoro": {"es": "nope"}},  # unknown voice
        {"kokoro": {"es": "af_heart"}},  # voice speaks another language
        {"kokoro": {"!!": "ef_dora"}},  # not a language
        {"nosuch": {"es": "ef_dora"}},  # unknown engine
    ):
        r = await client.put("/api/settings", json={"preferred_voices": bad})
        assert r.status_code == 400, (bad, r.text)

    # Other updates leave it alone; {} clears it.
    await client.put("/api/settings", json={"default_speed": 1.2})
    assert (await client.get("/api/settings")).json()["preferred_voices"]["kokoro"]["es"] == "ef_dora"
    r = await client.put("/api/settings", json={"preferred_voices": {}})
    assert r.json()["preferred_voices"] == {}


# ---- end to end: real extraction --------------------------------------------


def _spanish_epub(language: str | None) -> bytes:
    """A minimal EPUB of Spanish prose; `language` goes in <dc:language>
    (None = no tag, so textpipe has to detect it from the text)."""
    import io
    import zipfile

    lang = f"<dc:language>{language}</dc:language>" if language else ""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
            'version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0" '
            'unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:title>Libro</dc:title><dc:identifier id="id">urn:x</dc:identifier>{lang}</metadata>'
            '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            "OEBPS/c1.xhtml",
            '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>Uno</title>'
            f"</head><body><h1>Capítulo uno</h1><p>{SPANISH}</p><p>{SPANISH}</p></body></html>",
        )
    return buf.getvalue()


async def _wait_ready(client, doc_id, timeout=60.0):
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        doc = (await client.get(f"/api/docs/{doc_id}")).json()
        if doc["status"] in ("ready", "failed") and doc["total_words"] is not None:
            return doc
        await asyncio.sleep(0.05)
    raise TimeoutError(doc_id)


async def test_upload_detects_language_and_picks_voice_once(client, monkeypatch):
    import asyncio

    monkeypatch.setattr(client.app.state.engines, "voices", FakeEngines().voices)
    r = await client.post("/api/docs", files={"file": ("libro.epub", _spanish_epub(None), "application/epub+zip")})
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    assert r.json()["voice_id"] == "af_heart"

    doc = await _wait_ready(client, doc_id)
    assert doc["status"] == "ready", doc
    assert doc["language"] == "es"
    assert doc["voice_id"] == "em_alex"

    # Back to the default by hand, then re-extract: the voice stays.
    # (`language` cleared so its return proves the re-extraction ran.)
    db = client.app.state.db
    await write(db, "UPDATE documents SET voice_id = 'af_heart', language = NULL WHERE id = ?", (doc_id,))
    assert (await client.post(f"/api/docs/{doc_id}/reextract")).status_code in (200, 202)
    for _ in range(1200):
        doc = (await client.get(f"/api/docs/{doc_id}")).json()
        if doc["status"] == "ready" and doc["language"] is not None:
            break
        await asyncio.sleep(0.05)
    assert doc["language"] == "es"
    assert doc["voice_id"] == "af_heart"


async def test_upload_uses_metadata_language(client, monkeypatch):
    monkeypatch.setattr(client.app.state.engines, "voices", FakeEngines().voices)
    r = await client.post("/api/docs", files={"file": ("l.epub", _spanish_epub("es-MX"), "application/epub+zip")})
    doc = await _wait_ready(client, r.json()["id"])
    assert doc["language"] == "es-MX"
    assert doc["voice_id"] == "em_alex"


async def test_doc_is_never_ready_in_the_old_voice(client, monkeypatch):
    """The voice is picked before the doc turns 'ready': a read while the
    engine is slow to list its voices must not see a ready book still on
    the default voice (it could be queued for audio in that voice)."""
    import asyncio

    async def slow_voices(engine_id):
        await asyncio.sleep(0.5)
        return VOICES

    monkeypatch.setattr(client.app.state.engines, "voices", slow_voices)
    r = await client.post("/api/docs", files={"file": ("l.epub", _spanish_epub("es-MX"), "application/epub+zip")})
    doc_id = r.json()["id"]
    for _ in range(3000):
        doc = (await client.get(f"/api/docs/{doc_id}")).json()
        if doc["status"] in ("ready", "failed"):
            break
        await asyncio.sleep(0.01)
    assert doc["status"] == "ready", doc
    assert doc["voice_id"] == "em_alex"


class _Cfg:
    def __init__(self, optional):
        self.optional = optional


class MultiEngines:
    """Kokoro (no Dutch) plus Kitten (Dutch), as voice models."""

    def __init__(self):
        self.configs = {"kokoro": _Cfg(False), "kitten": _Cfg(True)}

    async def voices(self, engine_id):
        if engine_id == "kokoro":
            return VOICES
        return [{"id": "en_grace", "language": "en-US"}, {"id": "nl_sanne", "language": "nl"}]


async def _engine(db, doc_id):
    cur = await db.execute("SELECT engine_id, voice_id FROM documents WHERE id = ?", (doc_id,))
    return tuple(await cur.fetchone())


async def test_auto_pick_moves_a_dutch_book_to_a_downloaded_model(client, monkeypatch):
    db = client.app.state.db
    monkeypatch.setattr(doc_language, "_model_downloaded", lambda cfg: True)
    await _add_doc(db, "d1")
    assert await _pick(db, MultiEngines(), "d1", "nl") == "nl_sanne"
    assert await _engine(db, "d1") == ("kitten", "nl_sanne")


async def test_auto_pick_leaves_a_dutch_book_when_no_model_for_it_is_downloaded(client, monkeypatch):
    db = client.app.state.db
    monkeypatch.setattr(doc_language, "_model_downloaded", lambda cfg: False)
    await _add_doc(db, "d1")
    assert await _pick(db, MultiEngines(), "d1", "nl") is None
    assert await _engine(db, "d1") == ("kokoro", "af_heart")


async def test_auto_pick_keeps_an_english_book_on_kokoro(client, monkeypatch):
    db = client.app.state.db
    monkeypatch.setattr(doc_language, "_model_downloaded", lambda cfg: True)
    await _add_doc(db, "d1")
    assert await _pick(db, MultiEngines(), "d1", "en") is None
    assert await _engine(db, "d1") == ("kokoro", "af_heart")


# ---- a language chosen in "Edit details" ---------------------------------------


async def _chosen_language_doc(client, monkeypatch, **cols):
    """A ready Dutch book that was detected as English, with audio for both
    of its parts; only the first has a number in it."""
    from app.services import audio_store, pronunciation
    from textpipe.normalize import normalize

    db = client.app.state.db
    doc_dir = config.get_docs_dir() / "d1"
    doc_dir.mkdir(parents=True)
    texts = ["Er waren 12 mannen.", "Zij liepen naar huis."]
    chunks = []
    for i, text in enumerate(texts):
        spoken = normalize(text, "en").text
        chunks.append({
            "id": f"chunk-{i:05d}", "index": i, "chapter_id": "ch0", "block_id": f"b{i}", "sentence_ids": [f"b{i}:s0"],
            "char_start": 0, "char_end": len(text), "text": text, "normalized_text": spoken,
            "text_hash": pronunciation.chunk_hash(spoken), "gap_before_ms": 0, "is_heading": False, "language": "en",
        })
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "text.json").write_text(json.dumps({"chapters": [{"id": "ch0", "language": "en"}], "blocks": []}))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id, language, language_version) "
        "VALUES ('d1', 'T', 'f.epub', 'ready', 'now', 'kokoro', 'af_heart', 'en', 3)"
    )
    for k, v in cols.items():
        await write(db, f"UPDATE documents SET {k} = ? WHERE id = 'd1'", (v,))
    audio_dir = audio_store.chunk_audio_dir("d1", "kokoro", "af_heart", 1.0)
    audio_dir.mkdir(parents=True)
    for c in chunks:
        (audio_dir / f"{c['id']}.opus").write_bytes(b"x")
        (audio_dir / f"{c['id']}.json").write_text(json.dumps({"text_hash": c["text_hash"], "duration_s": 1.0, "words": []}))
        await write(
            db,
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, updated_at) "
            "VALUES ('d1', ?, 'kokoro', 'af_heart', 1.0, 'ready', 'now')",
            (c["id"],),
        )
    monkeypatch.setattr(client.app.state.scheduler, "retarget", lambda doc_id: None)
    return doc_dir


def _chunks(doc_dir):
    return json.loads((doc_dir / "chunks.json").read_text())


async def test_choosing_a_language_remakes_only_the_audio_that_changes(client, monkeypatch):
    doc_dir = await _chosen_language_doc(client, monkeypatch)
    before = _chunks(doc_dir)
    assert "twelve" in before[0]["normalized_text"]

    impact = (await client.get("/api/docs/d1/language-impact?language=nl")).json()
    assert impact == {"changed_chunks": 1, "prepared_chunks": 1}
    assert _chunks(doc_dir) == before  # only looked

    doc = (await client.patch("/api/docs/d1/details", json={"language": "nl"})).json()
    assert (doc["language"], doc["detected_language"], doc["language_override"]) == ("nl", "en", "nl")
    after = _chunks(doc_dir)
    assert "12" in after[0]["normalized_text"] and after[0]["text_hash"] != before[0]["text_hash"]
    assert after[1]["text_hash"] == before[1]["text_hash"]
    assert {c["language"] for c in after} == {"nl"}
    rows = await client.app.state.db.execute_fetchall("SELECT chunk_id FROM chunk_audio WHERE doc_id = 'd1'")
    assert [r["chunk_id"] for r in rows] == ["chunk-00001"]


async def test_automatic_restores_the_detected_language(client, monkeypatch):
    doc_dir = await _chosen_language_doc(client, monkeypatch)
    before = _chunks(doc_dir)
    await client.patch("/api/docs/d1/details", json={"language": "nl"})
    doc = (await client.patch("/api/docs/d1/details", json={"language": None})).json()
    assert (doc["language"], doc["language_override"]) == ("en", None)
    assert _chunks(doc_dir) == before


async def test_other_details_leave_the_chosen_language_alone(client, monkeypatch):
    await _chosen_language_doc(client, monkeypatch)
    await client.patch("/api/docs/d1/details", json={"language": "nl"})
    doc = (await client.patch("/api/docs/d1/details", json={"author": "Iemand"})).json()
    assert doc["language"] == "nl"


async def test_choosing_a_language_is_refused_when_unknown_or_while_extracting(client, monkeypatch):
    await _chosen_language_doc(client, monkeypatch, status="extracting")
    assert (await client.patch("/api/docs/d1/details", json={"language": "nl"})).status_code == 409
    assert (await client.patch("/api/docs/d1/details", json={"language": "klingonish"})).status_code == 400
    assert (await client.patch("/api/docs/d1/details", json={"author": "x"})).status_code == 200


async def test_a_downloaded_book_is_queued_again_for_the_changed_parts(client, monkeypatch):
    await _chosen_language_doc(client, monkeypatch, audio_mode="full", prepared_at="now")
    doc = (await client.patch("/api/docs/d1/details", json={"language": "nl"})).json()
    assert doc["prepared_at"] is None
    assert [i["doc_id"] for i in (await client.get("/api/generation")).json()["items"]] == ["d1"]


@pytest.mark.parametrize("audio_mode", ["stream", "full"])
async def test_the_scheduler_forgets_the_old_text_when_the_language_changes(client, monkeypatch, audio_mode):
    """#226: it went on making parts from the chunks it read before."""
    from app.services import generation

    await _chosen_language_doc(client, monkeypatch, audio_mode=audio_mode)
    told = []
    monkeypatch.setattr(client.app.state.scheduler, "text_changed", told.append)

    async def after_revoice(*_args):
        pass

    monkeypatch.setattr(generation, "after_revoice", after_revoice)
    await client.patch("/api/docs/d1/details", json={"language": "nl"})
    assert told == ["d1"]
    await client.patch("/api/docs/d1/details", json={"title": "Other"})  # no new language: nothing to forget
    assert told == ["d1"]


async def test_the_chosen_language_reaches_a_re_extraction_and_survives_it(client, monkeypatch):
    from app.services import extraction
    from app.services.events import EventBus

    doc_dir = await _chosen_language_doc(client, monkeypatch, language_override="nl", total_words=8)
    seen = []

    async def fake_pool(fn, source, opts, *rest):
        seen.append(opts)
        return {"title": "T", "page_count": 1, "chapter_count": 1, "chunk_count": 2, "total_words": 8, "language": "en"}

    monkeypatch.setattr(extraction_pool, "run_in_pool", fake_pool)
    monkeypatch.setattr(extraction.audio_rematch, "install", lambda d: None)
    (doc_dir / "source.epub").write_bytes(b"")
    await extraction.run_extraction(
        db=client.app.state.db, bus=EventBus(), doc_id="d1", doc_dir=doc_dir,
        source_file_path=doc_dir / "source.epub", opts_dict={"fallback_title": "T"},
    )
    assert seen[0]["language"] == "nl"
    doc = (await client.get("/api/docs/d1")).json()
    assert (doc["language"], doc["detected_language"]) == ("nl", "en")


@pytest.mark.parametrize("how", ["the database fails", "killed"])
async def test_a_language_that_was_only_half_changed_leaves_no_old_audio_as_ready(client, monkeypatch, how):
    """The text is stored before the rows: old audio still said `ready`."""
    from app.services import audio_store, startup_repairs

    class Killed(BaseException):
        pass

    await _chosen_language_doc(client, monkeypatch, audio_mode="full", background_synthesis=1, queue_position=0)
    app, db = client.app, client.app.state.db
    app.state.scheduler.set_downloads_paused(True)
    doc_dir = config.get_docs_dir() / "d1"
    transaction = db.transaction

    def fails():
        raise OSError("database or disk is full") if how == "the database fails" else Killed()

    with monkeypatch.context() as m:
        m.setattr(db, "transaction", fails)
        with pytest.raises((OSError, Killed)):
            await doc_language.set_override(db, doc_dir, "d1", "nl")
    assert db.transaction == transaction
    # Its first part is still to be made, so this isn't a prepared book.
    await app.state.scheduler.complete_if_finished("d1")
    assert (await client.get("/api/docs/d1")).json()["prepared_at"] is None

    if how == "the database fails":  # they try again
        assert (await client.patch("/api/docs/d1/details", json={"language": "nl"})).status_code == 200
        queued = (await client.get("/api/generation")).json()["items"]
        assert [i["doc_id"] for i in queued] == ["d1"], "its changed part has to be made"
    else:
        await startup_repairs.backfill_normalization_fixes(db, config.get_docs_dir())
    rows = await db.execute_fetchall("SELECT chunk_id FROM chunk_audio WHERE doc_id = 'd1' AND status = 'ready'")
    assert [r["chunk_id"] for r in rows] == ["chunk-00001"]
    assert not (doc_dir / ".unsettled").exists()
    assert audio_store.opus_path("d1", "kokoro", "af_heart", 1.0, "chunk-00001").exists()


@pytest.mark.parametrize("last", [None, "fr"])
async def test_the_language_chosen_last_stays(client, monkeypatch, last):
    """Chosen while the one before was being stored: "Automatic" was compared
    with what the book had before both, and lost."""
    from app.services import chunk_store

    doc_dir = await _chosen_language_doc(client, monkeypatch)
    writing, go_on, put = threading.Event(), threading.Event(), chunk_store.write_dir_sync

    def slow(*args, **kwargs):
        writing.set()
        assert go_on.wait(10)
        put(*args, **kwargs)

    monkeypatch.setattr(chunk_store, "write_dir_sync", slow)
    first = asyncio.create_task(client.patch("/api/docs/d1/details", json={"language": "nl"}))
    assert await asyncio.to_thread(writing.wait, 10)
    second = asyncio.create_task(client.patch("/api/docs/d1/details", json={"language": last}))
    await asyncio.sleep(0.2)
    go_on.set()
    assert [r.status_code for r in await asyncio.gather(first, second)] == [200, 200]
    assert (await client.get("/api/docs/d1")).json()["language_override"] == last
    assert {c["language"] for c in _chunks(doc_dir)} == {last or "en"}


async def test_saving_the_same_language_changes_nothing(client, monkeypatch):
    doc_dir = await _chosen_language_doc(client, monkeypatch, language_override="en")
    before = (doc_dir / "chunks.json").stat().st_mtime_ns
    r = await client.patch("/api/docs/d1/details", json={"title": "Other", "language": "en"})
    assert (r.status_code, r.json()["title"]) == (200, "Other")
    assert (doc_dir / "chunks.json").stat().st_mtime_ns == before
    await write(client.app.state.db, "UPDATE documents SET status = 'extracting' WHERE id = 'd1'")
    (doc_dir / ".unsettled").write_text("[]")
    assert (await client.patch("/api/docs/d1/details", json={"language": "en"})).status_code == 200


async def _next_start(client) -> None:
    from app.services import shutdown

    shutdown.reset()  # an earlier test's app leaves it set
    await run_the_check(client.app)


async def _killed_while_changing(client, monkeypatch, language: str, when: str) -> None:
    """Kotoba is killed while the book's language changes to `language`."""
    from app.services import chunk_store

    class Killed(BaseException):
        pass

    def killed(*_args, **_kwargs):
        raise Killed

    db = client.app.state.db
    with monkeypatch.context() as m:
        if when == "before the text":
            m.setattr(chunk_store, "write_dir_sync", killed)
        else:
            m.setattr(db, "transaction", killed)
        with pytest.raises(Killed):
            await doc_language.set_override(db, config.get_docs_dir() / "d1", "d1", language)


@pytest.mark.parametrize("when", ["before the text", "after the text"])
@pytest.mark.parametrize("language", ["nl", "en"])  # "en": no part is spoken differently
async def test_a_language_change_that_was_killed_is_finished_by_the_next_start(client, monkeypatch, language, when):
    """The text was in the new language, the book said the old one, for good."""
    doc_dir = await _chosen_language_doc(client, monkeypatch, audio_mode="full", prepared_at="now")
    await _killed_while_changing(client, monkeypatch, language, when)
    assert (await client.get("/api/docs/d1")).json()["language_override"] is None
    await _next_start(client)
    doc = (await client.get("/api/docs/d1")).json()
    assert doc["language_override"] == language and {c["language"] for c in _chunks(doc_dir)} == {language}
    assert (doc["prepared_at"] is None) is (language == "nl"), "its changed part is made again"
    rows = await client.app.state.db.execute_fetchall("SELECT chunk_id FROM chunk_audio WHERE doc_id = 'd1' AND status = 'ready'")
    assert "chunk-00001" in [r["chunk_id"] for r in rows] and len(rows) == (1 if language == "nl" else 2)
    assert not [p.name for p in doc_dir.iterdir() if p.name.startswith(".")]


@pytest.mark.parametrize("later", ["fr", None])
async def test_a_later_choice_wins_from_a_language_change_that_was_killed(client, monkeypatch, later):
    """Also the language that the book still showed: that brings its text back."""
    doc_dir = await _chosen_language_doc(client, monkeypatch)
    before = _chunks(doc_dir)
    await _killed_while_changing(client, monkeypatch, "nl", "after the text")
    assert (await client.patch("/api/docs/d1/details", json={"language": later})).status_code == 200
    for _ in range(2):
        await _next_start(client)
        assert (await client.get("/api/docs/d1")).json()["language_override"] == later
        assert {c["language"] for c in _chunks(doc_dir)} == {later or "en"}
    if later is None:
        assert [c["text_hash"] for c in _chunks(doc_dir)] == [c["text_hash"] for c in before]


async def test_a_killed_change_chosen_again_makes_the_changed_parts(client, monkeypatch):
    """The start's check was done with the rows by then, and forgot which."""
    from app.services import unsettled

    doc_dir = await _chosen_language_doc(client, monkeypatch, audio_mode="full", prepared_at="now")
    await _killed_while_changing(client, monkeypatch, "nl", "after the text")
    await unsettled.settle(client.app.state.db, "d1", doc_dir)
    doc = (await client.patch("/api/docs/d1/details", json={"language": "nl"})).json()
    assert (doc["language_override"], doc["prepared_at"]) == ("nl", None)


@pytest.mark.parametrize("finishing", [False, True])
@pytest.mark.parametrize("when", ["stored", "settled"])
async def test_a_downloaded_book_is_made_again_when_killed_after_its_language_was_stored(client, monkeypatch, when, finishing):
    """It stayed "prepared" without its changed parts: nothing was left to say
    that they had to be made. `finishing`: by the start after another kill."""
    from app.services import mixed_voices

    class Killed(BaseException):
        pass

    doc_dir = await _chosen_language_doc(client, monkeypatch, audio_mode="full", prepared_at="now")
    db, settle = client.app.state.db, mixed_voices.settle_doc
    if finishing:
        await _killed_while_changing(client, monkeypatch, "nl", "after the text")

    async def killed(*args):
        if (await client.get("/api/docs/d1")).json()["language_override"] != "nl":
            return await settle(*args)  # the start's check, before it finishes the change
        if when == "settled":
            await settle(*args)
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(mixed_voices, "settle_doc", killed)
        with pytest.raises(Killed):
            await (_next_start(client) if finishing else doc_language.set_override(db, doc_dir, "d1", "nl"))
    await _next_start(client)
    doc = (await client.get("/api/docs/d1")).json()
    queued = [i["doc_id"] for i in (await client.get("/api/generation")).json()["items"]]
    assert (doc["language_override"], doc["prepared_at"], queued) == ("nl", None, ["d1"])
    # Once it is made it stays so.
    await write(db, "UPDATE documents SET prepared_at = 'later', queue_position = NULL, background_synthesis = 0 WHERE id = 'd1'")
    await _next_start(client)
    assert (await client.get("/api/docs/d1")).json()["prepared_at"] == "later"


async def test_a_change_that_failed_before_the_text_was_replaced_is_not_done_later(client, monkeypatch):
    """They were told that it failed."""
    from app.services import chunk_store

    def full(*_args, **_kwargs):
        raise OSError("disk is full")

    doc_dir = await _chosen_language_doc(client, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(chunk_store, "write_dir_sync", full)
        with pytest.raises(OSError):
            await doc_language.set_override(client.app.state.db, doc_dir, "d1", "nl")
    await _next_start(client)
    assert (await client.get("/api/docs/d1")).json()["language_override"] is None
    assert {c["language"] for c in _chunks(doc_dir)} == {"en"}


async def test_a_change_that_was_stored_is_not_done_again(client, monkeypatch):
    """Killed just before its note was removed; then another choice was stored."""
    doc_dir = await _chosen_language_doc(client, monkeypatch, language_override="fr")
    (doc_dir / ".language-change").write_text(json.dumps({"from": None, "to": "nl"}))
    await _next_start(client)
    assert (await client.get("/api/docs/d1")).json()["language_override"] == "fr"
    assert not (doc_dir / ".language-change").exists()


async def test_a_check_leaves_the_marker_of_a_later_language_change(client, monkeypatch):
    """The check of the start was still settling an older one when a change
    failed halfway: its rows of the old text kept saying `ready`."""
    from app.services import mixed_voices, unsettled

    doc_dir = await _chosen_language_doc(client, monkeypatch)
    db = client.app.state.db
    unsettled.mark(doc_dir, ["chunk-00000"])  # the same part as the change below
    inside, go_on, settle_doc = asyncio.Event(), asyncio.Event(), mixed_voices.settle_doc

    async def slow(*args):
        await settle_doc(*args)
        inside.set()
        await go_on.wait()

    monkeypatch.setattr(mixed_voices, "settle_doc", slow)
    check = asyncio.create_task(unsettled.settle(db, "d1", doc_dir))
    await inside.wait()

    def fails():
        raise OSError("database or disk is full")

    with monkeypatch.context() as m:
        m.setattr(db, "transaction", fails)
        with pytest.raises(OSError):
            await doc_language.set_override(db, doc_dir, "d1", "nl")
    go_on.set()
    await check
    assert unsettled.parts(doc_dir) == ["chunk-00000"]
    await unsettled.settle(db, "d1", doc_dir)
    assert not unsettled.marker(doc_dir).exists()
    rows = await db.execute_fetchall("SELECT chunk_id FROM chunk_audio WHERE doc_id = 'd1' AND status = 'ready'")
    assert [r["chunk_id"] for r in rows] == ["chunk-00001"]


async def test_a_book_read_again_while_its_language_changes_is_read_in_the_new_one(client, monkeypatch):
    from app.services import chunk_store, extraction
    from app.services.events import EventBus

    doc_dir = await _chosen_language_doc(client, monkeypatch, total_words=8)
    db = client.app.state.db
    writing, go_on = threading.Event(), threading.Event()
    put, seen = chunk_store.write_dir_sync, []

    def slow(*args, **kwargs):
        writing.set()
        assert go_on.wait(10)
        put(*args, **kwargs)

    async def fake_pool(fn, source, opts, *rest):
        seen.append(opts.get("language"))
        return {"title": "T", "page_count": 1, "chapter_count": 1, "chunk_count": 2, "total_words": 8, "language": "en"}

    monkeypatch.setattr(chunk_store, "write_dir_sync", slow)
    monkeypatch.setattr(extraction_pool, "run_in_pool", fake_pool)
    monkeypatch.setattr(extraction.audio_rematch, "install", lambda d: None)
    (doc_dir / "source.epub").write_bytes(b"")
    (doc_dir / ".unsettled").write_text("[]")
    changing = asyncio.create_task(doc_language.set_override(db, doc_dir, "d1", "nl"))
    await asyncio.to_thread(writing.wait, 10)
    reading = asyncio.create_task(extraction.run_extraction(
        db=db, bus=EventBus(), doc_id="d1", doc_dir=doc_dir,
        source_file_path=doc_dir / "source.epub", opts_dict={"fallback_title": "T"},
    ))
    await asyncio.sleep(0.3)
    go_on.set()
    await asyncio.gather(changing, reading)
    assert seen[0] == "nl"
    assert (await client.get("/api/docs/d1")).json()["language"] == "nl"
    assert not (doc_dir / ".unsettled").exists(), "that was about the text it had"

    doc_language.change_note(doc_dir).write_text(json.dumps({"from": "nl", "to": "fr", "changed": True}))
    await extraction.run_extraction(
        db=db, bus=EventBus(), doc_id="d1", doc_dir=doc_dir,
        source_file_path=doc_dir / "source.epub", opts_dict={"fallback_title": "T"},
    )
    assert not doc_language.change_note(doc_dir).exists(), "its text is in the language the book says"


async def test_books_added_before_a_model_spoke_their_language_get_a_voice(client, monkeypatch):
    """A Dutch book was read in English for good when Zonos' voices weren't
    known yet on the day it was added."""
    db = client.app.state.db
    for doc_id, voice in (("d1", "af_heart"), ("d2", "bf_emma"), ("d3", "af_heart"), ("d4", "af_heart")):
        await _add_doc(db, doc_id, voice_id=voice)
    await write(db, "UPDATE documents SET language = 'es' WHERE id != 'd3'")
    await write(db, "UPDATE documents SET language = 'en' WHERE id = 'd3'")
    await write(db, "UPDATE documents SET audio_mode = 'full' WHERE id = 'd4'")
    monkeypatch.setattr(client.app.state.engines, "voices", FakeEngines().voices)
    assert await doc_language.fit_voices(client.app) == 1
    # Not one the user chose a voice for, nor a downloaded one.
    assert [await _voice(db, d) for d in ("d1", "d2", "d3", "d4")] == ["em_alex", "bf_emma", "af_heart", "af_heart"]
    assert await doc_language.fit_voices(client.app) == 0


async def test_a_book_added_to_learning_gets_a_voice_in_its_language(client, monkeypatch):
    db = client.app.state.db
    await _add_doc(db, "d1")
    await write(db, "UPDATE documents SET language = 'es' WHERE id = 'd1'")

    async def voices(engine_id):
        return VOICES

    monkeypatch.setattr(client.app.state.engines, "voices", voices)
    sub = await client.app.state.bus.subscribe("*")
    phone = await client.app.state.bus.subscribe(REMOTE_TOPIC)
    r = await client.patch("/api/docs/d1/settings", json={"learning": True})
    assert (r.json()["learning"], r.json()["voice_id"]) == (True, "em_alex")
    # The computer's window hears of it, also when the phone did it.
    event, data = await asyncio.wait_for(sub.queue.get(), timeout=5)
    while event != "doc.learning":
        event, data = await asyncio.wait_for(sub.queue.get(), timeout=5)
    assert (data["doc_id"], data["learning"], data["voice_id"]) == ("d1", True, "em_alex")
    assert await asyncio.wait_for(phone.queue.get(), timeout=5) == (event, data)
    await client.app.state.bus.unsubscribe(REMOTE_TOPIC, phone)
    await client.app.state.bus.unsubscribe("*", sub)


async def test_closing_kotoba_during_the_backfill_stores_nothing(client, closing_pool):
    db = client.app.state.db
    for doc_id in ("one", "two"):
        await _add_doc(db, doc_id)
        _write_text_json(doc_id, language="fr")
    await write(db, "UPDATE documents SET language_version = NULL")
    calls = closing_pool()
    assert await doc_language.backfill(db, config.get_docs_dir()) == 0
    rows = await db.execute_fetchall("SELECT id FROM documents WHERE language_version IS NULL")
    assert len(rows) == 2 and len(calls) == 1


async def test_a_worker_that_dies_says_nothing_about_the_book(client, dying_worker):
    db = client.app.state.db
    for doc_id in ("one", "two"):
        await _add_doc(db, doc_id)
        _write_text_json(doc_id, language="fr")
    await write(db, "UPDATE documents SET language_version = NULL")
    dying = dying_worker("one")
    assert await doc_language.backfill(db, config.get_docs_dir()) == 1
    rows = await db.execute_fetchall("SELECT id, language FROM documents WHERE language_version IS NULL")
    assert [(r["id"], r["language"]) for r in rows] == [("one", None)]
    dying.clear()
    assert await doc_language.backfill(db, config.get_docs_dir()) == 1, "the next start reads it"
