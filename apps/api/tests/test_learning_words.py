"""Words: finding them, base forms, dictionaries, the word list, its export."""

from __future__ import annotations

import os
import gzip
import io
import json
import sqlite3
import zipfile

import pytest

from app.services.learning import anki, dictionary, speech, tokens
from tests.dbwrite import write
from tests.test_bookmarks import add_doc


def words(text, language, splits=None):
    return [(text[t.start : t.end], t.lemma) for t in tokens.tokenize(text, language, splits)]


def test_spaced_languages_get_base_forms():
    assert words("Mientras hablaba, los niños corrían.", "es") == [
        ("Mientras", "mientras"), ("hablaba", "hablar"), ("los", "el"), ("niños", "niño"), ("corrían", "correr"),
    ]
    assert ("liepen", "lopen") in words("De jongens liepen naar 3 huizen.", "nl")
    assert ("Häuser", "Haus") in words("Die Häuser", "de")


def test_elided_words_are_words_of_their_own():
    assert words("l'homme qu’elle aimait", "fr") == [
        ("l'", "l'"), ("homme", "homme"), ("qu’", "qu'"), ("elle", "elle"), ("aimait", "aimer"),
    ]


def test_a_language_without_word_lists_is_only_lowercased():
    assert words("Σήμερα Yoruba", "yo") == [("Σήμερα", "σήμερα"), ("Yoruba", "yoruba")]


def test_chinese_words_have_pinyin():
    found = tokens.tokenize("他昨天学习中文。", "zh")
    assert [(t.lemma, t.reading) for t in found] == [
        ("他", "tā"), ("昨天", "zuótiān"), ("学习", "xuéxí"), ("中文", "zhōngwén"),
    ]


def test_japanese_endings_stay_with_their_verb():
    found = tokens.tokenize("りんごを食べました。", "ja")
    assert [(t.lemma, t.reading) for t in found] == [("りんご", None), ("を", None), ("食べる", "たべました")]


def marks(text):
    return {text[t.start : t.end]: t.mark for t in tokens.tokenize(text, "ja")}


def test_japanese_pieces_that_are_one_word(client):
    def words(text):
        return [(text[t.start : t.end], t.lemma, t.reading) for t in tokens.tokenize(text, "ja")]

    assert [w for w, _, _ in words("ほしぶどうです")] == ["ほし", "ぶどう", "です"]  # no dictionary yet
    path = dictionary.path("ja", "en")
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [("ほしぶどう", None, "raisins"), ("帽子屋", "ぼうしや", "hatter"), ("引き返す", "ひきかえす", "to turn back"), ("いつも", None, "always"),
               ("だか", None, "quantity"), ("三月", "さんがつ", "March"), ("二度", "ふたたび", "again"), ("二度", "にど", "twice")]
    dictionary.write(path, ((w, r, None, [m], 1.0, None) for w, r, m in entries), dictionary.source_for("ja", "en"))
    try:
        assert words("ほしぶどうです")[0] == ("ほしぶどう", "ほしぶどう", None)
        assert words("帽子屋は三月に二度")[0::2] == [("帽子屋", "帽子屋", "ぼうしや"), ("三月", "三月", "さんがつ"), ("二度", "二度", "にど")]
        assert ("引き返しました", "引き返す", "ひきかえしました") in words("すぐ引き返しました")
        assert ("いつも", "いつも", None) in words("いつも走る")
        assert "だか" not in [w for w, _, _ in words("猫だから")]
    finally:
        dictionary.close_all()


def test_english_in_a_chinese_book_is_no_chinese():
    text = "老子 United States 說"
    assert [text[t.start : t.end] for t in tokens.tokenize(text, "zh")] == ["老子", "說"]


def test_the_usual_reading_of_a_japanese_word():
    def read(text: str) -> dict[str, tuple[str | None, str | None]]:
        return {text[t.start : t.end]: (t.reading, t.mark) for t in tokens.tokenize(text, "ja")}

    found = read("明日、私は日本へ行く。")
    assert [found[w][0] for w in ("明日", "私", "日本")] == ["あした", "わたし", "にほん"]
    # Not the city, and not a surname.
    assert read("これについては大分不平である。")["大分"][0] == "だいぶ"
    assert read("これについては大分不平である。")["大分"][1] != "name"
    assert read("大分県に住んでいる。")["大分"] == ("おおいた", "name")
    assert read("部屋の真中に坐った。")["真中"][0] == "まんなか"


def test_japanese_words_have_a_jlpt_level():
    found = marks("アリスは三月に学校で難しい法廷を見ました。")
    assert found["学校"] == "N5" and found["難しい"] == "N5" and found["法廷"] == "N1"
    assert found["見ました"] == "N5"  # with its endings
    assert found["アリス"] == "name"
    assert found["三"] is found["は"] is found["で"] is found["を"] is None


def test_the_level_is_that_of_the_word_meant():
    # Written the same, read differently.
    assert tokens._alone("上手", "ja")[2] == "N5"
    # In kana: 兎, 居る; and 居る after て is only an ending.
    assert marks("うさぎがいる。") == {"うさぎ": "N3", "が": None, "いる": "N5"}
    assert marks("本を読んでいる。")["いる"] is None
    # One spelling of "that" is not harder than the other.
    assert marks("それは本だ。")["それ"] == "N5"
    # The king, no Mr Ō.
    assert marks("王さまは言いました。")["王"] == "N3"
    # Joined by hand.
    [girl] = tokens.tokenize("女の子", "ja", {"女の子": ["女の子"]})
    assert girl.mark == "N5"


async def test_levels_in_the_answers(client):
    await add_doc(client, blocks=[["アリスは学校へ行った。"]])
    await write(client.app.state.db, "UPDATE documents SET language = 'ja' WHERE id = 'd1'")
    r = (await client.get("/api/docs/d1/words", params={"chapter": "ch0"})).json()
    [name, wa, school, *_] = r["sentences"]["b0:s0"]
    # A word without one keeps the four fields it always had.
    assert name[4] == "name" and len(wa) == 4 and school[3:] == ["がっこう", "N5"]
    ask = {"language": "ja", "word": "いる", "lemma": "いる"}
    look = lambda **around: client.get("/api/words/lookup", params={**ask, **around})  # noqa: E731
    assert (await look()).json()["mark"] == "N5"
    assert (await look(before="本を読んで", after="。")).json()["mark"] is None
    assert (await client.get("/api/words/lookup", params={"language": "es", "word": "mar"})).json()["mark"] is None


def test_corrected_words():
    text = "他在北京大学学习"
    assert ("北京大学", "北京大学") in words(text, "zh")
    split = words(text, "zh", {"北京大学": ["北京", "大学"]})
    assert ("北京", "北京") in split and ("大学", "大学") in split
    joined = words(text, "zh", {"北京大学学习": ["北京大学学习"]})
    assert joined[-1] == ("北京大学学习", "北京大学学习")
    # Only between word ends: "京大" isn't one.
    assert words(text, "zh", {"京大": ["京大"]}) == words(text, "zh")


def test_pinyin_marks():
    assert dictionary.pinyin_marks("ni3 hao3") == "nǐ hǎo"
    assert dictionary.pinyin_marks("lu:4 xue2 gou3 shou4 de5") == "lǜ xué gǒu shòu de"


def test_which_dictionary():
    assert dictionary.source_for("zh", "en").id == "cedict"
    assert dictionary.source_for("ja", "nl").id == "jmdict"
    assert dictionary.source_for("nl", "es").id == "wikdict"
    assert dictionary.source_for("ko", "nl") is None
    assert dictionary.best_reading_language("ko", ["nl"]) == "en"
    assert dictionary.best_reading_language("es", ["xx", "nl", "en"]) == "nl"
    assert dictionary.best_reading_language("xx", ["nl"]) is None


def make_dictionary(learning, reading, entries):
    source = dictionary.source_for(learning, reading)
    path = dictionary.path(learning, reading)
    path.parent.mkdir(parents=True, exist_ok=True)
    dictionary.write(path, ((*e, None) if len(e) == 5 else e for e in entries), source)


def test_cedict_and_jmdict_files(tmp_path):
    raw = tmp_path / "c.gz"
    raw.write_bytes(gzip.compress("# CC-CEDICT\n學習 学习 [xue2 xi2] /to learn/to study/\n".encode()))
    made = {e[0]: e for e in dictionary._cedict(raw)}
    assert made["学习"][1:4] == ("xué xí", None, ["to learn", "to study"]) and "學習" in made
    raw.write_bytes(gzip.compress("""<?xml version="1.0"?><!DOCTYPE JMdict [<!ENTITY v1 "Ichidan verb">]>
<JMdict><entry><k_ele><keb>食べる</keb><ke_pri>news1</ke_pri></k_ele><r_ele><reb>たべる</reb></r_ele>
<sense><pos>&v1;</pos><gloss>to eat</gloss></sense><sense><gloss xml:lang="dut">eten</gloss></sense></entry></JMdict>""".encode()))
    assert list(dictionary._jmdict(raw, "dut"))[0][:5] == ("食べる", "たべる", "Ichidan verb", ["eten"], 1.0)


def test_wikdict_file(tmp_path):
    raw = tmp_path / "w.sqlite3"
    conn = sqlite3.connect(raw)
    conn.execute("CREATE TABLE translation (lexentry, sense_num, sense, written_rep, trans_list, score, is_good, importance)")
    conn.executemany("INSERT INTO translation VALUES (?,?,?,?,?,?,1,1)", [
        ("nld/lopen__Verb__1", "1", "gaan", "lopen", "caminar | andar", 20),
        ("nld/lopen__Verb__1", "2", None, "lopen", "correr", 10),
    ])
    conn.commit()
    conn.close()
    assert list(dictionary._wikdict(raw)) == [("lopen", None, "verb", ["caminar, andar (gaan)", "correr"], 20, None)]


async def test_a_dictionary_of_another_version_has_to_be_downloaded_again(client):
    make_dictionary("ja", "en", [("猫", "ねこ", None, ["cat"], 1.0)])
    path = dictionary.path("ja", "en")
    get = lambda url: client.get(url)  # noqa: E731
    lookup = "/api/words/lookup?language=ja&word=猫"
    assert (await get(lookup)).json()["entries"]
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE details")
    conn.execute("UPDATE info SET value = '2' WHERE key = 'format'")
    conn.commit()
    conn.close()
    for damaged in (False, True):
        if damaged:
            path.write_bytes(b"not a database" * 100)
        os.utime(path, (1, 1 + damaged))
        r = await get(lookup)
        assert r.status_code == 200 and r.json()["entries"] == [] and r.json()["dictionary"]["installed"] is False
        assert [t.lemma for t in tokens.tokenize("猫です", "ja")]
        (listed,) = (await get("/api/learning/dictionaries")).json()
        assert not listed["installed"] and "again" in listed["error"]
    dictionary.close_all()


async def test_look_up(client):
    make_dictionary("es", "en", [("hablar", None, "verb", ["to speak"], 1.0)])
    await client.put("/api/settings", json={"languages_read": ["nl", "en"]})
    r = (await client.get("/api/words/lookup", params={"language": "es", "word": "hablaba"})).json()
    assert r["lemma"] == "hablar" and r["entries"][0]["meanings"] == ["to speak"]
    # Dutch was wanted, only English is there: the answer says both.
    assert r["dictionary"]["language"] == "en" and r["dictionary"]["installed"] and r["wanted_language"] == "nl"
    r = (await client.get("/api/words/lookup", params={"language": "fr", "word": "parlait"})).json()
    assert r["entries"] == [] and r["dictionary"] == {
        "language": "nl", "installed": False, "partial": False, "name": "WikDict (Wiktionary)", "size_mb": 10,
    }


async def test_a_chinese_word_the_dictionary_lacks_is_taken_apart(client):
    make_dictionary("zh", "en", [("北京", "běi jīng", None, ["Beijing"], 1.0), ("人", "rén", None, ["person"], 1.0)])
    r = (await client.get("/api/words/lookup", params={"language": "zh", "word": "北京人"})).json()
    assert [p["word"] for p in r["parts"]] == ["北京", "人"]


CHINESE = [
    ("令", "líng", None, ["used in 令狐"], 0.5), ("令", "lìng", None, ["to order"], 1.0), ("色", "sè", None, ["color"], 1.0),
    ("巧", "qiǎo", None, ["skillful"], 1.0), ("言", "yán", None, ["speech"], 1.0),
    ("巧言令色", "qiǎo yán lìng sè", None, ["glib"], 1.0), ("子曰", "zǐ yuē", None, ["Confucius says"], 1.0),
    ("曾子", "Zēng zǐ", None, ["Zengzi"], 0.0), ("曾", "céng", None, ["once"], 1.0), ("曰", "yuē", None, ["to say"], 1.0),
    ("子", "zi", None, ["suffix"], 1.0), ("子", "zǐ", None, ["son"], 1.0), ("學", "xué", None, ["to learn"], 1.0), ("而", "ér", None, ["and"], 1.0),
]


async def test_chinese_words_are_the_dictionarys(client):
    # Without it jieba guesses, most of all in traditional text.
    make_dictionary("zh", "en", CHINESE)
    assert [(t.lemma, t.reading) for t in tokens.tokenize("曾子曰學而", "zh")] == [
        ("曾子", "Zēngzǐ"), ("曰", "yuē"), ("學", "xué"), ("而", "ér"),
    ]
    assert [t.lemma for t in tokens.tokenize("子曰:「巧言、令色", "zh")] == ["子曰", "巧", "言", "令", "色"]


async def test_a_chinese_character_as_it_is_read_and_its_saying(client):
    make_dictionary("zh", "en", CHINESE)
    ask = {"language": "zh", "word": "令", "reading": "lìng", "before": "子曰:「巧言、", "after": "色,鮮矣"}
    r = (await client.get("/api/words/lookup", params=ask)).json()
    assert [e["reading"] for e in r["entries"]] == ["lìng", "líng"]
    assert [p["word"] for p in r["phrases"]] == ["巧言令色"]
    r = (await client.get("/api/words/lookup", params={**ask, "reading": "líng", "before": "", "after": ""})).json()
    assert r["entries"][0]["reading"] == "líng" and r["phrases"] == []


async def test_a_japanese_word_is_the_one_its_sentence_means(client):
    make_dictionary("ja", "en", [
        ("くせ", None, None, ["salvation"], 0.5), ("くせ", None, None, ["habit"], 0.5), ("癖", "くせ", None, ["habit"], 1.0),
        ("読み取る", "よみとる", None, ["to read and understand"], 1.0),
    ])
    ask = {"language": "ja", "word": "くせ", "lemma": "くせ", "before": "まだ知らない", "after": "に!"}
    r = (await client.get("/api/words/lookup", params=ask)).json()
    assert [e["meanings"][0] for e in r["entries"]] == ["habit", "salvation"]
    # Written in kana, and the dictionary only has it in kanji.
    ask = {"language": "ja", "word": "よみとれる", "lemma": "よみとれる", "before": "意味は", "after": "ように"}
    r = (await client.get("/api/words/lookup", params=ask)).json()
    assert r["entries"][0]["word"] == "読み取る" and r["parts"] == []


async def test_a_form_with_a_meaning_of_its_own_shows_both(client):
    make_dictionary("es", "en", [
        ("ver", None, "verb", ["to see"], 1.0), ("visto", None, None, ["check mark"], 1.0), ("sí", None, None, ["yes"], 1.0),
        ("él", None, None, ["he"], 1.0),
    ])
    r = (await client.get("/api/words/lookup", params={"language": "es", "word": "Visto", "lemma": "ver"})).json()
    assert [e["word"] for e in r["entries"]] == ["ver", "Visto"]
    r = (await client.get("/api/words/lookup", params={"language": "es", "word": "Sí"})).json()
    assert r["lemma"] == "sí" and [e["meanings"] for e in r["entries"]] == [["yes"]]


async def test_a_word_only_the_second_dictionary_has(client):
    make_dictionary("es", "nl", [("casa", None, "noun", ["huis"], 1.0)])
    make_dictionary("es", "en", [("perro", None, "noun", ["dog"], 1.0)])
    await client.put("/api/settings", json={"languages_read": ["nl", "en"]})
    r = (await client.get("/api/words/lookup", params={"language": "es", "word": "perro"})).json()
    assert r["entries"][0]["meanings"] == ["dog"] and r["dictionary"]["language"] == "en"
    assert r["wanted_language"] == "nl" and r["wanted_installed"]
    r = (await client.get("/api/words/lookup", params={"language": "es", "word": "gato"})).json()
    assert r["entries"] == [] and r["dictionary"]["language"] == "nl"


def test_a_loose_accent_is_no_word_but_no_error_either():
    assert tokens.lemma("\u0301", "nl") == "\u0301"


async def test_nothing_to_look_up(client):
    assert (await client.get("/api/words/lookup", params={"language": "nl", "word": ""})).status_code == 422


def test_old_spelling():
    for old, new in {"oogen": "oog", "menschen": "mens", "zooals": "zoals", "tusschen": "tussen", "groote": "groot"}.items():
        assert tokens.lemma(old, "nl") == new, old
    # Today's words with the same letters stay.
    for word in ("school", "zeeman", "logisch"):
        assert tokens.lemma(word, "nl") == word
    assert tokens.lemma("fué", "es") == tokens.lemma("fue", "es")
    # Printed without accents, or with one that only stresses the word.
    assert [tokens.lemma(w, "es") for w in ("podia", "habia", "recluído", "hacia")] == ["poder", "haber", "recluir", tokens.lemma("hacia", "es")]
    assert [tokens.lemma(w, "nl") for w in ("zóó", "òf", "vóór", "café")] == ["zo", "of", "voor", "café"]
    # And before their spelling was settled.
    assert [tokens.lemma(w, "es") for w in ("cojido", "lenguage", "esclamó")] == [tokens.lemma(w, "es") for w in ("cogido", "lenguaje", "exclamó")]
    assert "oud" in tokens.candidates("ouden", tokens.lemma("ouden", "nl"), "nl")


async def test_the_word_list(client):
    await add_doc(client)
    body = {"saved": True, "surface": "hablaba", "sentence": "Mientras hablaba.", "document_id": "d1", "sentence_id": "b0:s0"}
    word = (await client.put("/api/words/es/hablar", json=body)).json()
    assert word["status"] == "learning" and word["saved"] and word["document_title"] == "T"
    # A change leaves the rest as it was.
    word = (await client.put("/api/words/es/hablar", json={"note": "irregular?"})).json()
    assert word["surface"] == "hablaba" and word["note"] == "irregular?"
    # One made earlier (a phone that was offline) changes nothing.
    word = (await client.put("/api/words/es/hablar", json={"note": "old", "updated_at": "2020-01-01T00:00:00Z"})).json()
    assert word["note"] == "irregular?"
    assert (await client.post("/api/words/known", json={"language": "es", "lemmas": ["hablar", "el", "el"]})).json() == {"marked": 1}
    assert (await client.get("/api/words/status", params={"language": "es"})).json() == {"hablar": "learning", "el": "known"}
    assert [w["lemma"] for w in (await client.get("/api/words", params={"saved": True})).json()] == ["hablar"]

    await client.delete("/api/words/es/hablar")
    assert (await client.get("/api/words", params={"saved": True})).json() == []
    gone = (await client.get("/api/words", params={"updated_since": "2020-01-01T00:00:00Z"})).json()
    assert {w["lemma"]: bool(w["deleted_at"]) for w in gone} == {"hablar": True, "el": False}
    # Saved again it is a new word: no note left over.
    assert (await client.put("/api/words/es/hablar", json={"saved": True})).json()["note"] is None


async def test_a_deleted_book_leaves_its_words(client):
    await add_doc(client)
    await client.put("/api/words/es/mar", json={"saved": True, "document_id": "d1", "sentence": "El mar."})
    await write(client.app.state.db, "DELETE FROM documents WHERE id = 'd1'")
    [word] = (await client.get("/api/words")).json()
    assert word["document_id"] is None and word["document_title"] == "T" and word["sentence"] == "El mar."


async def test_a_chapters_words_and_how_known_a_book_is(client):
    await add_doc(client, blocks=[["Los niños hablaban.", "Hablaron mucho."]])
    assert (await client.get("/api/docs/d1/words", params={"chapter": "ch0"})).status_code == 409
    await write(client.app.state.db, "UPDATE documents SET language = 'es-MX' WHERE id = 'd1'")
    r = (await client.get("/api/docs/d1/words", params={"chapter": "ch0"})).json()
    assert r["lemmas"] == ["el", "niño", "hablar", "mucho"]
    assert r["sentences"]["b0:s1"] == [[0, 8, 2, None], [9, 14, 3, None]]
    assert (await client.get("/api/docs/d1/words", params={"chapter": "nope"})).status_code == 404

    assert (await client.get("/api/learning/books")).json() == {}
    r = await client.patch("/api/docs/d1/settings", json={"learning": True})
    assert r.json()["learning"] is True
    assert (await client.get("/api/settings")).json()["languages_learning"] == ["es"]
    await client.put("/api/words/es/hablar", json={"status": "known"})
    book = (await client.get("/api/learning/books")).json()["d1"]
    assert book == {"known": 0.4, "learning": 0.0, "words": 5, "different": 4, "different_known": 1}


async def test_a_corrected_word_counts_everywhere(client):
    await add_doc(client, blocks=[["他在北京大学学习。"]])
    await write(client.app.state.db, "UPDATE documents SET language = 'zh' WHERE id = 'd1'")
    get = lambda: client.get("/api/docs/d1/words", params={"chapter": "ch0"})  # noqa: E731
    assert "北京大学" in (await get()).json()["lemmas"]
    assert (await client.put("/api/word-splits", json={"language": "zh", "parts": ["北京", "大学"]})).status_code == 204
    assert {"北京", "大学"} <= set((await get()).json()["lemmas"])


@pytest.fixture
def voice(monkeypatch):
    async def voice_for(db, engines, language, doc=None):
        return "kokoro", "ef_dora"

    async def clip(engines, engine_id, voice_id, text, language):
        return b"OPUS"

    async def to_mp3(opus):
        return b"MP3"

    monkeypatch.setattr(speech, "voice_for", voice_for)
    monkeypatch.setattr(speech, "clip", clip)
    monkeypatch.setattr(speech, "to_mp3", to_mp3)


async def test_export(client, voice):
    params = {"language": "es", "language_name": "Spanish"}
    assert (await client.get("/api/words/export/apkg", params=params)).status_code == 409
    await client.put("/api/words/es/hablar", json={
        "saved": True, "surface": "hablaba", "sentence": "Él <hablaba> mucho.", "definition": "=to speak",
    })
    made = await client.get("/api/words/export/apkg", params=params)
    with zipfile.ZipFile(io.BytesIO(made.content)) as z:
        assert z.read("0") == b"MP3" and list(json.loads(z.read("media")).values())[0].endswith(".mp3")
        db = sqlite3.connect(":memory:")
        db.deserialize(z.read("collection.anki2"))
        [fields] = db.execute("SELECT flds FROM notes").fetchone()
    assert "Él &lt;<b>hablaba</b>&gt; mucho." in fields and "[sound:kotoba-" in fields

    table = (await client.get("/api/words/export/csv", params=params)).content.decode("utf-8-sig")
    assert "hablar" in table and "'=to speak" in table


async def test_a_cancelled_export_stops_reading(client, voice, monkeypatch):
    for w in ("uno", "dos", "tres"):
        await client.put(f"/api/words/es/{w}", json={"saved": True, "sentence": f"{w}."})
    said = []

    async def clip(engines, engine_id, voice_id, text, language):
        said.append(text)
        return b"OPUS"

    async def gone(self):
        return len(said) == 1

    monkeypatch.setattr(speech, "clip", clip)
    monkeypatch.setattr("starlette.requests.Request.is_disconnected", gone)
    await client.get("/api/words/export/apkg", params={"language": "es", "language_name": "Spanish"})
    assert len(said) == 1


def test_the_same_word_keeps_its_card():
    word = dict.fromkeys(["reading", "definition", "sentence", "surface", "reference", "note", "document_title"])
    guids = set()
    for definition in ("a", "b"):
        data = anki.deck([{**word, "language": "es", "lemma": "mar", "definition": definition}], {}, "Spanish")
        db = sqlite3.connect(":memory:")
        db.deserialize(zipfile.ZipFile(io.BytesIO(data)).read("collection.anki2"))
        guids.add(db.execute("SELECT guid FROM notes").fetchone()[0])
    assert len(guids) == 1


async def test_languages_in_settings(client):
    r = await client.put("/api/settings", json={"languages_read": ["nl-NL", "en", "nl"]})
    assert r.json()["languages_read"] == ["nl", "en"]
    assert (await client.put("/api/settings", json={"languages_read": ["klingon"]})).status_code == 400


def test_a_hindi_full_stop_is_no_part_of_the_word():
    text = "वह पढ़ता है।"
    assert [text[t.start : t.end] for t in tokens.tokenize(text, "hi")] == ["वह", "पढ़ता", "है"]


def test_every_language_with_a_voice_has_a_dictionary():
    """In English at least, for whatever a voice model speaks."""
    from app.config import load_engine_configs
    from app.services.learning.dictionary import source_for

    spoken = {code.split("-")[0] for e in load_engine_configs() for code in e.languages or []} - {"en"}
    assert len(spoken) > 20
    assert [code for code in sorted(spoken) if source_for(code, "en") is None] == []


async def test_the_dictionary_for_a_language(client):
    await client.put("/api/settings", json={"languages_read": ["en"]})
    found = (await client.get("/api/learning/dictionaries/es")).json()
    assert found["language"] == "en" and found["installed"] is False and found["size_mb"]
    assert (await client.get("/api/learning/dictionaries/xx")).json() is None


async def test_a_dictionary_damaged_inside_is_one_to_download_again(client):
    make_dictionary("ja", "en", [(f"猫{i}", "ねこ", None, [f"cat {i} " * 20], 1.0) for i in range(3000)])
    path = dictionary.path("ja", "en")
    lookup = "/api/words/lookup?language=ja&word=猫7"
    assert (await client.get(lookup)).json()["entries"]
    data = path.read_bytes()
    path.write_bytes(data[:8192] + b"\xaa" * (len(data) - 8192))  # its beginning, which says what it is, is fine
    os.utime(path, (1, 1))
    for _ in range(2):
        r = await client.get(lookup)
        assert r.status_code == 200 and r.json()["entries"] == []
    assert r.json()["dictionary"]["installed"] is False
    path.write_bytes(data)  # downloaded again
    assert (await client.get(lookup)).json()["entries"]
    dictionary.close_all()
