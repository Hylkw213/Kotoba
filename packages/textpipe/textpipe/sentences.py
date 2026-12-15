"""Sentence splitting with character offsets.

Primary backend: ``wtpsplit-lite`` (``sat-3l-sm``, ONNX, CPU, MIT). Verified
working in this environment (model + tokenizer fetched from the Hugging
Face Hub on first use, cached under ``HF_HOME``/the default HF cache
thereafter) and correctly avoids splitting inside "Dr.", "e.g.", "U.S.",
and "3.14".

Fallback: NLTK Punkt (``punkt_tab``), downloaded into this package's own
cache directory (``textpipe/.nltk_data``) on first use if not already
present, used only if wtpsplit-lite fails to import or its model can't be
fetched (offline, etc).

Set the ``TEXTPIPE_SENTENCE_BACKEND`` environment variable to ``wtpsplit``
or ``punkt`` to force a backend (mainly for tests); default is ``auto``.

``TEXTPIPE_ONNX_THREADS`` caps the SaT model's ONNX threads (and turns off
spin-waiting). Set it when several processes split sentences at once --
the api's extraction pool does: by default each ONNX session wants every
core, and 4 workers x 8 spinning threads on 8 cores ran at 44 paragraphs/s
where 4 x 2 non-spinning threads ran at 79. Unset = ONNX's defaults, which
are right for a single process (the CLI, tests).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_PACKAGE_DIR = Path(__file__).resolve().parent


def _nltk_data_dir() -> Path:
    """Where punkt_tab is looked up and downloaded to: the first entry of
    $NLTK_DATA when it's set (the api image and the desktop app both set
    it; in the desktop app this package sits in a read-only AppImage), else
    a `.nltk_data` dir inside this package."""
    env = os.environ.get("NLTK_DATA")
    if env:
        return Path(env.split(os.pathsep)[0])
    return _PACKAGE_DIR / ".nltk_data"

_sat_model = None
_punkt_tokenizer = None
_active_backend: str | None = None


def _load_wtpsplit():
    global _sat_model
    if _sat_model is not None:
        return _sat_model
    from wtpsplit_lite import SaT

    _sat_model = SaT("sat-3l-sm", ort_kwargs=_ort_kwargs())
    return _sat_model


def _ort_kwargs() -> dict | None:
    threads = os.environ.get("TEXTPIPE_ONNX_THREADS")
    if not threads:
        return None
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = max(1, int(threads))
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return {"sess_options": options}


def _load_punkt():
    global _punkt_tokenizer
    if _punkt_tokenizer is not None:
        return _punkt_tokenizer
    import nltk

    data_dir = _nltk_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    nltk_path = str(data_dir)
    if nltk_path not in nltk.data.path:
        nltk.data.path.insert(0, nltk_path)
    try:
        nltk.data.find("tokenizers/punkt_tab")
    except LookupError:
        nltk.download("punkt_tab", download_dir=nltk_path, quiet=True)
    from nltk.tokenize.punkt import PunktSentenceTokenizer

    extra_abbrev = {
        "dr", "mr", "mrs", "ms", "prof", "sr", "jr", "st", "vs", "etc",
        "e.g", "i.e", "u.s", "u.k", "vol", "fig", "no", "cf", "al",
    }
    tok = PunktSentenceTokenizer()
    tok._params.abbrev_types.update(extra_abbrev)
    _punkt_tokenizer = tok
    return _punkt_tokenizer


def get_backend() -> str:
    """Which backend is actually active ('wtpsplit' or 'punkt'). Triggers
    loading on first call."""
    global _active_backend
    if _active_backend is not None:
        return _active_backend
    forced = os.environ.get("TEXTPIPE_SENTENCE_BACKEND", "auto")
    if forced == "punkt":
        _load_punkt()
        _active_backend = "punkt"
        return _active_backend
    if forced in ("auto", "wtpsplit"):
        try:
            _load_wtpsplit()
            _active_backend = "wtpsplit"
            return _active_backend
        except Exception:
            if forced == "wtpsplit":
                raise
    _load_punkt()
    _active_backend = "punkt"
    return _active_backend


def _split_wtpsplit(text: str) -> list[tuple[int, int]]:
    model = _load_wtpsplit()
    segments = model.split(text)
    offsets: list[tuple[int, int]] = []
    pos = 0
    for seg in segments:
        start, end = pos, pos + len(seg)
        s, e = start, end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            offsets.append((s, e))
        pos = end
    return offsets


def _split_punkt(text: str) -> list[tuple[int, int]]:
    tok = _load_punkt()
    return list(tok.span_tokenize(text))


_ELLIPSIS_GLUED_RE = re.compile(r"(?:\.\.\.|\u2026)(?=[A-Z])")


def _split_glued_ellipses(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """"past...It" has no space after the ellipsis so neither backend breaks
    there; treat ellipsis + capital letter as a boundary. Offsets into
    ``text`` are unchanged: a span is just cut in two."""
    out: list[tuple[int, int]] = []
    for s, e in spans:
        pos = s
        for m in _ELLIPSIS_GLUED_RE.finditer(text, s, e):
            if m.end() < e:
                out.append((pos, m.end()))
                pos = m.end()
        out.append((pos, e))
    return out


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Return non-overlapping, monotonically increasing (start, end) char
    offsets into ``text``, one per detected sentence, trimmed of
    surrounding whitespace. Empty/whitespace-only input returns []."""
    if not text or not text.strip():
        return []
    return _split_glued_ellipses(text, _join_mid_word_cuts(text, _split_backend(text)))


def _spaced_word_char(c: str) -> bool:
    # Latin, Greek, Cyrillic, Armenian: scripts that put spaces between
    # words. Thai, Chinese or Japanese can end a sentence between two
    # letters, so a cut there stays.
    return c.isalnum() and ord(c) < 0x0590


def _join_mid_word_cuts(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """wtpsplit sometimes cuts inside a word ("tipstaff" -> "tips" | "taff",
    found on a Gutenberg book). Chunks join sentences with a space, so the
    engine then says two words. A cut with a letter or digit on both sides
    and nothing between is no sentence end: join the two spans."""
    out: list[tuple[int, int]] = []
    for s, e in spans:
        if out and out[-1][1] == s and _spaced_word_char(text[s - 1]) and _spaced_word_char(text[s]):
            out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


def _split_backend(text: str) -> list[tuple[int, int]]:
    backend = get_backend()
    if backend == "wtpsplit":
        try:
            return _split_wtpsplit(text)
        except Exception:
            # wtpsplit asserts on text its tokenizer reduces to nothing
            # (lone U+FFFD, control or zero-width characters from a PDF):
            # one sentence rather than a failed import
            s, e = 0, len(text)
            while s < e and text[s].isspace():
                s += 1
            while e > s and text[e - 1].isspace():
                e -= 1
            return [(s, e)]
    return _split_punkt(text)
