"""Dictionaries that list the forms of a word (kaikki.org), and Korean and
Turkish, whose base forms come from them."""

from __future__ import annotations

import gzip
import json

import pytest

from app.services.learning import dictionary, tokens


def word(name, kind, *meanings, forms=(), of=None):
    senses = [{"glosses": [m], **({"form_of": [{"word": of}]} if of else {})} for m in meanings]
    return {"word": name, "pos": kind, "senses": senses, "forms": [f if isinstance(f, dict) else {"form": f} for f in forms]}


@pytest.fixture
def make(tmp_path):
    def build(language, *words):
        raw = tmp_path / "k.gz"
        raw.write_bytes(gzip.compress("\n".join(json.dumps(w) for w in words).encode()))
        forms: set[dictionary.Form] = set()
        path = dictionary.path(language, "en")
        path.parent.mkdir(parents=True, exist_ok=True)
        dictionary.write(path, dictionary._kaikki(raw, forms), dictionary.source_for(language, "en"), forms)

    yield build
    dictionary.close_all()


def found(language, written):
    return [(e["word"], e["meanings"][0]) for e in dictionary.look_up(language, "en", [], written=written)]


def test_a_form_is_explained_by_its_word(client, make):
    make(
        "da",
        word("tage", "verb", "to take", "to catch", "to charge", forms=["tager", {"form": "har", "tags": ["perfect"]}]),
        word("tog", "noun", "train", forms=["toget"]),
        word("tog", "verb", "past tense of tage", of="tage"),
        word("hoppe", "noun", "mare", "a horse", forms=["hoppen"]),
        word("hoppe", "verb", "to jump", forms=["hoppede"]),
        word("hans", "pron", "genitive of han (his)", of="han"),
        word("han", "pron", "he"),
    )
    assert found("da", "tog") == [("tage", "to take"), ("tog", "train")]
    # The verb's form, not that of the noun with the same letters.
    assert found("da", "hoppede") == [("hoppe", "to jump")]
    assert found("da", "Hans")[0] == ("hans", "genitive of han (his)")
    assert found("da", "xyz") == []


def test_the_auxiliary_in_a_verbs_table_is_no_form_of_it(client, make):
    make("da", *(word(f"verb{i}", "verb", "to do", forms=["er"]) for i in range(20)), word("være", "verb", "to be", forms=["var"]), word("er", "verb", "present of være", of="være"))
    assert found("da", "er") == [("være", "to be")]


def test_the_usual_meaning_first_and_letters_last(client, make):
    make("uk", word("і", "character", "The twelfth letter"), word("і", "conj", "and"), word("челове́к", "noun", "person", forms=["люди"]))
    assert [m for _, m in found("uk", "і")] == ["and", "The twelfth letter"]
    # Only a dictionary writes the stress.
    assert found("uk", "человек") == [("человек", "person")]


def test_korean_without_particles(client, make):
    assert tokens.lemma("여우가", "ko") == "여우가"  # no dictionary yet
    make("ko", word("여우", "noun", "fox"), word("있다", "verb", "to be", forms=["있었습니다"]), word("사냥꾼", "noun", "hunter"))
    assert [t.lemma for t in tokens.tokenize("여우가 사냥꾼들의 있었습니다.", "ko")] == ["여우", "사냥꾼", "있다"]


def test_korean_endings(client, make):
    make("ko", word("믿다", "verb", "to believe", forms=["믿었다"]), word("불다", "verb", "to blow"), word("단단하다", "adj", "to be hard"),
         word("보다", "verb", "to see"), word("바람", "noun", "wind"), word("바라다", "verb", "to wish", "to hope", forms=["바람"]))
    for written, base in {"믿었고": "믿다", "불수록": "불다", "단단히": "단단하다", "보았지만": "보다", "볼게요": "보다"}.items():
        assert found("ko", written)[0][0] == base
    assert found("ko", "바람")[0] == ("바람", "wind")


def test_swahili_verbs_have_who_and_when_in_front(client, make):
    sw = [word("shindana", "verb", "Reciprocal form of -shinda: to compete", of="-shinda"), word("shinda", "verb", "to win"), word("endelea", "verb", "to continue"),
          word("fanya", "verb", "to do"), word("fupi", "adj", "short"), word("mfupi", "adj", "m class I inflected form of -fupi")]
    make("sw", *({**w, "lang_code": "sw"} for w in sw))
    for written, base in {"aliendelea": "endelea", "tushindane": "shindana", "atakayemfanya": "fanya", "mfupi": "fupi"}.items():
        assert found("sw", written)[0][0] == base
    assert found("sw", "kichala") == []
    assert tokens.lemma("aliendelea", "sw") == "endelea"


def test_my_your_and_their_in_finnish(client, make):
    house = word("talo", "noun", "house", forms=["talossa", "taloon", "talon", {"form": "talossani", "tags": ["first-person", "singular"]}])
    make("fi", {**house, "lang_code": "fi"}, word("kaivaa taloaan", "verb", "to dig", forms=["taloani"]))
    for written in ("talossani", "taloonsa", "talomme", "talossaan"):
        assert found("fi", written) == [("talo", "house")]
    assert found("fi", "taloani") == []  # of a phrase


async def test_a_compound_the_dictionary_lacks_is_explained_by_its_halves(client, make):
    make("de", word("Sommer", "noun", "summer"), word("Tag", "noun", "day", forms=["Tage"]), word("Regierung", "noun", "government"))
    def halves(w):
        return [e["meanings"][0] for e in dictionary.halves("de", "en", w, tokens.lemma)]
    assert halves("Sommertage") == ["summer", "day"] and halves("Regierungstag") == ["government", "day"]
    assert halves("Sommerzzz") == []
    r = await client.get("/api/words/lookup", params={"language": "de", "word": "Sommertag"})
    assert r.json()["entries"] == [] and [e["meanings"][0] for e in r.json()["parts"]] == ["summer", "day"]


def test_the_base_form_we_find_ourselves_comes_first(client, make):
    husband = [{"form": "esposo", "tags": ["masculine"]}]
    make("es", word("hermana", "noun", "sister"), word("hermanar", "verb", "to unite", "to join", "to twin", "to match", "to pair", "to bond", forms=["hermana"]), word("esposa", "noun", "wife", forms=husband))
    assert [w for w, _ in found("es", "hermana")] == ["hermanar", "hermana"]
    entries = dictionary.look_up("es", "en", tokens.candidates("hermana", "hermana", "es"), written="hermana")
    assert [e["word"] for e in entries] == ["hermana", "hermanar"]
    assert found("es", "esposo") == []  # a husband is no form of a wife


async def test_a_name_is_no_form_of_a_verb(client, make):
    text = "Creo que Tomás lo sabe"
    assert [t.lemma for t in tokens.tokenize(text, "es")][2] == "Tomás"
    make("es", word("tomar", "verb", "to take", forms=["tomás"]), word("Tomás", "name", "Thomas"))
    ask = {"language": "es", "word": "Tomás", "lemma": "Tomás"}
    r = await client.get("/api/words/lookup", params={**ask, "before": "Creo que "})
    assert [e["meanings"][0] for e in r.json()["entries"]] == ["Thomas"]
    r = await client.get("/api/words/lookup", params={"language": "es", "word": "tomás", "lemma": "tomar"})
    assert r.json()["entries"][0]["meanings"] == ["to take"]


def test_turkish_endings(client, make):
    make("tr", word("varmak", "verb", "to arrive", forms=["varma"]), word("iyilik", "noun", "kindness"), word("et", "noun", "meat"), word("etmek", "verb", "to do", forms=["etti"]))
    assert [t.lemma for t in tokens.tokenize("İyilik varmadan etti", "tr")] == ["iyilik", "varmak", "etmek"]


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("ar", "كِتَابٌ جَدِيدٌ"), ("he", "בְּרֵאשִׁית בָּרָא"), ("ta", "வணக்கம் நண்பர்"), ("bn", "আমার সোনার বাংলা"), ("hi", "किताब में हिन्दी"),
        ("th", "สวัสดี ครับ"),
    ],
)
def test_vowel_signs_are_part_of_the_word(language, text):
    assert [text[t.start : t.end] for t in tokens.tokenize(f"{text}.", language)] == text.split()


async def test_turkish_capitals(client, make):
    """The capital of "ı" is "I", and of "i" it is "İ"."""
    text = "Su ılık. Ilık su. IŞIK söndü, ışık yok. İyi, iyi."
    bases = ["su", "ılık", "ılık", "su", "ışık", "ışık", "iyi", "iyi"]
    assert [t.lemma for t in tokens.tokenize(text, "tr") if t.lemma not in ("sön", "yok")] == bases  # no dictionary yet
    make("tr", word("ışık", "noun", "light"), word("ılık", "adj", "warm"), word("iyi", "adj", "good"), word("sik", "noun", "penis"),
         word("sık", "adj", "frequent"), word("Irak", "name", "Iraq"))
    for written, base in {"Işık": "ışık", "IŞIK": "ışık", "Ilık": "ılık", "İyi": "iyi", "I\u0307yi": "iyi", "SIK": "sık", "Irak": "Irak"}.items():
        r = (await client.get("/api/words/lookup", params={"language": "tr", "word": written})).json()
        assert [e["word"] for e in r["entries"]] == [base], written
    assert [t.lemma for t in tokens.tokenize("Ilık su. Işık!", "tr")] == ["ılık", "su", "ışık"]


async def test_look_up_uses_the_word_as_written(client, make):
    make("tr", word("et", "noun", "meat"), word("etmek", "verb", "to do", forms=["etti"]))
    r = (await client.get("/api/words/lookup", params={"language": "tr", "word": "etti", "lemma": "et"})).json()
    assert [e["word"] for e in r["entries"]] == ["etmek"]


def test_markup_left_in_meanings():
    assert dictionary._plain("upeasti (#{upea|upealla}# tavalla)") == "upeasti (upealla tavalla)"
    assert dictionary._plain("[[Appendix:Swahili_noun_classes#N class|n class_((IX))]] inflected form of -pi") == "n class IX inflected form of -pi"


def test_letters_stay_letters_when_stress_goes():
    assert dictionary.fold("челове́к") == "человек"
    assert dictionary.fold("Йод ёлка її") == "йод ёлка її"
    assert dictionary.fold("ताक़त") == dictionary.fold("ताकत")
    assert dictionary.fold("sí") != dictionary.fold("si")


def test_a_korean_noun_is_no_verb_with_the_same_letters(client, make):
    make("ko", word("사자", "noun", "lion"), word("사다", "verb", "to buy", "to get", forms=["사자"]), word("작고", "noun", "death"), word("작다", "adj", "small", forms=["작고"]))
    assert found("ko", "사자의")[0] == ("사자", "lion")
    assert found("ko", "작고")[0] == ("작다", "small")


def test_small_words_come_before_nouns_nobody_means(client, make):
    make(
        "nl",
        word("want", "noun", "woolen fabric", "rigging", "nets for fishing", "horse tackle"), word("want", "conj", "for, because, as"),
        word("weer", "noun", "defense", "resistance", "seisin"), word("weer", "adv", "again, once more", "back"),
        word("stap", "noun", "step", forms=["stappen"]), word("stappen", "verb", "to march"),
        word("bende", "noun", "gang", "squad"), word("bende", "contraction", "contraction of bent + gij", of="bent"),
    )
    assert found("nl", "want")[0][1] == "for, because, as"
    assert found("nl", "weer")[0][1] == "again, once more"
    assert found("nl", "bende")[0][1] == "gang"
    make("it", word("alla", "prep", "-style, à la"), word("alla", "contraction", "contraction of a + la; to the, at the", of="a + la"),
         word("i", "character", "The ninth letter"), word("il", "article", "the", forms=["i"]))
    assert found("it", "alla")[0][1] == "contraction of a + la; to the, at the"
    assert found("it", "i")[0] == ("il", "the")
    make("ru", word("лев", "noun", "lion"), word("лев", "adj", "short masculine singular of ле́вый", of="левый"), word("левый", "adj", "left", "port", "left-wing", "counterfeit"))
    assert found("ru", "лев")[0] == ("лев", "lion")


def test_an_inflection_names_its_word(client, make):
    zulke = {"word": "zulke", "pos": "det", "senses": [{"glosses": ["inflection of zulk:", "plural attributive"], "form_of": [{"word": "zulk"}]}]}
    make("nl", zulke, word("zulk", "det", "such"))
    assert found("nl", "zulke")[0] == ("zulke", "plural attributive of zulk")


async def test_words_are_shown_as_they_are_written(client, make):
    make("de", word("Straße", "noun", "street", forms=["Straßen"]), word("Essen", "noun", "food", "meal", "dinner"), word("essen", "verb", "to eat"))
    assert found("de", "Straßen") == [("Straße", "street")]

    async def ask(word, before):
        r = await client.get("/api/words/lookup", params={"language": "de", "word": word, "before": before})
        return r.json()["entries"][0]["meanings"][0]

    # The capital says which one it is.
    assert await ask("essen", "Wir ") == "to eat"
    assert await ask("Essen", "Das ") == "food"


async def test_the_king_is_no_mr_king(client, make):
    make("es", word("rey", "noun", "king"), word("Rey", "name", "a male given name"), word("Jorge", "name", "George"), word("jorge", "noun", "cockchafer"))

    async def ask(word, before):
        r = await client.get("/api/words/lookup", params={"language": "es", "word": word, "before": before})
        return r.json()["entries"][0]["meanings"][0]

    assert await ask("Rey", "Entonces el ") == "king"
    assert await ask("Jorge", "Entonces vino ") == "George"


def test_common_words_the_number_of_meanings_gets_wrong(client, make):
    make("da", word("have", "noun", "garden", "orchard", "allotment"), word("have", "verb", "to have", "have (forms perfect tense)", forms=["havde"]))
    assert found("da", "have")[0][1] == "to have"
    make("nl", word("daar", "adv", "there"), word("daar", "conj", "since"), word("huis", "noun", "house", forms=["huizen"]))
    assert found("nl", "daar")[0][1] == "there"
