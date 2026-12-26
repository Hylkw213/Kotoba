"""What a word means in its sentence (#325)."""

from __future__ import annotations

import gzip

import numpy as np
import pytest

from app.services.learning import dictionary, in_sentence, tokens


def said(sentence, word, translation, meanings, language="es"):
    at = sentence.index(word)
    found = in_sentence.find(sentence, at, at + len(word), language, translation, "en", meanings, "en")
    return found and (translation[found["start"] : found["end"]], found["sure"], found["meaning"])


@pytest.fixture
def model(monkeypatch):
    """Says which words go together, as the real one would: letter by letter."""

    def use(**pairs):
        def fake(a, b):
            near = np.zeros((len(a), len(b)))
            for x, (y, score) in pairs.items():
                near[a.index(x) : a.index(x) + len(x), b.index(y) : b.index(y) + len(y)] = score
            return near, [(i, i + 1) for i in range(len(a))], [(i, i + 1) for i in range(len(b))]

        monkeypatch.setattr(in_sentence, "_pairs", fake)

    return use


def test_the_dictionary_and_the_model_together_are_sure(model):
    model(corrió=("ran", 0.4))
    assert said("El perro corrió.", "corrió", "The dog ran home.", ["to flow", "to hurry; to run"]) == ("ran", True, 1)


def test_the_model_alone_is_only_likely_and_a_weak_guess_is_nothing(model):
    model(perro=("hound", 0.95), corrió=("home", 0.4))
    assert said("El perro corrió.", "perro", "The hound went home.", ["dog"]) == ("hound", False, None)
    assert said("El perro corrió.", "corrió", "The hound went home.", ["to run"]) is None


def test_without_the_model_a_word_that_is_there_once(client):
    assert said("El perro corrió.", "perro", "The dog ran.", ["dog"]) == ("dog", True, 0)
    # Which of the two could be either.
    assert said("El perro corrió.", "perro", "The dog ran from a hound.", ["dog", "hound"]) is None


def test_no_word_for_what_only_holds_the_sentence_together(client):
    assert said("猫が家に入った。", "に", "The cat went into the house.", ["into"], "ja") is None
    assert said("Dijo que sí.", "que", "He said what he said.", ["what"]) is None


async def test_the_route(client):
    body = {
        "before": "El ", "word": "perro", "after": " corrió.", "language": "es", "translation": "The dog ran.",
        "translation_language": "en", "meanings": ["dog"], "meanings_language": "en",
    }
    r = await client.post("/api/words/in-sentence", json=body)
    assert r.json() == {"before": "The ", "word": "dog", "after": " ran.", "sure": True, "meaning": 0}
    assert (await client.post("/api/words/in-sentence", json={**body, "word": ""})).status_code == 422


async def test_all_the_words_of_a_sentence(client):
    body = {"sentences": ["El perro corrió.", "Un gato duerme."], "language": "es", "translation": "The dog ran and a cat sleeps.", "translation_language": "en"}
    assert (await client.post("/api/words/matches", json=body)).json() == [[], []]  # no dictionary and no model
    path = dictionary.path("es", "en")
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [("perro", None, "noun", ["dog"], 1.0, None), ("gato", None, "noun", ["cat"], 1.0, None)]
    dictionary.write(path, iter(entries), dictionary.source_for("es", "en"))
    assert (await client.post("/api/words/matches", json=body)).json() == [[[3, 4, 7, 1]], [[3, 18, 21, 1]]]
    dictionary.close_all()


async def test_meanings_in_another_language_than_the_translation(client):
    path = dictionary.path("nl", "es")
    path.parent.mkdir(parents=True, exist_ok=True)
    dictionary.write(path, iter([("hond", None, "noun", ["perro"], 1.0, None)]), dictionary.source_for("nl", "es"))
    r = await client.post("/api/words/in-sentence", json={
        "before": "De ", "word": "hond", "after": " rent.", "language": "nl", "translation": "El perro corre.",
        "translation_language": "es", "meanings": ["dog"], "meanings_language": "en",
    })
    assert r.json() == {"before": "El ", "word": "perro", "after": " corre.", "sure": True, "meaning": None}
    dictionary.close_all()


def test_a_verb_that_only_helps_another():
    assert tokens.helps_a_verb("あけて", "みる", "と") and not tokens.helps_a_verb("空を", "見る", "と")


def test_another_output_is_a_message_behind_the_model():
    # graph(7) { output(12) { name(1): "x", type(2) { tensor_type(1) { elem_type(1): 1 } } } }
    assert in_sentence._with_output(b"", "x") == bytes([0x3A, 11, 0x62, 9, 0x0A, 1, 0x78, 0x12, 4, 0x0A, 2, 8, 1])


def test_the_form_of_a_japanese_word():
    assert [tokens.shape("", w, "") for w in ("食べました", "行かなかった", "待て", "猫")] == ["polite, past", "negative, past", "command", None]
    assert "いる" in (tokens.shape("", "走って", "いる。") or "")


JMDICT = """<?xml version="1.0"?><!DOCTYPE JMdict [<!ENTITY v1 "Ichidan verb"><!ENTITY vt "transitive verb"><!ENTITY rK "rarely used kanji form">]>
<JMdict><entry><k_ele><keb>開ける</keb></k_ele><k_ele><keb>明ける</keb></k_ele><k_ele><keb>啓ける</keb><ke_inf>&rK;</ke_inf></k_ele><r_ele><reb>あける</reb></r_ele>
<sense><stagk>明ける</stagk><pos>&v1;</pos><gloss>to dawn</gloss></sense>
<sense><stagk>開ける</stagk><pos>&v1;</pos><pos>&vt;</pos><gloss>to open</gloss>
<example><ex_sent xml:lang="jpn">戸を開ける。</ex_sent><ex_sent xml:lang="eng">Open the door.</ex_sent></example></sense></entry></JMdict>"""
KANJIDIC = """<kanjidic2><character><literal>開</literal><reading_meaning><rmgroup><reading r_type="ja_on">カイ</reading><reading r_type="ja_kun">あ.ける</reading>
<meaning>open</meaning><meaning m_lang="fr">ouvrir</meaning></rmgroup></reading_meaning></character></kanjidic2>"""


async def test_a_japanese_word_with_all_that_is_known_of_it(client, tmp_path):
    raw, characters = tmp_path / "j.gz", tmp_path / "k.gz"
    raw.write_bytes(gzip.compress(JMDICT.encode()))
    characters.write_bytes(gzip.compress(KANJIDIC.encode()))
    path = dictionary.path("ja", "en")
    path.parent.mkdir(parents=True, exist_ok=True)
    source = dictionary.source_for("ja", "en")
    dictionary.write(path, dictionary._jmdict(raw, "eng"), source, None, list(dictionary._kanjidic(characters, "en")))
    r = (await client.get("/api/words/lookup", params={"language": "ja", "word": "開けて", "lemma": "開ける", "before": "戸を", "after": "、"})).json()
    [entry] = r["entries"]
    # The meaning that goes with this kanji first.
    assert entry["meanings"] == ["to open", "to dawn"] and entry["also"] == ["開ける", "明ける"]
    assert entry["senses"][0] == {"use": "transitive", "only": ["開ける"], "example": ["戸を開ける。", "Open the door."]}
    assert r["characters"] == [{"char": "開", "sounds": ["カイ"], "native": ["あ·ける"], "meanings": ["open"]}]
    assert r["form"].startswith("te-form")
    dictionary.close_all()


def test_kinds_of_words_in_english():
    names = ["sustantivo femenino", "сущ", "гл", "rzeczownik", "adjektiv", "nompr", "loc nom", "verbo transitivo", "adverbio de modo"]
    assert [dictionary._kind_name(n) for n in names] == ["noun, feminine", "noun", "verb", "noun", "adjective", "name", "expression", "verb", "adverb"]


def test_what_is_not_sure():
    assert not in_sentence._related("eight", "eighteen") and in_sentence._related("beautiful", "beautifully")

    def found(word, translation, meaning):
        return in_sentence.find(word, 0, len(word), "es", translation, "en", [meaning], "en")

    # "out" alone is no "to sound out".
    assert found("sondear", "They went out", "to sound out") is None
    assert found("fuera", "They went out", "out")["sure"]


def test_a_long_text_is_not_read_again_for_every_word(client, monkeypatch):
    read = []
    monkeypatch.setattr(tokens, "tokenize", lambda text, language, splits=None, _real=tokens.tokenize: read.append(text) or _real(text, language, splits))
    translation = "The dog ran home."
    in_sentence.match_all(["El perro corrió a casa."] * 5, "es", translation, "en")
    assert read.count(translation) == 1
