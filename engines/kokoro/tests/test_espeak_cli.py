"""Tests for `espeak_cli`: misaki's espeak G2P with espeak-ng run as a
separate process instead of loaded in-process through GPL packages.

Run from the repo root (misaki without extras is enough -- no spaCy, no
torch, no kokoro):
    uv run --python 3.12 --with pytest --with misaki==0.9.4 \\
        pytest engines/kokoro/tests

The pinned-output tests need the `espeak-ng` program and skip without it
(the laptop doesn't have it; the kokoro image does):
    docker run --rm -v "$PWD/engines/kokoro:/src:ro" --entrypoint sh \\
        audiobook-engine-kokoro -c \\
        'pip install -q pytest && cd /src && python -m pytest -q tests'

The expected phonemes were produced by the old in-process path (misaki's
EspeakFallback/EspeakG2P over phonemizer-fork 3.3.2 + espeakng-loader
0.2.4) and matched by this module on ~1,800 inputs (words, book sentences,
punctuation/clause-boundary edge cases, all five non-English languages).
They pin espeak-ng 1.52's output: a different espeak-ng version may
legitimately change them.
"""

from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import espeak_cli  # noqa: E402

has_espeak = espeak_cli.find_espeak() is not None
needs_espeak = pytest.mark.skipif(not has_espeak, reason="espeak-ng binary not installed")


@pytest.fixture(scope="module")
def misaki_espeak():
    return espeak_cli.load_misaki_espeak()


def tok(text: str):
    # EspeakFallback only reads `.text` from misaki's MToken.
    return SimpleNamespace(text=text)


# -- no GPL code in the process -------------------------------------------


def test_loading_imports_no_gpl_module(misaki_espeak):
    assert misaki_espeak.__kotoba_cli__
    assert misaki_espeak.EspeakFallback.__module__ == "misaki.espeak"
    # The stand-ins were registered only while misaki/espeak.py loaded.
    for name in ("phonemizer", "phonemizer.backend.espeak.wrapper", "espeakng_loader"):
        assert name not in sys.modules, name


def test_install_replaces_misaki_espeak():
    import misaki

    module = espeak_cli.install()
    assert sys.modules["misaki.espeak"] is module
    assert misaki.espeak is module
    assert espeak_cli.install() is module  # idempotent


# -- SSML / clause handling (no espeak-ng needed) ---------------------------


@pytest.mark.parametrize(
    "text, ssml",
    [
        ("hmm", "hmm<break/>"),
        ("AT&T <b>", "AT&amp;T &lt;b&gt;<break/>"),
        # danda ends a clause anywhere once a letter has been seen ...
        ("और। और", "और<break/> और<break/>"),
        ("और।और", "और<break/>और<break/>"),
        # ... but espeak speaks its name when nothing precedes it
        ("।और", "।और<break/>"),
        # en dash: only before whitespace / end
        ("and – and", "and <break/> and<break/>"),
        ("1–2", "1–2<break/>"),
        ("hmm‼‼ hmm", "hmm<break/> hmm<break/>"),
        ("and\n\nand", "and<break/>and<break/>"),
        ("and\nand", "and\nand<break/>"),
    ],
)
def test_to_ssml(text, ssml):
    assert espeak_cli._to_ssml(text) == ssml


# -- process invocation: safe argv, failure handling ------------------------


class _FakeRun:
    def __init__(self, stdout=b"", returncode=0, exc=None):
        self.calls: list[list[str]] = []
        self.inputs: list[bytes | None] = []
        self.stdout, self.returncode, self.exc = stdout, returncode, exc

    def __call__(self, argv, **kwargs):
        if argv[1] == "--voices":
            out = b"Pty Language Age/Gender VoiceName File Other Languages\n 5  en-us --/M English_(America) gmw/en-US (en 10)\n"
            return subprocess.CompletedProcess(argv, 0, out, b"")
        assert "shell" not in kwargs and kwargs.get("timeout")
        self.calls.append(argv)
        self.inputs.append(kwargs.get("input"))
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, b"boom")


@pytest.fixture
def fake_espeak(monkeypatch):
    def install(**kw):
        fake = _FakeRun(**kw)
        monkeypatch.setattr(espeak_cli, "find_espeak", lambda: "/usr/bin/espeak-ng")
        monkeypatch.setattr(espeak_cli.subprocess, "run", fake)
        espeak_cli._voice_table.cache_clear()
        return fake

    yield install
    espeak_cli._voice_table.cache_clear()


def test_text_is_never_an_option(fake_espeak, misaki_espeak):
    fake = fake_espeak(stdout="ˈɛn\n\n".encode())
    fb = misaki_espeak.EspeakFallback(british=False)
    assert fb(tok("--help")) == ("ˈɛn", 2)
    argv = fake.calls[-1]
    assert argv[0] == "/usr/bin/espeak-ng"
    assert argv[-1] == "--stdin" and fake.inputs[-1] == b"--help<break/>\n"
    assert "-v" in argv and argv[argv.index("-v") + 1] == "gmw/en-US"


def test_voice_table_skips_mbrola(monkeypatch):
    # The Windows installer's `--voices`: MBROLA voices rank first for
    # Hindi but can't run without MBROLA itself.
    out = (
        b"Pty Language       Age/Gender VoiceName          File                 Other Languages\r\n"
        b" 2  en-us           --/M      English_(America)  gmw\\en-US            (en 3)\r\n"
        b" 5  en-us           --/F      us-mbrola-1        mb\\mb-us1            (en 8)\r\n"
        b" 1  hi              --/M      hindi-mbrola-1     mb\\mb-in1            \r\n"
        b" 5  hi              --/M      Hindi              inc\\hi               \r\n"
    )
    monkeypatch.setattr(espeak_cli.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, out, b""))
    espeak_cli._voice_table.cache_clear()
    try:
        assert espeak_cli._voice_table("espeak-ng") == {"en-us": "gmw\\en-US", "hi": "inc\\hi"}
    finally:
        espeak_cli._voice_table.cache_clear()


def test_argv_is_ascii_text_goes_on_stdin(fake_espeak, misaki_espeak):
    # Windows passes a console program's argv through the ANSI code page:
    # anything non-ASCII there (the text, a U+0361 tie) would be mangled.
    fake = fake_espeak(stdout="dvˈɔːʒɑːk\n\n".encode())
    misaki_espeak.EspeakG2P(language="en-us")("Dvořák नमस्ते")
    assert all(arg.isascii() for arg in fake.calls[-1])
    assert "Dvořák नमस्ते".encode("utf-8") in fake.inputs[-1]


@pytest.mark.parametrize(
    "kw",
    [
        {"returncode": 1},
        {"exc": subprocess.TimeoutExpired("espeak-ng", 10)},
        {"exc": FileNotFoundError("espeak-ng")},
    ],
)
def test_failed_run_means_no_phonemes(fake_espeak, misaki_espeak, kw):
    fake_espeak(**kw)
    fb = misaki_espeak.EspeakFallback(british=False)
    assert fb(tok("Hermione")) == (None, None)  # misaki then drops the word
    g2p = misaki_espeak.EspeakG2P(language="en-us")
    assert g2p("Hola") == ("", None)


def test_missing_binary_disables_fallback(monkeypatch, misaki_espeak):
    monkeypatch.setattr(espeak_cli, "find_espeak", lambda: None)
    # kokoro's KPipeline catches this and runs misaki with fallback=None.
    with pytest.raises(RuntimeError, match="espeak-ng not found"):
        misaki_espeak.EspeakFallback(british=False)


def test_results_are_cached(fake_espeak, misaki_espeak):
    fake = fake_espeak(stdout="kətˈoʊbə\n\n".encode())
    fb = misaki_espeak.EspeakFallback(british=False)
    assert fb(tok("Kotoba")) == fb(tok("Kotoba"))
    assert len(fake.calls) == 1


# -- pinned output (needs espeak-ng) ----------------------------------------

FALLBACK_US = {
    "Hermione": "hɜɹmˈIəni",
    "Cthulhu": "kəθˈulu",
    "Aldea": "ˈɔldiə",
    "Kotoba": "kətˈObə",
    "flibbertigibbet": "flˈɪbəɹtˌɪʤəbbɪt",
    "Nguyen": "nˈujɛn",
    "Saoirse": "sˈɜɹʃə",
    "xylophonist": "zIlˈɑfənˌɪst",
    "well-intentioned": "wˈɛlɪntˈɛnʃənd",
    "AT&T": "ˈAtiəntˈi",
    "-n": "ˈɛn",
    # no primary stress: the CLI's intonation pass must not add one
    "hmm": "həm",
    "what": "wˌʌt",
}
FALLBACK_GB = {
    "Hermione": "hɜːmˈIəni",
    "Kotoba": "kətˈQbə",
    "Saoirse": "sˈAəʃə",
    "xylophonist": "zIlˈɒfənˌɪst",
    "what": "wˌɒt",
}
G2P = {
    "es": (
        "Hola, ¿cómo estás? ¡Muy bien! El ordenador (portátil) es rápido.",
        "ˈola, ¿kˈomo estˈas? ¡mˈuj βjˈen! el ˌoɾðenaðˈoɾ (poɾtˈatil) ˈes rˈapiðo.",
    ),
    "fr-fr": (
        "Bonjour, comment ça va ? « Très bien », merci !",
        "bɔ̃ʒˈuʁ, kɔmˌɑ̃ sa vˈa ? “ tʁɛ bjˈɛ̃ ”, mɛʁsˈi !",
    ),
    "hi": ("नमस्ते, आप कैसे हैं? मैं ठीक हूँ।", "nəmˈʌsteː, ˌaːp kˈɛːseː hɛ̃? mɛ̃ ʈʰˈiːk hu\u0303"),  # u + combining tilde, not NFC ũ
    "it": ("Ciao, come stai? Sto bene, grazie!", "ʧˈao, kˌome stˈaj? stˈɔ bˈɛne, ɡrˈaʦje!"),
    "pt-br": (
        "O computador (notebook) é rápido; não é?",
        "ʊ kˌomputadˈor (nowtbˈʊk) ɛ xˈapidʊ; nˌɐ̃ʊ̃ ɛ?",
    ),
}


@needs_espeak
@pytest.mark.parametrize("british, expected", [(False, FALLBACK_US), (True, FALLBACK_GB)])
def test_fallback_pinned(misaki_espeak, british, expected):
    fb = misaki_espeak.EspeakFallback(british=british)
    got = {w: fb(tok(w)) for w in expected}
    assert got == {w: (ps, 2) for w, ps in expected.items()}


@needs_espeak
@pytest.mark.parametrize("language", sorted(G2P))
def test_g2p_pinned(misaki_espeak, language):
    text, expected = G2P[language]
    assert misaki_espeak.EspeakG2P(language=language)(text) == (expected, None)


@needs_espeak
def test_clause_without_primary_stress(misaki_espeak):
    # "और" (and) has no stressed syllable; the danda and the en dash end a
    # clause inside the text phonemizer hands espeak as one piece.
    hi = misaki_espeak.EspeakG2P(language="hi")
    assert hi("और। और") == ("ɔːɾ ɔːɾ", None)
    backend = misaki_espeak.EspeakFallback(british=False).backend
    assert backend.phonemize(["and – and"]) == ["ænd ænd "]
