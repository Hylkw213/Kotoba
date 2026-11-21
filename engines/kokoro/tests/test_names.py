"""Tests for `names` (CMUdict proper-name layer on misaki's English G2P).

Run from the repo root (needs misaki + spaCy model for the end-to-end G2P
tests, which skip if they're missing):
    uv run --python 3.12 --with pytest --with misaki==0.9.4 --with num2words \\
        --with spacy --with "en-core-web-sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl" \\
        pytest engines/kokoro/tests/test_names.py
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import names  # noqa: E402

GOLDS: dict = {"Abba": "ˈæbə", "the": "ðə", "Cairo": "kˈIɹO"}


def test_arpabet_converter_basics():
    assert names.arpabet_to_misaki("AH0 B AA1 S") == "əbˈɑs"
    assert names.arpabet_to_misaki("HH AH0 L OW1") == "həlˈO"
    assert names.arpabet_to_misaki("W AO1 T ER0") == "wˈɔɾəɹ"
    assert names.arpabet_to_misaki("CH IY1 Z JH EY1") == "ʧˈiz" + "ʤˈA"
    assert names.arpabet_to_misaki("ZZ1") is None


def test_abbas_uses_cmudict_not_stem():
    assert names.name_phonemes("Abbas", "NNP", GOLDS, {}) == "əbˈɑs"


def test_possessive_and_plural_suffixes():
    assert names.name_phonemes("Abbas's", "NNP", GOLDS, {}) == "əbˈɑsᵻz"
    assert names.name_phonemes("Abbas'", "NNP", GOLDS, {}) == "əbˈɑs"
    nasser = names.name_phonemes("Nasser", "NNP", GOLDS, {})
    assert nasser and nasser.startswith("nˈæs")
    assert names.name_phonemes("Nasser's", "NNP", GOLDS, {}) == nasser + "z"


def test_gating():
    # Not NNP -> misaki handles it
    assert names.name_phonemes("Abbas", "NN", GOLDS, {}) is None
    assert names.name_phonemes("Abbas", None, GOLDS, {}) is None
    # Exact lexicon entry -> misaki handles it
    assert names.name_phonemes("Cairo", "NNP", GOLDS, {}) is None
    assert names.name_phonemes("Abbas", "NNP", {"Abbas": "x"}, {}) is None
    assert names.name_phonemes("Abbas", "NNP", {}, {"Abbas": "x"}) is None
    # lower-case / all-caps / non-words -> untouched
    assert names.name_phonemes("abbas", "NNP", GOLDS, {}) is None
    assert names.name_phonemes("ABBAS", "NNP", GOLDS, {}) is None
    assert names.name_phonemes("Zzxqv", "NNP", GOLDS, {}) is None  # not in CMU


def test_agreement_with_misaki_on_common_words():
    pytest.importorskip("misaki")
    from misaki import en

    golds = en.Lexicon(british=False).golds
    total = same = 0
    for w, arpa in list(names._load().items())[::12]:
        g = golds.get(w)
        if not isinstance(g, str):
            continue
        total += 1
        loose = lambda s: (
            s.replace("ˈ", "").replace("ˌ", "").replace("ᵊ", "ə").replace("ᵻ", "ə").replace("ɪ", "ə")
        )
        same += loose(g) == loose(names.arpabet_to_misaki(arpa))
    assert total > 1000 and same / total > 0.75


@pytest.fixture(scope="module")
def g2p():
    pytest.importorskip("misaki")
    pytest.importorskip("spacy")
    try:
        import spacy

        spacy.load("en_core_web_sm")
    except Exception:
        pytest.skip("en_core_web_sm not installed")
    from misaki import en

    g = en.G2P(trf=False, british=False, fallback=None, unk="")
    names.install(g)
    return g


def test_g2p_end_to_end(g2p):
    ps, toks = g2p("President Abbas spoke. Abbas’s office said so.")
    assert "əbˈɑs" in ps
    assert "ˈɑbəz" not in ps
    assert all(t.phonemes is not None for t in toks if t.text.isalpha())


def test_g2p_common_word_and_idempotent_install(g2p):
    names.install(g2p)  # second install is a no-op
    assert not isinstance(g2p.lexicon._inner, names.NamesLexicon)  # not double-wrapped
    ps, _ = g2p("The dog ran.")
    assert "ðə" in ps or "ðʌ" in ps


# --- names with non-English letters -----------------------------------------

import shutil  # noqa: E402

needs_espeak = pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="espeak-ng missing")


def test_fold():
    assert names.fold("Atatürk") == "Ataturk"
    assert names.fold("Erdoğan") == "Erdogan"
    assert names.fold("Wałęsa") == "Walesa"
    assert names.fold("Iıİ") == "IiI"
    assert names.fold("Straße") == "Strasse"


def test_language_of():
    assert names.language_of("Erdoğan") == "tr"
    assert names.language_of("Wałęsa") == "pl"
    assert names.language_of("Dvořák") == "cs"
    assert names.language_of("Müller") is None
    assert names.language_of("Gülen") is None


def test_ipa_mapping():
    assert names.espeak_ipa_to_misaki("ɛrdoːˈan") == "ˈɛɹdOɑn"
    assert names.espeak_ipa_to_misaki("dvˈor̝aːk") == "dvˈOɹɑk"
    assert names.espeak_ipa_to_misaki("q") is None


def test_diacritic_fold_uses_cmudict():
    assert names.name_phonemes("Atatürk", "NNP", GOLDS, {}) == "ˈæɾətˌɜɹk"  # misaki shows the flap as T
    assert names.name_phonemes("Dvořák", "NNP", GOLDS, {}) == names.cmu_phonemes("dvorak")


@needs_espeak
def test_erdogan_turkish_g_is_silent():
    ps = names.name_phonemes("Erdoğan", "NNP", GOLDS, {})
    assert ps == "ˈɛɹdOɑn"
    assert "ɡ" not in ps


@needs_espeak
def test_erdogan_possessive_and_plain_english_unaffected():
    assert names.name_phonemes("Erdoğan’s".replace("’", "'"), "NNP", GOLDS, {}) == "ˈɛɹdOɑnz"
    assert names.name_phonemes("Abbas", "NNP", GOLDS, {}) == "əbˈɑs"
    assert names.name_phonemes("Gülen", "NNP", GOLDS, {}) is None  # ü: no language guess


@needs_espeak
def test_polish_and_czech():
    pl = names.name_phonemes("Przemyśl", "NNP", GOLDS, {})  # not in CMUdict
    assert pl and pl.startswith("pʃ") and "ˈ" in pl and "ś" not in pl
    cs = names.name_phonemes("Řezáč", "NNP", GOLDS, {})
    assert cs and "ˈ" in cs and all(c in names._ALLOWED for c in cs)


@needs_espeak
def test_espeak_called_once_per_word(monkeypatch):
    import espeak_cli

    names.espeak_phonemes.cache_clear()
    names.foreign_name_phonemes.cache_clear()
    espeak_cli.phonemize_word.cache_clear()
    calls = []
    real = espeak_cli._voice_backend

    def spy(lang):
        calls.append(lang)
        return real(lang)

    monkeypatch.setattr(espeak_cli, "_voice_backend", spy)
    for _ in range(5):
        names.name_phonemes("Przemyśl", "NNP", GOLDS, {})
    assert calls == ["pl"]


def test_g2p_end_to_end_foreign(g2p):
    ps, toks = g2p("Atatürk met Erdoğan in Zürich.")
    assert "ˈæTətˌɜɹk" in ps
    assert "ɡən" not in ps
    assert all(t.phonemes is not None for t in toks if t.text.isalpha())


def test_g2p_folded_fallback_for_ambiguous_letters():
    pytest.importorskip("misaki")
    pytest.importorskip("spacy")
    from misaki import en

    calls = []

    class Fb:
        def __call__(self, tk):
            calls.append(tk.text)
            return "x", 2

    class Tk:
        tag, text = "NNP", "Öcalan"

    fb = names.FoldedFallback(Fb())
    assert fb(Tk()) == ("x", 2) and calls == ["Ocalan"] and Tk.text == "Öcalan"
