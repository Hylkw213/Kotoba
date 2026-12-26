"""What the popup of a word says first, and the small dictionary that is there
until the full one is."""

from __future__ import annotations

import gzip
import json
import sqlite3

import httpx
import pytest

from app.services.learning import brief, dictionary, worker


def entry(meanings, kind="noun", **more):
    return {"word": "x", "kind": kind, "meanings": meanings, **more}


@pytest.mark.parametrize(("meanings", "said"), [
    # Four kinds of history and a letter.
    (["history (the aggregate of past events)", "history (the branch of knowledge that studies the past)",
      "story (a sequence of real or fictional events)", "the letter H in the Spanish spelling alphabet"], ["history", "story"]),
    (["to advance (to make (something) happen at an earlier time or date)", "to advance (to move forwards)"], ["to advance", "move forwards"]),
    (["to do, perform", "Forms ad hoc verbs from nouns.", "to create, to build"], ["to do", "create", "perform"]),
    (["a house", "a lot, loads"], ["house", "a lot", "loads"]),
    # "(not)" is no remark.
    (["(not) ever; (not) by any means; (not) in the least"], ["not ever", "not by any means", "not in the least"]),
    # Nothing but an explanation: that, then.
    (["used after the thing owned and before the owner"], ["used after the thing owned and before the owner"]),
])
def test_a_word_in_a_few_translations(meanings, said):
    assert brief.brief(entry(meanings)) == said


def test_what_is_seldom_said_is_left_out():
    e = entry(["ox (stupid person)", "horse", "steed"], senses=[{"notes": ["slang"]}, {}, {"notes": ["archaic"]}])
    assert brief.brief(e) == ["horse", "ox"]
    # JMdict's labels are longer. A coarse meaning only when there is no other.
    e = entry(["what", "whatsit", "penis"], senses=[{}, {"notes": ["rare term"]}, {"notes": ["vulgar expression or word"]}])
    assert brief.brief(e) == ["what"]
    assert brief.brief(entry(["friend", "penis"], senses=[{}, {"notes": ["slang"]}])) == ["friend"]
    assert brief.brief(entry(["to him, for him; dative of él"])) == ["to him", "for him"]
    assert brief.brief(entry(["butt"], senses=[{"notes": ["vulgar"]}])) == ["butt"]


def test_a_form_of_a_word_says_what_the_word_means():
    ese = {**entry(["that"], "det"), "word": "ese"}
    letter = {**entry(["The name of the Latin script letter S/s."]), "word": "ese"}
    other = {**entry(["alternative spelling of ése"], "pron"), "word": "ese"}
    accented = {**entry(["that one"], "pron"), "word": "ése"}

    def said(meanings, kind="det"):
        (e,) = brief.shorten([{**entry(meanings, kind), "word": "esa"}], lambda w: {"ese": [letter, other, ese], "ése": [accented]}.get(w, []))
        return e["brief"], e["short"], e.get("form")

    assert said(["feminine singular of ese"]) == (["that"], ["that"], "feminine singular of ese")
    assert said(["feminine singular of ese"], "pron")[0] == ["that one"]  # by way of the other spelling
    assert said(["plural of ese; those"])[:2] == (["those"], ["those"])
    assert said(["neuter singular of éste (“this one”)", "a"], "pron")[0][0] == "this one"
    assert said(["plural of nada"]) == (["plural of nada"], ["plural of nada"], None)  # nobody says
    assert said(["me", "reflexive of yo: myself", "ellipsis of sitio web"], "pron")[0] == ["me", "myself"]
    assert said(["second-person singular imperative of ese combined with indirect object me"])[0] == ["that"]
    assert said(["a form of dance", "tango"])[0] == ["form of dance", "tango"]
    assert said(["cup of tea", "piece of cake"])[2] is None


def test_the_kinds_of_japanese_words_are_short():
    assert brief.kind_name("adjectival nouns or quasi-adjectives") == "na-adjective"
    assert brief.kind_name("noun or participle which takes the aux. verb suru") == "suru verb"
    assert brief.kind_name("Godan verb with 'ku' ending") == "verb (godan)"
    assert brief.kind_name("adv") == "adverb" and brief.kind_name(None) is None and brief.kind_name("noun") == "noun"


def test_the_usual_meaning_comes_early():
    e = entry(["count, tally", "operation", "bill", "tab", "report", "account"], usual=["account"])
    assert brief.brief(e)[:2] == ["count", "account"]
    pound, book = ("livre", None, "noun", ["pound"], 4.0, None), ("livre", None, "noun", ["book"], 2.0, {"ipa": "x"})
    ranked = sorted(brief.usual_first([pound, book], {"livre": ["book"]}), key=lambda e: -e[4])
    assert ranked[0][3] == ["book"] and ranked[0][5] == {"ipa": "x", "usual": ["book"]}


def test_a_verb_has_the_one_translation_that_the_small_dictionary_gives():
    do = ("hacer", None, "verb", ["to do, perform", "to create"], 9.0, None)
    ((*_, more),) = brief.usual_first([do], {"hacer": ["make", "=make"]})
    assert brief.brief(entry(do[3], "verb", **more)) == ["to do", "make", "create"]


@pytest.fixture
def sites(monkeypatch, tmp_path):
    """The two dictionary sites; `down` those that don't answer."""
    small = tmp_path / "small.sqlite3"
    conn = sqlite3.connect(small)
    conn.execute("CREATE TABLE translation (lexentry, sense_num, sense, written_rep TEXT, trans_list, score, is_good, importance)")
    conn.execute("INSERT INTO translation VALUES ('spa/libro__sustantivo_masculino__1', 1, NULL, 'libro', 'book', 10, 1, 1)")
    conn.commit()
    conn.close()
    full = gzip.compress(json.dumps({"word": "libro", "pos": "noun", "lang_code": "es", "senses": [{"glosses": ["book (bound pages)"]}]}).encode())
    down: set[str] = set()

    def answer(request):
        if request.url.host in down:
            raise httpx.ConnectError("Name or service not known")
        return httpx.Response(200, content=small.read_bytes() if "wikdict" in request.url.host else full)

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    return down


def install():
    return dictionary.install("es", "en", str(dictionary.path("es", "en")), lambda *a: None)


def meanings():
    found = dictionary.look_up("es", "en", ["libro"])
    dictionary.close_all()
    return found[0]["meanings"]


def test_the_small_dictionary_is_there_until_the_full_one_can_be_had(client, sites):
    sites.add("kaikki.org")
    install()
    assert dictionary.partial("es", "en") and meanings() == ["book"]
    with pytest.raises(httpx.ConnectError):  # there already: this try got nothing
        install()
    sites.clear()
    install()
    assert not dictionary.partial("es", "en") and meanings() == ["book (bound pages)"]


def test_the_full_dictionary_does_without_the_small_one(client, sites):
    sites.add("download.wikdict.com")
    install()
    assert not dictionary.partial("es", "en") and meanings() == ["book (bound pages)"]
    sites.add("kaikki.org")
    dictionary.path("es", "en").unlink()
    with pytest.raises(httpx.ConnectError):
        install()


async def test_a_look_up_asks_for_the_rest_once_in_a_while(client, sites, monkeypatch):
    sites.add("kaikki.org")
    install()
    asked = []

    async def run(fn, *args, on_event=None):
        asked.append(args[:2])
        raise worker.JobFailed("No internet connection, or the site is down")

    monkeypatch.setattr(worker, "run", run)
    for _ in range(3):
        r = (await client.get("/api/words/lookup", params={"language": "es", "word": "libro"})).json()
        assert r["entries"][0]["brief"] == ["book"] and r["dictionary"]["installed"] and r["dictionary"]["partial"]
    (listed,) = (await client.get("/api/learning/dictionaries")).json()
    assert asked == [("es", "en")] and listed["error"] is None and listed["partial"]
    dictionary.close_all()


@pytest.mark.parametrize(("meaning", "form", "of", "means"), [
    ("genitive/accusative of вони́ (voný)", "genitive/accusative", "вони́", None),
    ("ergative singular of वह (vah, “he, she, it (far reference)”)", "ergative singular", "वह", "he, she, it (far reference)"),
    ("masculine/feminine singular attributive of zulk", "masculine/feminine singular attributive", "zulk", None),
    ("compound of the infinitive raggiungere with la", "infinitive + la", "raggiungere", None),
    ("compound of pubblicando, the gerund of pubblicare, with le", "gerund + le", "pubblicare", None),
    ("contraction of de + a, literally “of/from the”: feminine singular of do", "contraction", "de + a", "of/from the"),
    ("comparative degree of viel: more", "comparative degree", "viel", "more"),
])
def test_which_form_of_what(meaning, form, of, means):
    assert brief._form(meaning) == (form, of, means)


def test_a_meaning_is_not_taken_for_a_form():
    for m in ("the plural of something", "to ask, ask for", "piece of bread", "history (the plural of it)", "a form of government"):
        assert brief._form(m) is None


def test_chinese_that_only_names_another_word():
    words = {"溪": [{**entry(["creek; rivulet"], None), "word": "溪", "reading": "xī"}], "珊瑚": [{**entry(["coral"], None), "word": "珊瑚", "reading": "shān hú"}]}

    def said(*meanings):
        (e,) = brief.shorten([{**entry(list(meanings), None), "word": "谿"}], lambda w: words.get(w, []))
        return e["brief"], e["short"]

    assert said("variant of 溪[xī]") == (["creek", "rivulet"], ["creek, rivulet"])
    assert said("used in 珊瑚[shān hú]")[0] == ["in 珊瑚: coral"]
    assert said("wing", "old variant of 溪[xī]") == (["wing"], ["wing", "creek, rivulet"])
    assert said("see 無[wú]") == (["see 無[wú]"], ["see 無[wú]"])  # not in it either


def test_a_pronoun_says_what_it_is():
    assert brief.brief(entry(["third-person masculine singular pronoun: he, it."])) == ["he", "it"]
    assert brief.brief(entry(["Used as a copula. to be", "to be real"])) == ["to be", "to be real"]
    assert brief.brief(entry(["a / an"])) == ["a / an"]
