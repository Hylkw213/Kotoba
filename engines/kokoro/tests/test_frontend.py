"""The torch-free front end: segmenting, timings, and that the ONNX path
never imports torch or kokoro. No misaki, espeak-ng or model needed.

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi pytest engines/kokoro/tests
"""

import os
import sys
from dataclasses import dataclass

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from kokoro import frontend as fe  # noqa: E402
from kokoro import onnx_model as om  # noqa: E402


@dataclass
class Tok:
    text: str
    phonemes: str | None
    whitespace: str = " "
    start_ts: float | None = None
    end_ts: float | None = None


def test_short_text_is_one_segment_and_missing_phonemes_become_empty():
    toks = [Tok("Hi", "hI"), Tok("zzz", None), Tok("there", "ðɛɹ", ""), Tok(".", ".", "")]
    [(text, ps, out)] = fe.en_tokenize(toks)
    assert text == "Hi zzz there."
    assert ps == "hI  ðɛɹ."
    assert out == toks and toks[1].phonemes == ""


def test_long_text_breaks_after_the_last_sentence_end():
    words = [Tok(f"w{i}", "a" * 9) for i in range(60)]  # 10 phonemes each
    words[29].whitespace = ""
    words.insert(30, Tok(".", "."))
    segments = list(fe.en_tokenize(words))
    assert len(segments) == 2
    assert segments[0][0].endswith("w29.")
    assert segments[1][0].startswith("w30 ")
    assert all(len(ps) <= fe.MAX_PHONEMES for _, ps, _ in segments)
    assert [t for _, _, g in segments for t in g] == words


def test_split_text_at_sentences_and_newlines_keeps_everything():
    text = "Uno dos tres. " * 60 + "\n\nFin"
    chunks = fe.split_text(text)
    assert chunks[-1] == "Fin"
    assert all(len(c) <= fe.CHUNK_CHARS for c in chunks)
    assert "".join(chunks).replace(" ", "") == text.replace(" ", "").replace("\n", "")
    assert fe.split_text(" \n ") == []
    assert fe.split_text("a" * 1000) == ["a" * 1000]  # the engine splits its phonemes


def test_join_timestamps():
    # pad 5, "ab" 10+10, space 4, "c" 20, pad 5 (1/40 s frames). The space is
    # split between the words: the first ends, and the second starts, mid-space.
    toks = [Tok("x", "ab"), Tok("y", "c", "")]
    fe.join_timestamps(toks, np.array([5, 10, 10, 4, 20, 5]))
    assert (toks[0].start_ts, toks[0].end_ts) == (8 / 80, 52 / 80)
    assert (toks[1].start_ts, toks[1].end_ts) == (52 / 80, 96 / 80)


def test_a_token_without_phonemes_takes_one_space():
    # "a", nothing, "b": two spaces in a row, 4 frames each.
    toks = [Tok("x", "a"), Tok("%", ""), Tok("y", "b", "")]
    fe.join_timestamps(toks, np.array([1, 10, 4, 4, 10, 1]))
    assert toks[1].start_ts is None
    assert (toks[2].start_ts, toks[2].end_ts) == (32 / 80, 56 / 80)


def test_join_timestamps_too_short_is_a_no_op():
    tok = Tok("x", "a")
    fe.join_timestamps([tok], np.array([5, 5]))
    assert tok.start_ts is None


def test_onnx_path_imports_neither_torch_nor_the_kokoro_package(monkeypatch):
    monkeypatch.setenv("KOKORO_RUNTIME", "onnx")
    monkeypatch.setitem(sys.modules, "torch", None)  # importing it raises
    from kokoro import engine as eng

    class FakeOnnx:
        device = "cpu"

        def run(self, phonemes, ref_s, speed):
            n = len(phonemes) + 2
            return om.OnnxOutput(np.zeros(n * 6000, np.float32), np.full(n, 10, np.int64))

    class FakeStore:
        def pack(self, voice):
            return np.zeros((510, 1, 256), np.float32)

    b = eng.Backend()
    b._onnx = FakeOnnx()
    b._store = FakeStore()
    b._frontends["a"] = type("F", (), {"segments": lambda self, text: [(text, "hI ðɛɹ", [Tok("Hi", "hI"), Tok("there", "ðɛɹ", "")])]})()
    out = b.synth("Hi there", "af_heart", seed=3)
    assert [w.w for w in out.words] == ["Hi", "there"]
    assert out.words[0].e <= out.words[1].s
    b.unload()


def test_over_long_phonemes_are_split_not_cut(monkeypatch):
    monkeypatch.setenv("KOKORO_RUNTIME", "onnx")
    from kokoro import engine as eng

    b = eng.Backend()
    b._onnx = object()
    phonemes = " ".join(["b" * 40] * 30)
    b._frontends["e"] = type("F", (), {"segments": lambda self, text: [(text, phonemes, [])]})()
    segments = b.prepare("x", "ef_dora").segments
    assert len(segments) > 1
    assert " ".join(ps for _, ps, _ in segments) == phonemes
