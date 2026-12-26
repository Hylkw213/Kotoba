"""What language learning takes in from outside (downloads, books, a phone, a
backup) can't do more than it should (#325)."""

from __future__ import annotations

import asyncio
import gzip
import marshal
import tempfile

import httpx
import pytest

from app.services.learning import anki, assets, dictionary, tokens, worker


def test_a_word_list_someone_else_put_in_the_temp_folder_is_not_used(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    (tmp_path / "jieba.cache").write_bytes(marshal.dumps(({"PLANTED": 7}, 7)))
    monkeypatch.setattr(dictionary, "segment_words", dict)
    tokens._jieba.cache_clear()
    try:
        splitter, _ = tokens._jieba(-1)
        assert "PLANTED" not in splitter.FREQ and "北京" in splitter.FREQ
    finally:
        tokens._jieba.cache_clear()
    assert [p.name for p in tmp_path.iterdir()] == ["jieba.cache"]


def test_a_dictionary_can_not_read_a_file_of_this_computer(tmp_path):
    (tmp_path / "secret").write_text("SECRET")
    raw = tmp_path / "raw"
    raw.write_bytes(gzip.compress((
        f'<!DOCTYPE JMdict [<!ENTITY n "noun"><!ENTITY x SYSTEM "file://{tmp_path}/secret">]><JMdict><entry><r_ele><reb>あ</reb></r_ele>'
        "<sense><pos>&n;</pos><gloss>&x;</gloss></sense></entry></JMdict>"
    ).encode()))
    with pytest.raises(SyntaxError):
        list(dictionary._jmdict(raw, "eng"))


@pytest.fixture
def site(monkeypatch):
    """Downloads get what `answer(request)` says."""

    def use(answer):
        real = httpx.Client
        monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))

    return use


def test_a_download_is_never_sent_over_an_open_connection(tmp_path, site):
    asked = []

    def answer(request):
        asked.append(request.url.scheme)
        return httpx.Response(302, headers={"location": "http://example.org/x.gz"})

    site(answer)
    with pytest.raises(RuntimeError, match="isn't secure"):
        dictionary.install("zh", "en", str(tmp_path / "d" / "zh-en.sqlite3"), lambda *a: None)
    assert asked == ["https"]
    assert list((tmp_path / "d").iterdir()) == []


def test_a_download_without_an_end_stops(tmp_path, site, monkeypatch):
    site(lambda request: httpx.Response(200, content=(b"\0" * 1_000_000 for _ in range(1000))))
    with pytest.raises(RuntimeError, match="far bigger"):
        dictionary.install("zh", "en", str(tmp_path / "zh-en.sqlite3"), lambda *a: None)
    assert list(tmp_path.iterdir()) == []


WORD = dict.fromkeys(["lemma", "reading", "definition", "sentence", "reference", "note", "document_title", "surface"], "") | {"language": "es"}


@pytest.mark.parametrize("bad", ["=1+1", "+1", "-1+cmd|' /C calc'!A0", "@SUM(1)", "\t=1+1", "\r=1+1"])
def test_no_formulas_in_the_csv(bad):
    assert f"'{bad}" in anki.table([{**WORD, "sentence": bad}]).decode()


def test_a_book_can_not_give_anki_orders():
    marked = anki._marked("Oye [sound:x.mp3] [latex]\\input{x}[/latex]", "Oye")
    assert "[" not in marked and "&#91;sound:x.mp3]" in marked


async def test_a_phone_whose_clock_is_ahead_doesnt_win_for_ever(client):
    await client.put("/api/words/es/mar", json={"saved": True, "note": "phone", "updated_at": "2999-01-01T00:00:00Z"})
    r = await client.put("/api/words/es/mar", json={"note": "here"})
    assert r.json()["note"] == "here"
    await client.put("/api/words/es/mar", json={"note": "phone", "updated_at": "2999-01-01T00:00:00Z"})
    await client.delete("/api/words/es/mar")
    assert (await client.get("/api/words", params={"language": "es"})).json() == []


@pytest.fixture
def slow(monkeypatch):
    """Jobs that go on until they are stopped; counts the running ones."""
    running = []

    async def run(fn, *args, on_event=None):
        running.append(args)
        try:
            await on_event("downloading", 1.0)
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            running.remove(args)

    monkeypatch.setattr(worker, "run", run)
    return running


async def until(check):
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.01)


async def test_a_dictionary_download_can_be_stopped(client, slow):
    await client.put("/api/learning/dictionaries/es/en")
    await until(lambda: slow)
    left = dictionary.folder() / ".new-es-en-x"
    left.mkdir(parents=True)
    other = dictionary.folder() / ".new-de-en-x"
    other.mkdir()
    assert (await client.delete("/api/learning/dictionaries/es/en")).json() == []
    assert not slow and not left.exists() and other.exists()
    # And again from the start.
    (d,) = (await client.put("/api/learning/dictionaries/es/en")).json()
    await until(lambda: slow)
    assert d["progress"] == 0.0 and len(slow) == 1
    await client.delete("/api/learning/dictionaries/es/en")


async def test_a_model_download_can_be_stopped_while_a_book_waits_for_it(client, slow, monkeypatch):
    editions = client._transport.app.state.editions
    monkeypatch.setattr(assets, "is_downloaded", lambda model: False)

    async def states():
        return [{"kind": "translation", "status": "running"}]

    monkeypatch.setattr(editions, "states", states)
    await client.put("/api/learning/models/translator")
    await until(lambda: slow)
    r = await client.delete("/api/learning/models/translator")
    assert r.status_code == 200 and not slow
    # Not a download: the model is at work.
    assert (await client.delete("/api/learning/models/translator")).status_code == 409


def test_the_card_marks_the_word_itself():
    assert anki._marked("Hola, la casa.", "la") == "Hola, <b>la</b> casa."
    assert anki._marked("あの犬がいる。", "犬") == "あの<b>犬</b>がいる。"
