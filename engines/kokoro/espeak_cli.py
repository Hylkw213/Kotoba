"""espeak-ng as a separate program, for misaki's espeak-based G2P.

Why this exists (licensing): misaki's `[en]` extra pulls in
`phonemizer-fork` and `espeakng-loader`, both GPL-3.0, and `misaki.espeak`
uses them to load `libespeak-ng.so` *into the engine's own process* -- for
English out-of-vocabulary words (`EspeakFallback`) and for every
non-English Kokoro language (`EspeakG2P`). That makes the engine a combined
work with GPL code. Kotoba ships under a non-GPL licence, so the image
installs misaki *without* that extra and this module instead runs the
`espeak-ng` command-line program (Debian's package, installed by
engines/base/Dockerfile) as a separate process, talking to it only through
argv and stdout. Nothing GPL is imported or linked.

How: misaki's own `misaki/espeak.py` (Apache-2.0) is executed unchanged,
with the two names it imports from the GPL packages (`phonemizer` and
`espeakng_loader`) resolved -- only for the duration of that one module
load -- to small stand-ins defined here. So `EspeakFallback` and
`EspeakG2P`, including their espeak-IPA -> misaki phoneme mappings (E2M),
are misaki's code verbatim; only the thing they call `.phonemize()` on is
different: `CliEspeakBackend`, which reproduces what phonemizer's
`EspeakBackend.phonemize([text])` returns for the options misaki uses
(`preserve_punctuation=True, with_stress=True, tie='^'`, and
`language_switch` 'keep-flags' (the default) or 'remove-flags') by running
`espeak-ng -q -m --ipa --tie=U+0361 -v <voice> -- <text as SSML>` once per
punctuation-delimited piece of the input (the SSML is only there to end
each clause in a `<break/>` -- see `_espeak`), cached per string.

The result is installed as `sys.modules["misaki.espeak"]` by `install()`,
which must run before `kokoro` is imported (kokoro's pipeline does `from
misaki import en, espeak` at import time; without this, that import fails
because `phonemizer` is not installed). See frontend.py.

Debian's espeak-ng (1.52.0 in python:3.12-slim) is the same version as
the library espeakng-loader 0.2.4 bundled, with byte-identical en/es/fr/
hi/it/pt dictionaries, and the output was compared against the old
in-process path on ~1,800 words/sentences with no differences (see
tests/test_espeak_cli.py, which pins a sample).

Failure behaviour: if the `espeak-ng` binary is missing, constructing a
backend raises; `frontend.Frontend` catches that for English, logs it and
runs misaki with no fallback (OOV words are dropped, as upstream does). A
failing/timing-out call at synthesis time is logged and treated as "no
phonemes" for that word or chunk -- synthesis never crashes on it.
"""

from __future__ import annotations

import functools
import importlib.util
import logging
import re
import shutil
import subprocess
import sys
import types

logger = logging.getLogger("engine.kokoro.espeak")

ESPEAK_BIN = "espeak-ng"
# One espeak-ng run is ~10-25 ms (mostly loading the dictionary); a word or
# a <=300-char chunk never comes near this.
TIMEOUT_S = 10.0
# Phonemized strings are cached per backend (= per language). Book text
# repeats its names a lot, and a cache hit skips the process entirely.
CACHE_SIZE = 4096

# espeak's own tie character (U+0361). misaki asks for '^'; phonemizer
# gets U+0361 from espeak and swaps it for '^' afterwards, and so do we.
_ESPEAK_TIE = "͡"
# Same marks phonemizer preserves by default.
_PUNCT_MARKS = ';:,.!?¡¿—…"«»“”(){}[]'
_PUNCT_RE = re.compile(r"(\s*[" + re.escape(_PUNCT_MARKS) + r"]+\s*)+")
_LANG_FLAG_RE = re.compile(r"\(.+?\)")

# Characters that are NOT in phonemizer's marks (so they reach espeak-ng)
# but that espeak-ng 1.52 ends a clause at -- e.g. the Devanagari danda,
# the en dash, fullwidth/CJK punctuation. Found by running every Unicode
# P*/S*/Z* character through `espeak-ng` between two words and counting
# clause lines (the same for every voice). The first set ends a clause
# anywhere, the second only before whitespace or the end of the text.
# Each such character is turned into `<break/>` (see `_espeak`).
_CLAUSE_END_ALWAYS = (
    "։।෴།᠁⋮⋯⋰⋱、。"
    "︙！，．：；？"
)
_CLAUSE_END_BEFORE_SPACE = (
    ";·՝،؛؟۔܀܁܂܃"
    "܄܆܇܈܉߸߹॥༎༔჻"
    "።፣፤፥፦፧፨᙮᠂᠃᠄"
    "᠈᠉᥄᥅– ‼⁇⁏❓❔"
    "❕❗❢❣⦂⳹⳺⳻⳾⸲⸳"
    "⸴⸵⸺⸻⸼⹁꓾꓿꘍꘎꘏"
    "꛳꛴꛵꛶꛷︐︑︒︓︔︕"
    "︖︱︲﹐﹑﹒﹔﹕﹖﹗｡"
    "､"
)
_CLAUSE_END_CHARS = frozenset(_CLAUSE_END_ALWAYS + _CLAUSE_END_BEFORE_SPACE)
_CLAUSE_END_RUN_RE = re.compile("[" + _CLAUSE_END_ALWAYS + _CLAUSE_END_BEFORE_SPACE + "]+")
_SPACE_RE = re.compile(r"\s*")
_BREAK = "<break/>"


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _to_ssml(text: str) -> str:
    """`text` as SSML in which every clause espeak-ng would find ends in
    `<break/>` (see `CliEspeakBackend._espeak` for why).

    Mirrors espeak-ng's own clause splitting (readclause.c) for the input
    that can reach it here, i.e. text with phonemizer's marks already cut
    out: a blank line (newline, spaces, newline) ends a paragraph; a run of
    the characters above ends a clause if the first one is an
    "always" character or the run is followed by whitespace or the end,
    and -- unless a newline follows -- only once the clause has a letter or
    digit (otherwise espeak speaks the character's name, so it is left in).
    """
    out: list[str] = []
    plain_start = 0
    any_alnum = False
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            ws = _SPACE_RE.match(text, i + 1)
            if "\n" in ws.group():
                out += [_escape(text[plain_start:i]), _BREAK]
                i = plain_start = ws.end()
                any_alnum = False
                continue
        elif c in _CLAUSE_END_CHARS:
            run_end = _CLAUSE_END_RUN_RE.match(text, i).end()
            after = _SPACE_RE.match(text, run_end).group()
            ends = c in _CLAUSE_END_ALWAYS or run_end == n or bool(after)
            if ends and (any_alnum or "\n" in after):
                out += [_escape(text[plain_start:i]), _BREAK]
                plain_start = run_end
                any_alnum = False
            i = run_end
            continue
        elif c.isalnum():
            any_alnum = True
        i += 1
    out += [_escape(text[plain_start:]), _BREAK]
    return "".join(out)


def find_espeak() -> str | None:
    return shutil.which(ESPEAK_BIN)


@functools.lru_cache(maxsize=1)
def _voice_table(binary: str) -> dict[str, str]:
    """language code -> voice file id, first voice per language in
    `espeak-ng --voices` order (sorted by relevance, the order phonemizer
    picks from too). MBROLA voices (`mb/...`) are skipped: they need the
    separate MBROLA synthesizer, which the Windows eSpeak NG installer
    lists voices for but doesn't ship -- and for Hindi they rank above
    the real voice, so every Hindi call failed there."""
    out = subprocess.run(
        [binary, "--voices"], capture_output=True, timeout=TIMEOUT_S, check=True
    ).stdout.decode("utf-8", "replace")
    table: dict[str, str] = {}
    for line in out.splitlines()[1:]:
        # Pty Language Age/Gender VoiceName File Other Languages
        cols = line.split()
        if len(cols) >= 5 and cols[1] not in table and not cols[4].replace("\\", "/").startswith("mb/"):
            table[cols[1]] = cols[4]
    return table


class CliEspeakBackend:
    """Stand-in for `phonemizer.backend.EspeakBackend`: the subset misaki uses.

    `phonemize([text])` returns a one-element list shaped exactly like
    phonemizer's (each word followed by one space, punctuation marks put
    back where they were, tie char '^'), or `[]` when espeak-ng fails.
    """

    def __init__(
        self,
        language: str,
        preserve_punctuation: bool = False,
        with_stress: bool = False,
        tie: str | bool = False,
        language_switch: str = "keep-flags",
        **_ignored,
    ) -> None:
        if not (preserve_punctuation and with_stress and tie == "^"):
            # Not a general phonemizer replacement: only the options misaki
            # 0.9.4 passes are reproduced (and tested).
            raise ValueError("CliEspeakBackend supports misaki's options only")
        if language_switch not in ("keep-flags", "remove-flags"):
            raise ValueError(f"unsupported language_switch {language_switch!r}")
        binary = find_espeak()
        if binary is None:
            raise RuntimeError(f"{ESPEAK_BIN} not found on PATH")
        voice = _voice_table(binary).get(language)
        if voice is None:
            raise RuntimeError(f"{ESPEAK_BIN} has no voice for language {language!r}")
        self.language = language
        self._binary = binary
        self._voice = voice
        self._remove_flags = language_switch == "remove-flags"
        self._known: dict[str, str] = {}  # espeak's output for a word, see `prepare_words`
        self._phonemize_one = functools.lru_cache(maxsize=CACHE_SIZE)(self._phonemize_uncached)

    def phonemize(self, text: list[str]) -> list[str]:
        if isinstance(text, str):
            raise TypeError("phonemize() takes a list of str")
        # misaki only ever passes one string; nothing to batch. Empty
        # strings are dropped, as phonemizer drops them.
        out = []
        for line in text:
            if not line:
                continue
            ps = self._phonemize_one(line)
            if ps is None:
                return []
            out.append(ps)
        return out

    def prepare_words(self, words: list[str]) -> None:
        """Has espeak say `words`, each on its own, in one run instead of one
        each. `phonemize` then finds them here."""
        pieces = {p for w in words for p in _PUNCT_RE.split(w) if p and p.strip()} - self._known.keys()
        # Text espeak would find more than one clause in is left out: its
        # lines can't be told apart.
        todo = [p for p in pieces if _to_ssml(p).count(_BREAK) == 1 and "\n" not in p]
        if not todo:
            return
        lines = (self._run("".join(_to_ssml(p) for p in todo)) or "").split("\n")
        # One line per clause, and empty ones after the last.
        if len(lines) < len(todo) or any(lines[len(todo) :]):
            return
        if len(self._known) > 4 * CACHE_SIZE:
            self._known.clear()
        self._known.update(zip(todo, lines))

    # -- internals -------------------------------------------------------

    def _phonemize_uncached(self, line: str) -> str | None:
        # Punctuation is invisible to espeak's phoneme output, so (like
        # phonemizer) cut the line at runs of punctuation, phonemize the
        # pieces in between and stitch the marks back in, verbatim.
        pieces: list[tuple[bool, str]] = []  # (is_mark, text)
        pos = 0
        for m in _PUNCT_RE.finditer(line):
            if m.start() > pos:
                pieces.append((False, line[pos : m.start()]))
            pieces.append((True, m.group()))
            pos = m.end()
        if pos < len(line):
            pieces.append((False, line[pos:]))

        out = ""
        for i, (is_mark, piece) in enumerate(pieces):
            if is_mark:
                out += piece
                continue
            ps = self._espeak(piece)
            if ps is None:
                return None
            ps = self._postprocess(ps)
            # Words end in one space unless a mark follows directly.
            if i + 1 < len(pieces):
                ps = ps.rstrip(" ")
            out += ps
        if len(pieces) == 1 and pieces[0][0]:
            return out  # punctuation only: phonemizer adds no space
        if pieces and pieces[-1][0] and not out.endswith(" "):
            out += " "
        return out

    def _postprocess(self, raw: str) -> str:
        """espeak's clause lines -> phonemizer's one-line word list."""
        # One stdout line per clause; phonemizer gets the same clauses one
        # `espeak_TextToPhonemes` call at a time and joins them with a space.
        line = " ".join(clause for clause in raw.split("\n") if clause)
        line = line.strip().replace("  ", " ")
        line = re.sub(r"_+", "_", line)
        line = line.replace("_ ", " ")
        if self._remove_flags:
            line = _LANG_FLAG_RE.sub("", line)
        if not line:
            return ""
        return "".join(w.strip().replace(_ESPEAK_TIE, "^") + " " for w in line.split(" "))

    def _espeak(self, text: str) -> str | None:
        """Runs espeak-ng once on `text`; its raw IPA stdout, or None."""
        # No shell, and the text is on stdin, so text starting with '-' is
        # never an option. A NUL means nothing to espeak.
        text = text.replace("\0", " ")
        if text in self._known:
            return self._known[text]
        # SSML mode (-m) only so every clause can end in `<break/>`. The
        # CLI prints phonemes after espeak-ng's intonation pass, which
        # gives a clause with no primary stress one on its strongest
        # syllable ("hmm" -> hˈəm); phonemizer's `espeak_TextToPhonemes`
        # never runs that pass ("hmm" -> həm). A clause ended by a break
        # has intonation type "none", the one case the pass leaves alone.
        # So: a break after the text, and one in place of each character
        # espeak would otherwise end a clause at (dropping that character
        # changes nothing else espeak outputs; pinned by the tests).
        #
        # The text goes in on stdin as UTF-8, never in argv: on Windows a
        # console program's argv passes through the ANSI code page, which
        # turned every character outside it into "?" or dropped the text
        # (Hindi came back empty). For the same reason the tie is a bare
        # `--tie`, whose default is U+0361, not `--tie=<U+0361>`. The
        # trailing newline matters: without it espeak-ng's stdin reader
        # loses the last character.
        return self._run(_to_ssml(text))

    def _run(self, ssml: str) -> str | None:
        argv = [self._binary, "-q", "-m", "--ipa", "--tie", "-v", self._voice, "--stdin"]
        try:
            proc = subprocess.run(argv, input=(ssml + "\n").encode("utf-8"), capture_output=True, timeout=TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("%s failed on %r: %s", ESPEAK_BIN, ssml[:80], exc)
            return None
        if proc.returncode != 0:
            logger.warning(
                "%s exited %d on %r: %s",
                ESPEAK_BIN,
                proc.returncode,
                ssml[:80],
                proc.stderr.decode("utf-8", "replace").strip()[:200],
            )
            return None
        return proc.stdout.decode("utf-8", "replace")


class _NoopEspeakWrapper:
    """`phonemizer.backend.espeak.wrapper.EspeakWrapper` stand-in: misaki
    points it at espeakng-loader's bundled library/data at import time;
    the CLI uses its own data, so both calls are no-ops."""

    @staticmethod
    def set_library(_path) -> None:
        pass

    @staticmethod
    def set_data_path(_path) -> None:
        pass


def _stub_modules() -> dict[str, types.ModuleType]:
    phonemizer = types.ModuleType("phonemizer")
    backend = types.ModuleType("phonemizer.backend")
    espeak = types.ModuleType("phonemizer.backend.espeak")
    wrapper = types.ModuleType("phonemizer.backend.espeak.wrapper")
    loader = types.ModuleType("espeakng_loader")
    phonemizer.backend = backend
    backend.EspeakBackend = CliEspeakBackend
    backend.espeak = espeak
    espeak.wrapper = wrapper
    wrapper.EspeakWrapper = _NoopEspeakWrapper
    loader.get_library_path = lambda: None
    loader.get_data_path = lambda: None
    return {
        "phonemizer": phonemizer,
        "phonemizer.backend": backend,
        "phonemizer.backend.espeak": espeak,
        "phonemizer.backend.espeak.wrapper": wrapper,
        "espeakng_loader": loader,
    }


def load_misaki_espeak() -> types.ModuleType:
    """misaki's `misaki/espeak.py`, executed with the GPL imports resolved
    to the stand-ins above. The stand-ins live in `sys.modules` only while
    that one module body runs; afterwards nothing named `phonemizer` or
    `espeakng_loader` is importable (or imported) in this process."""
    spec = importlib.util.find_spec("misaki.espeak")
    if spec is None or spec.loader is None:
        raise ImportError("misaki is not installed")
    module = importlib.util.module_from_spec(spec)
    module.__kotoba_cli__ = True
    stubs = _stub_modules()
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        spec.loader.exec_module(module)
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    return module


def install() -> types.ModuleType:
    """Makes `misaki.espeak` the CLI-backed module (idempotent). Call it
    before the first `import kokoro`."""
    current = sys.modules.get("misaki.espeak")
    if current is not None and getattr(current, "__kotoba_cli__", False):
        return current
    module = load_misaki_espeak()
    import misaki

    sys.modules["misaki.espeak"] = module
    misaki.espeak = module
    pipeline = sys.modules.get("kokoro.pipeline")
    if pipeline is not None:  # kokoro got imported first: repoint it too
        pipeline.espeak = module
    if find_espeak() is None:
        logger.warning(
            "%s not found on PATH: English out-of-vocabulary words will be "
            "skipped and non-English voices will not load",
            ESPEAK_BIN,
        )
    return module


@functools.lru_cache(maxsize=32)
def _voice_backend(language: str) -> CliEspeakBackend:
    return CliEspeakBackend(language, preserve_punctuation=True, with_stress=True, tie="^")


@functools.lru_cache(maxsize=8192)
def phonemize_word(word: str, language: str) -> str | None:
    """Raw espeak IPA (ties as '^', stress marks before the syllable) of one
    word in the voice for `language` ("tr", "pl", ...), or None when
    espeak-ng is missing, has no such voice, or fails. Cached per
    (word, language), so a name repeated through a book runs espeak once.
    Used by names.py for names with non-English letters."""
    try:
        out = _voice_backend(language).phonemize([word])
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.warning("espeak %s phonemize of %r failed: %s", language, word, exc)
        return None
    return out[0].strip() if out else None
