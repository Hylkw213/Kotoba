"""Learning editions: pairing, matching, corrections, translation."""

from __future__ import annotations

import asyncio
import errno
import json
import sys
import threading
import types

import httpx
import numpy as np
import pytest

from app import config
from app.config import get_docs_dir
from app.services.doc_language import LANGUAGE_VERSION
from app.services.events import GLOBAL_TOPIC, REMOTE_TOPIC
from app.services.learning import assets, editions, embed, reference, translate, worker
from tests.dbwrite import write
from tests.test_bookmarks import add_doc, write_text

ES = [["El mar estaba en calma.", "Nadie habló."], ["Sonó una campana.", "El capitán bajó.", "Fin."]]
EN = [["The sea was calm.", "Nobody spoke."], ["A bell rang.", "The captain came down.", "The end."]]
MEANING = {t: i for books in (ES, EN) for i, t in enumerate(s for b in books for s in b)}


class FakeEmbedder:
    def __init__(self, folder, **_):
        pass

    def embed(self, texts, progress=None):
        rng = np.random.default_rng(5)
        directions = rng.normal(size=(200, 48))
        rows = [directions[MEANING.get(t, 100 + len(t))] for t in texts]
        out = np.stack(rows)
        return (out / np.linalg.norm(out, axis=1, keepdims=True)).astype(np.float32)


@pytest.fixture
def models(monkeypatch):
    """No model and no other process: jobs run in a thread, in this one."""

    async def run(fn, *args, on_event=None):
        events = []
        try:
            result = await asyncio.to_thread(fn, *args, lambda *e: events.append(e))
        except Exception as exc:
            raise worker.JobFailed(str(exc)) from exc
        for e in events:
            if on_event is not None:
                await on_event(*e)
        return result

    monkeypatch.setattr(worker, "run", run)
    monkeypatch.setattr(assets, "is_downloaded", lambda model: True)
    monkeypatch.setattr(embed, "Embedder", FakeEmbedder)


async def two_books(client):
    await add_doc(client, "es", ES)
    await add_doc(client, "en", EN)
    # With the version, so the backfill of the app's start leaves them alone
    # (on a busy computer it runs after this, and guessed another language).
    for code in ("es", "en"):
        await write(
            client.app.state.db,
            "UPDATE documents SET language = ?, language_version = ? WHERE id = ?",
            (code, LANGUAGE_VERSION, code),
        )


async def settled(client, doc_id="es"):
    for _ in range(300):
        state = (await client.get(f"/api/docs/{doc_id}/reference")).json()
        if state["status"] in ("ready", "failed"):
            return state
        await asyncio.sleep(0.02)
    raise AssertionError(state)


async def matches(client):
    data = (await client.get("/api/docs/es/reference/text")).json()
    return [(left, right, text) for left, right, text, _ in data["matches"]]


async def test_pairing_two_editions(client, models):
    await two_books(client)
    assert (await client.get("/api/docs/es/reference")).json() is None
    assert (await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})).status_code == 200
    state = await settled(client)
    assert state["status"] == "ready" and state["covered"] == 1.0
    assert state["kind"] == "edition" and state["language"] == "en" and state["reference_title"] == "T"
    found = await matches(client)
    assert found[1] == (["b0:s1"], ["b0:s1"], "Nobody spoke.")
    data = (await client.get("/api/docs/es/reference/text")).json()
    assert data["chapters"] == {"ch0": {"refs": ["ch0"], "manual": False, "covered": 1.0}}

    assert (await client.delete("/api/docs/es/reference")).status_code == 204
    assert (await client.get("/api/docs/es/reference/text")).status_code == 404


async def test_the_phone_hears_of_a_new_translation(client, models):
    await two_books(client)
    sub = await client.app.state.bus.subscribe(REMOTE_TOPIC)
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await settled(client)
    while True:
        event, data = await asyncio.wait_for(sub.queue.get(), timeout=5)
        assert event == "reference.changed" and data["doc_id"] == "es"
        if data["text_changed"] and data["reference"]["status"] == "ready":
            break
    await client.app.state.bus.unsubscribe(REMOTE_TOPIC, sub)


async def test_what_cant_be_paired(client, models):
    await two_books(client)
    put = lambda body: client.put("/api/docs/es/reference", json=body)  # noqa: E731
    assert (await put({})).status_code == 422
    assert (await put({"reference_document_id": "es"})).status_code == 422
    assert (await put({"reference_document_id": "nope"})).status_code == 404
    assert (await put({"translate_to": "es"})).status_code == 409
    await write(client.app.state.db, "UPDATE documents SET language = 'es' WHERE id = 'en'")
    assert (await put({"reference_document_id": "en"})).status_code == 409


async def test_a_match_corrected_by_hand_survives_a_reextract(client, models):
    await two_books(client)
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await settled(client)
    fix = {"sentence_ids": ["b1:s1"], "reference_sentence_ids": ["b1:s1", "b1:s2"]}
    assert (await client.post("/api/docs/es/reference/fixes", json=fix)).status_code == 204
    found = await matches(client)
    assert (["b1:s1"], ["b1:s1", "b1:s2"], "The captain came down. The end.") in found
    assert not any(left == ["b1:s2"] for left, _, _ in found)  # "Fin." lost its match to it
    bad = {"sentence_ids": ["b9:s9"], "reference_sentence_ids": []}
    assert (await client.post("/api/docs/es/reference/fixes", json=bad)).status_code == 422

    # The book is read again and every id moves on by one block.
    write_text("es", [["Un prólogo."], *ES])
    await client.app.state.bus.publish(GLOBAL_TOPIC, "extract.done", {"doc_id": "es"})
    for _ in range(300):
        found = await matches(client)
        if any(left == ["b2:s1"] for left, _, _ in found):
            break
        await asyncio.sleep(0.02)
    assert (["b2:s1"], ["b1:s1", "b1:s2"], "The captain came down. The end.") in found


async def test_a_chapter_without_a_counterpart(client, models):
    await two_books(client)
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await settled(client)
    assert (await client.put("/api/docs/es/reference/chapters", json={"chapters": {"x": []}})).status_code == 422
    await client.put("/api/docs/es/reference/chapters", json={"chapters": {"ch0": []}})
    assert (await settled(client))["covered"] == 0.0
    await client.put("/api/docs/es/reference/chapters", json={"chapters": {"ch0": None}})
    assert (await settled(client))["covered"] == 1.0


async def test_a_failure_is_shown_and_can_be_tried_again(client, models, monkeypatch):
    await two_books(client)
    monkeypatch.setattr(embed, "Embedder", None)
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    state = await settled(client)
    assert state["status"] == "failed" and state["error"]
    monkeypatch.setattr(embed, "Embedder", FakeEmbedder)
    await client.post("/api/docs/es/reference/retry")
    assert (await settled(client))["status"] == "ready"


async def test_translating_goes_on_where_it_was(client, models, monkeypatch):
    await two_books(client)
    asked = []

    def fake(folder, target, sentences, cache_file, report):
        have = translate.load_cache(translate.Path(cache_file))
        with open(cache_file, "a", encoding="utf-8") as f:
            f.write("\n")
            for s in sentences:
                if translate.key(s) not in have:
                    asked.append(s)
                    f.write(json.dumps([translate.key(s), f"{target}:{s}"]) + "\n")
        return len(sentences)

    monkeypatch.setattr(translate, "translate", fake)
    doc_dir = config.get_docs_dir() / "es"
    cache = translate.cache_path(doc_dir, "nl")
    cache.write_text(json.dumps([translate.key(ES[0][0]), "De zee was kalm."]) + '\n["half a li')
    await client.put("/api/docs/es/reference", json={"translate_to": "nl"})
    state = await settled(client)
    assert state["kind"] == "translation" and state["covered"] == 1.0 and state["language"] == "nl"
    assert ES[0][0] not in asked and len(asked) == 4
    assert (await matches(client))[0] == (["b0:s0"], [], "De zee was kalm.")
    fix = {"sentence_ids": ["b1:s1"], "reference_sentence_ids": []}
    assert (await client.post("/api/docs/es/reference/fixes", json=fix)).status_code == 409


async def test_a_translation_says_how_far_it_is(client, models, monkeypatch):
    await two_books(client)
    go = threading.Event()

    async def fake_run(fn, *args, on_event=None):
        for done in (0, 1, 3):
            await on_event("translating", done, 5)
            await asyncio.sleep(0.01)
        await asyncio.to_thread(go.wait, 5)
        return 5

    monkeypatch.setattr(worker, "run", fake_run)
    await client.put("/api/docs/es/reference", json={"translate_to": "nl"})
    for _ in range(300):
        state = (await client.get("/api/docs/es/reference")).json()
        if state["done"] == 3:
            break
        await asyncio.sleep(0.01)
    go.set()
    assert (state["stage"], state["pct"], state["total"]) == ("translating", 60, 5) and state["eta_s"] is not None
    done = await settled(client)
    assert (done["done"], done["total"], done["eta_s"]) == (None, None, None)


def test_the_time_left_goes_by_the_latest_pace():
    pace = editions.Pace()
    assert pace.left(600, 10_000, 0) is None  # before the model is loaded
    assert pace.left(624, 10_000, 60) is None  # one batch: no pace yet
    assert pace.left(648, 10_000, 72) == 4676
    for n in range(editions.PACE_REPORTS):  # it goes twice as fast now
        left = pace.left(652 + 4 * n, 10_000, 73 + n)
    assert left == round((10_000 - (648 + 4 * editions.PACE_REPORTS)) / 4)


def test_translating_saves_and_reports_each_batch_as_it_is_done(tmp_path, monkeypatch):
    """Not only at the end of a round: a short book is less than one."""
    asked, reports = [], []

    class Result:
        def __init__(self, text):
            self.hypotheses = [[text]]

    class Pending:
        def __init__(self, n, text):
            self.n, self.text = n, text

        def done(self):  # the second batch once the first has been reported
            return self.n < 2 or len(reports) > 2

        def result(self):
            return Result(self.text)

    class Translator:
        def __init__(self, *_args, **_kwargs):
            pass

        def translate_batch(self, tokens, **_kwargs):
            asked.extend(tokens)
            return [Pending(n, f"T{n}") for n in range(len(tokens))]

    class Pieces:
        def __init__(self, _path):
            pass

        def encode(self, text, out_type):
            return [text]

        def decode(self, tokens):
            return tokens[0]

    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(Translator=Translator))
    monkeypatch.setitem(sys.modules, "sentencepiece", types.SimpleNamespace(SentencePieceProcessor=Pieces))
    monkeypatch.setattr(translate, "POLL_S", 0)
    cache = tmp_path / "t.jsonl"

    def report(_stage, done, total):
        reports.append((done, total, len(translate.load_cache(cache))))

    assert translate.translate("m", "es", ["a", "b", "* * *", "c", "d"], str(cache), report) == 5
    assert len(asked) == 4
    # Before and after loading the model, then as each batch is done and saved.
    assert reports == [(0, 5, 0), (0, 5, 0), (3, 5, 3), (5, 5, 5)]
    have = translate.load_cache(cache)
    assert [have[translate.key(s)] for s in ("a", "b", "* * *", "c", "d")] == ["T0", "T1", "* * *", "T2", "T3"]


def test_a_chapter_beside_another_text_is_no_match():
    chapter_of = {"a": 0, "b": 0, "c": 1, "d": 1}
    matches = [[["a"], ["1"], "x", 0.43], [["b"], ["2"], "x", 0.24], [["c"], ["3"], "x", 0.02], [["d"], ["4"], "x", 1.04]]
    # One doubtful match ("Chapter XXX.") in a good chapter is no reason.
    assert reference.unrelated_chapters(matches, chapter_of) == {0}


def fake_translator(asked):
    def fake(folder, target, sentences, cache_file, report):
        with open(cache_file, "a", encoding="utf-8") as f:
            for s in sentences:
                asked.append(s)
                f.write(json.dumps([translate.key(s), f"{target}:{s}"]) + "\n")
        return len(sentences)

    return fake


async def until(client, wanted):
    for _ in range(300):
        found = (await client.get("/api/docs/es/reference/text")).json()["matches"]
        if wanted(found):
            return found
        await asyncio.sleep(0.02)
    raise AssertionError(found)


async def test_the_machine_translates_what_the_other_book_lacks(client, models, monkeypatch):
    asked = []
    monkeypatch.setattr(translate, "translate", fake_translator(asked))
    await two_books(client)
    poem = ["Verso uno.", "Verso dos."]
    write_text("es", [ES[0], poem, ES[1]])
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    state = await settled(client)
    assert state["covered"] == pytest.approx(5 / 7)  # of the real book only
    found = await until(client, lambda ms: len(ms) == 7)
    assert asked == poem
    assert found[1][:3] == [["b0:s1"], ["b0:s1"], "Nobody spoke."]
    assert found[2] == [["b1:s0"], [], "en:Verso uno.", 1.0]

    # "No counterpart" by hand: translated too, by hand still, and matching again keeps both.
    fix = {"sentence_ids": ["b2:s2"], "reference_sentence_ids": []}
    assert (await client.post("/api/docs/es/reference/fixes", json=fix)).status_code == 204
    by_hand = [["b2:s2"], [], "en:Fin.", None]
    await until(client, lambda ms: by_hand in ms)
    await client.post("/api/docs/es/reference/retry")
    await settled(client)
    found = await until(client, lambda ms: by_hand in ms and len(ms) == 7)
    assert asked == [*poem, "Fin."]  # nothing twice

    # A real match by hand takes the machine's place.
    fix = {"sentence_ids": ["b2:s2"], "reference_sentence_ids": ["b1:s2"]}
    assert (await client.post("/api/docs/es/reference/fixes", json=fix)).status_code == 204
    assert [["b2:s2"], ["b1:s2"], "The end.", None] in (await client.get("/api/docs/es/reference/text")).json()["matches"]


async def test_gaps_wait_for_the_user_when_the_translator_must_be_downloaded(client, models, monkeypatch):
    asked = []
    monkeypatch.setattr(translate, "translate", fake_translator(asked))
    here = set()
    monkeypatch.setattr(assets, "is_downloaded", lambda model: model is assets.MATCHER or model.id in here)
    monkeypatch.setattr(assets, "download", lambda model_id, report: here.add(model_id))
    await two_books(client)
    write_text("es", [["Verso uno."], *ES])
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await settled(client)
    await asyncio.sleep(0.1)
    assert not asked and len(await matches(client)) == 5
    assert (await client.post("/api/docs/es/reference/gaps")).json()["status"] == "ready"
    await until(client, lambda ms: ms[0] == [["b0:s0"], [], "en:Verso uno.", 1.0])


async def test_a_failure_in_the_gaps_leaves_the_pair_alone(client, models, monkeypatch):
    def broken(*_):
        raise RuntimeError("out of memory")

    monkeypatch.setattr(translate, "translate", broken)
    await two_books(client)
    write_text("es", [["Verso uno."], *ES])
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    for _ in range(300):
        state = (await client.get("/api/docs/es/reference")).json()
        if state["error"]:
            break
        await asyncio.sleep(0.02)
    assert state["status"] == "ready" and state["error"] == "out of memory" and state["stage"] is None
    assert len(await matches(client)) == 5
    monkeypatch.setattr(translate, "translate", fake_translator([]))
    assert (await client.post("/api/docs/es/reference/gaps")).json()["error"] is None
    await until(client, lambda ms: len(ms) == 6)


async def idle(client):
    """Nothing runs or waits for a turn."""
    jobs = client.app.state.editions
    for _ in range(300):
        if jobs._current is None and not jobs._wake.is_set():
            await asyncio.sleep(0.05)  # the look for a next one
            if jobs._current is None:
                return
        await asyncio.sleep(0.02)
    raise AssertionError("still busy")


async def test_a_book_back_from_the_trash_gets_the_turn_it_missed(client, models, monkeypatch):
    go_on = threading.Event()
    translator = fake_translator([])

    def slow(*args):
        assert go_on.wait(10)
        return translator(*args)

    monkeypatch.setattr(translate, "translate", slow)
    await two_books(client)
    await client.put("/api/docs/en/reference", json={"translate_to": "nl"})
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await client.delete("/api/docs/es")
    go_on.set()
    await settled(client, "en")
    await idle(client)
    await client.post("/api/docs/es/restore")
    assert (await settled(client))["status"] == "ready"


async def test_the_gaps_of_a_book_back_from_the_trash_are_translated(client, models, monkeypatch):
    started, go_on = threading.Event(), threading.Event()

    class Slow(FakeEmbedder):
        def embed(self, texts, progress=None):
            started.set()
            assert go_on.wait(10)
            return super().embed(texts, progress)

    monkeypatch.setattr(embed, "Embedder", Slow)
    monkeypatch.setattr(translate, "translate", fake_translator([]))
    await two_books(client)
    write_text("es", [["Verso uno."], *ES])
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    assert await asyncio.to_thread(started.wait, 10)
    await client.delete("/api/docs/es")
    go_on.set()
    await idle(client)
    await client.post("/api/docs/es/restore")
    await until(client, lambda ms: ms[0] == [["b0:s0"], [], "en:Verso uno.", 1.0])


def test_a_long_sentence_is_translated_whole_and_shown_in_parts():
    parts = ["Los rayos del sol penetraban radiantes en aquel retiro, pero cuando quemaban,", "el rinconcito quedaba envuelto en sombras,",
             "bien que éstas no eran tan profundas que no las penetrasen los fulgores de un sol lejano."]
    book = reference.Book([{"id": "a"}], ["1", "2", "3", "4"], ["Uno.", *parts], [0] * 4, [True, False, False, False], [False, False, True, True])
    assert reference.reading_order(book, None) == ["Uno.", " ".join(parts)]
    english = ("The rays of the sun penetrated radiantly into that retreat, but when they burned, the little corner was wrapped in "
               "shadows, though these were not so deep as not to be penetrated by the flashes of a distant sun.")
    shared = reference.divide_translation(parts, english)
    assert " ".join(t for _, _, t in shared) == english
    assert shared[-1][:2] == (2, 3) and shared[-1][2].startswith("though these were")
    # Nothing to cut the translation at: it goes with all of them.
    assert reference.divide_translation(parts, "word" * 60) == [(0, 3, "word" * 60)]


def test_translation_starts_where_the_reader_is(tmp_path):
    book = reference.Book([{"id": "a"}, {"id": "b"}], ["1", "2", "3", "4"], ["w", "x", "y", "z"], [0, 0, 1, 1], [True] * 4, [False] * 4)
    assert reference.reading_order(book, "4") == ["y", "z", "w", "x"]
    assert reference.reading_order(book, None) == ["w", "x", "y", "z"]


def _child(a, b, report):
    report("half", a)
    if b == 0:
        raise ValueError("no zero")
    return a / b


async def test_a_job_in_its_own_process():
    seen = []

    async def on_event(*e):
        seen.append(e)

    assert await worker.run(_child, 6, 3, on_event=on_event) == 2 and seen == [("half", 6)]
    with pytest.raises(worker.JobFailed, match="no zero"):
        await worker.run(_child, 1, 0)


def test_a_failed_download_says_what_to_do_about_it():
    def wrapped(cause: Exception) -> Exception:
        try:
            try:
                raise cause
            except Exception as exc:
                raise RuntimeError("cannot find the file on the Hub") from exc
        except RuntimeError as exc:
            return exc

    offline = "No internet connection, or the site is down"
    assert worker.failure_text(httpx.ConnectError("[Errno -2] Name or service not known")) == offline
    assert worker.failure_text(wrapped(ConnectionResetError())) == offline
    assert worker.failure_text(wrapped(OSError(errno.ENOSPC, "No space left on device"))) == "The disk is full"
    assert worker.failure_text(ValueError("no text")) == "no text"
    assert worker.failure_text(ValueError()) == "ValueError"


def test_the_translator_is_told_where_a_sentence_ends():
    # Without the end token it makes up a continuation, most of all for titles.
    assert translate.model_input(["<2en>", "El", "niño"]) == ["<2en>", "El", "niño", "</s>"]
    long = translate.model_input(["x"] * 1000)
    assert len(long) == translate.MAX_TOKENS and long[-1] == "</s>"


def test_a_translation_is_no_web_page():
    assert translate.tidy("they don &apos;t talk .") == "they don't talk."
    assert translate.tidy("Tom & Jerry ... !") == "Tom & Jerry ... !"


async def test_a_correction_of_part_of_an_earlier_one_keeps_the_rest(client, models):
    await two_books(client)
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await settled(client)
    for ours, theirs in ((["b1:s0", "b1:s1"], ["b1:s2"]), (["b1:s1"], ["b1:s1"])):
        assert (await client.post("/api/docs/es/reference/fixes", json={"sentence_ids": ours, "reference_sentence_ids": theirs})).status_code == 204
    before = await matches(client)
    assert (["b1:s0"], ["b1:s2"], "The end.") in before
    await client.post("/api/docs/es/reference/retry")
    await settled(client)
    assert await matches(client) == before


async def test_the_other_book_gets_another_language(client, models):
    await two_books(client)
    await write(client.app.state.db, "UPDATE documents SET language = 'nl' WHERE id = 'en'")  # taken for Dutch
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    assert (await settled(client))["language"] == "nl"
    assert (await client.patch("/api/docs/en/details", json={"language": "en"})).status_code == 200
    assert (await settled(client))["language"] == "en"
    assert (await client.get("/api/docs/es/reference/text")).json()["language"] == "en"


async def test_a_language_the_other_book_got_before_a_kill_is_followed_at_the_next_start(client, models):
    await two_books(client)
    db = client.app.state.db
    await write(db, "UPDATE documents SET language = 'nl' WHERE id = 'en'")
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    assert (await settled(client))["language"] == "nl"
    await client.app.state.editions.stop()
    await write(db, "UPDATE documents SET language_override = 'en' WHERE id = 'en'")  # killed right after
    await client.app.state.editions.start()
    assert (await settled(client))["language"] == "en"
    assert (await client.get("/api/docs/es/reference/text")).json()["language"] == "en"


async def test_a_job_stopped_while_it_starts_leaves_no_process():
    import multiprocessing

    before = set(multiprocessing.active_children())  # another test's
    job = asyncio.create_task(worker.run(_child, 6, 3))
    await asyncio.sleep(0)  # it is being started in a thread
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert set(multiprocessing.active_children()) <= before


async def test_a_pair_removed_while_it_is_being_corrected(client, models):
    """The request passed its checks, then the pair went."""
    await two_books(client)
    editions = client.app.state.editions
    await editions.set_chapters("es", {"ch0": []})
    await editions.fix("es", ["b0:s1"], [])
    assert (await client.get("/api/docs/es/reference")).json() is None


async def test_a_damaged_reference_text_is_made_again(client, models):
    await two_books(client)
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await settled(client)
    before = await matches(client)
    file = get_docs_dir() / "es" / reference.FILE
    for broken in (b"", file.read_bytes()[:50], None):
        if broken is None:
            file.unlink()
        else:
            file.write_bytes(broken)
        assert (await client.get("/api/docs/es/reference/text")).status_code == 409
        assert (await settled(client))["status"] == "ready"
        assert await matches(client) == before


async def test_damaged_caches_are_made_again(client, models, tmp_path):
    await two_books(client)
    await client.put("/api/docs/es/reference", json={"reference_document_id": "en"})
    await settled(client)
    caches = list((config.get_data_dir() / "learning" / "embeddings").glob("*.npy"))
    assert caches
    for broken in (b"", b"junk", caches[0].read_bytes()[:-3]):
        for file in caches:
            file.write_bytes(broken)
        await client.post("/api/docs/es/reference/retry")
        assert (await settled(client))["status"] == "ready"

    lines = tmp_path / "t.jsonl"
    lines.write_bytes(b'["a", "Hello"]\nnull\n["b", null]\n\xa6\xff\n["c", "Bye"]\n["d", "cut')
    assert translate.load_cache(lines) == {"a": "Hello", "c": "Bye"}
