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
or ``punkt`` to force a backend; default is ``auto``. ``punkt`` then uses no
network and no data (the tokenizer below is the untrained one): the desktop app
sets it while the model is still being downloaded.

The model's time is proportional to the amount of text and nearly the same
per call, so `split_many` runs one paragraph per thread, each with a model
call of its own: the boundaries are the ones the paragraph gets alone, and
no time goes to padding or to threads waiting for each other inside a call.

With ``background=True`` the threads run at a lower priority (Linux only):
the book is open by then, and the voice needs the processor more.

``TEXTPIPE_ONNX_THREADS`` sets how many run at once. Unset = half of the
logical CPUs, which is the number of cores on most computers.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from functools import cache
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

    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 1  # the threads are in `_pool`
    options.inter_op_num_threads = 1
    model = SaT("sat-3l-sm", ort_kwargs={"sess_options": options})
    model.model = _WindowByWindow(model.model)  # pyright: ignore[reportAttributeAccessIssue] -- stands in for its wrapper
    _sat_model = model
    return _sat_model


def _threads() -> int:
    value = os.environ.get("TEXTPIPE_ONNX_THREADS")
    return max(1, int(value) if value else (os.cpu_count() or 1) // 2)


_worker = threading.local()


_BACKGROUND_NICE = 10


def _new_pool(background: bool = False) -> ThreadPoolExecutor:
    def start() -> None:
        _worker.busy = True
        if background and sys.platform == "linux":
            # Linux has a priority per thread. These threads end with the
            # pool: raising it again afterwards isn't allowed. For the same
            # reason a priority that is lower already stays as it is.
            thread = threading.get_native_id()
            if os.getpriority(os.PRIO_PROCESS, thread) < _BACKGROUND_NICE:
                os.setpriority(os.PRIO_PROCESS, thread, _BACKGROUND_NICE)

    return ThreadPoolExecutor(_threads(), thread_name_prefix="sentences", initializer=start)


@cache
def _pool() -> ThreadPoolExecutor:
    return _new_pool()


class _WindowByWindow:
    """Wraps wtpsplit's model. A long text reaches it as a batch of
    overlapping windows; this runs them one at a time, which needs far less
    memory than all at once, and on the pool's threads unless this already is
    one of those."""

    def __init__(self, model):
        self._model = model
        self.config = model.config

    def __call__(self, input_ids, attention_mask):
        if len(input_ids) == 1:
            return self._model(input_ids=input_ids, attention_mask=attention_mask)
        import numpy as np

        def run(i: int):
            return self._model(input_ids=input_ids[i : i + 1], attention_mask=attention_mask[i : i + 1])["logits"]

        windows = range(len(input_ids))
        in_pool = getattr(_worker, "busy", False)
        return {"logits": np.concatenate(list(map(run, windows) if in_pool else _pool().map(run, windows)))}


def _fetch_punkt_data() -> None:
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


def _load_punkt():
    global _punkt_tokenizer
    if _punkt_tokenizer is not None:
        return _punkt_tokenizer
    if os.environ.get("TEXTPIPE_SENTENCE_BACKEND") != "punkt":
        _fetch_punkt_data()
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


# Text over 510 tokens (about 2,000 characters) goes through the model in
# windows that start this many tokens apart. wtpsplit's own default of 64
# reads every part of it 8 times; 128 reads it 4 times and moves about 1% of
# the boundaries in such long paragraphs.
_STRIDE = 128


def _split_wtpsplit(text: str) -> list[tuple[int, int]]:
    model = _load_wtpsplit()
    segments = model.split(text, stride=_STRIDE)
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


_OPENERS = "「『（《〈【“‘"
_CLOSERS = "」』）》〉】"


def _brackets_with_their_sentence(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Without a space after the full stop (Chinese, Japanese) a cut can land
    on the wrong side of a bracket: 行った。「 | ちょっと."""
    out: list[tuple[int, int]] = []
    for s, e in spans:
        if out and out[-1][1] == s:
            before, cut = out[-1][0], s
            while cut - 1 > before and text[cut - 1] in _OPENERS:
                cut -= 1
            while cut == s and s < e - 1 and text[s] in _CLOSERS:
                s = cut = s + 1
            out[-1] = (before, cut)
            s = cut
        out.append((s, e))
    return out


_HAN, _KANA = r"\u3400-\u4dbf\u4e00-\u9fff", r"\u3040-\u30ff"
# Chinese: a full stop, question or exclamation mark ends a sentence, also
# within a quotation (曰:「學而時習之,不亦說乎? | 有朋自遠方來…). Files often
# have the ASCII marks.
_CHINESE_END_RE = re.compile(rf"(?:[。！？]|(?<=[{_HAN}」』”])[?!])+[」』）》〉】”’]*")
# Japanese: only a full stop, and not one in a quotation that the sentence
# goes on after (「行った。」と言った).
_JAPANESE_END_RE = re.compile(r"。+(?![。」』）》〉】”’])")
_KANA_RE = re.compile(rf"[{_KANA}]")
_HAN_RE = re.compile(rf"[{_HAN}]")
_WORD_RE = re.compile(r"\w")


def _split_at_full_stops(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The model often leaves several Chinese or Japanese sentences in one,
    most of all in classical texts and quotations. Their full stops have no
    other use, so each one ends a sentence."""
    if not _HAN_RE.search(text):
        return spans
    end_re = _JAPANESE_END_RE if _KANA_RE.search(text) else _CHINESE_END_RE
    out: list[tuple[int, int]] = []
    for s, e in spans:
        pos = s
        for m in end_re.finditer(text, s, e):
            # Nothing but brackets left is no sentence.
            if m.end() < e and _WORD_RE.search(text, m.end(), e):
                out.append((pos, m.end()))
                pos = m.end()
                while text[pos].isspace():
                    pos += 1
        out.append((pos, e))
    return out


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Return non-overlapping, monotonically increasing (start, end) char
    offsets into ``text``, one per detected sentence, trimmed of
    surrounding whitespace. Empty/whitespace-only input returns []."""
    if not text or not text.strip():
        return []
    spans = _join_unfinished(text, _join_mid_word_cuts(text, _split_backend(text)))
    spans = _brackets_with_their_sentence(text, _split_glued_ellipses(text, spans))
    return _split_at_full_stops(text, spans)


# A text this long takes a thread more than a second. It gets all threads, a
# window each, instead of one thread that the rest then has to wait for.
_LONG_TEXT_CHARS = 4000


def split_many(texts: list[str], background: bool = False) -> Iterator[list[tuple[int, int]]]:
    """`split_sentences` for each of `texts`, in order, several at once."""
    if len(texts) < 2 or _threads() == 1 or get_backend() != "wtpsplit":
        yield from map(split_sentences, texts)
        return
    pool = _new_pool(background) if background else _pool()
    pending: list[Future | None] = [None] * len(texts)
    # In the background each long text takes one thread (the others must not
    # get work at normal priority), so those go first: the last one would
    # keep a single thread busy after all the others are done.
    if background:
        for i, text in enumerate(texts):
            if len(text) > _LONG_TEXT_CHARS:
                pending[i] = pool.submit(split_sentences, text)
    for i, text in enumerate(texts):
        if len(text) <= _LONG_TEXT_CHARS:
            pending[i] = pool.submit(split_sentences, text)
    try:
        for text, future in zip(texts, pending):
            yield split_sentences(text) if future is None else future.result()
    finally:
        for future in pending:
            if future is not None:
                future.cancel()  # the import failed or was stopped halfway
        if background:
            pool.shutdown(wait=False)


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


# What a sentence can end on, with any closing quotes and brackets after it.
_END_RE = re.compile(r"[.!?…:;—–。！？：；｡؟۔।](?:\s?[\"'”’“»«›‹)\]」』）】》〉])*$")
_ENDS_RE = re.compile(r"[.!?…。！？｡]")
_CLOSED_QUOTE_RE = re.compile(r"[」』]$")
# 「…」と言いました: "said" and the like, not a new sentence that starts with
# one of the common words in と.
_QUOTED_RE = re.compile(r"と(?!ても|ころ|うとう|きどき|きに|にかく|もかく|もに|つぜん|たん|なり|もだち)")
_HANGUL_OR_KANA_RE = re.compile(r"[\uac00-\ud7a3\u3040-\u30ff]")


def _join_unfinished(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """wtpsplit sometimes cuts in the middle of a sentence ("lief so schnell |
    sie konnte", 북풍과 해가 | 누가). Where nothing before the cut can end a
    sentence, the two go together again when the text shows that it goes on:

    - a small letter follows, in a text that has capitals;
    - Korean or Japanese, in a text that does end its sentences with a mark;
    - Japanese: と after a closing quote (「…」 | と言いました)."""
    has_capitals = any(c.isupper() for c in text)
    has_ends = bool(_ENDS_RE.search(text))
    out: list[tuple[int, int]] = []
    for s, e in spans:
        if out and "\n" not in text[out[-1][1] : s]:
            start, end = out[-1]
            before = text[max(start, end - 8) : end]
            closed_quote = bool(_CLOSED_QUOTE_RE.search(before))
            if closed_quote:
                goes_on = bool(_QUOTED_RE.match(text, s))
            elif _END_RE.search(before) or before[-1] in "「『（":
                goes_on = False
            else:
                goes_on = (has_capitals and text[s].islower()) or (
                    has_ends and bool(_HANGUL_OR_KANA_RE.search(text, start, e))
                )
            if goes_on:
                out[-1] = (start, e)
                continue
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
