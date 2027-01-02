"""Which text of an EPUB is italic or bold: the HTML tags, inline ``style``
attributes, and the simple rules of the book's stylesheets. Also which
elements those stylesheets hide.

Only ``font-style``, ``font-weight``, ``display`` and ``visibility`` are read, and only rules for a tag
and/or classes (``i``, ``.italic``, ``span.calibre3``) -- which is how books
and their converters write them. Rules with combinators, ids, attributes or
pseudo-classes, and everything inside an at-rule (``@media``), are ignored:
missing some emphasis is better than making a whole chapter italic. What one
of those might show again is not hidden.

A style is a small int, ``ITALIC | BOLD``. Text carries one per character
(``bytes``, as long as the text), or ``None`` for text without any.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

ITALIC = 1
BOLD = 2
# Not styles of text: for `Stylesheet.hides`.
_NO_DISPLAY = 4
_INVISIBLE = 8
_NAMES = ((ITALIC, "italic"), (BOLD, "bold"))

# What a browser shows without any stylesheet.
_TAG_STYLES = {
    "i": ITALIC, "em": ITALIC, "cite": ITALIC, "dfn": ITALIC, "var": ITALIC, "address": ITALIC,
    "b": BOLD, "strong": BOLD,
}

# More than any real stylesheet; the rest is not looked at.
MAX_CSS_CHARS = 1_000_000

_COMBINATOR_RE = re.compile(r"[\s>+~]+")
_PSEUDO_ELEMENT_RE = re.compile(r"::|:(?:before|after|first-l)", re.IGNORECASE)
_SELECTOR_RE = re.compile(r"([a-zA-Z][\w-]*|\*)?((?:\.[\w-]+)*)")

# (bits it decides, their values)
_Change = tuple[int, int]
_NO_CHANGE: _Change = (0, 0)


def _parse_declarations(text: str) -> _Change:
    mask = value = 0
    for declaration in text.split(";"):
        name, _, val = declaration.partition(":")
        name = name.strip().lower()
        if name not in ("font-style", "font-weight", "font", "display", "visibility"):
            continue
        words = val.lower().replace("!important", " ").split()
        if not words or words[0] in ("inherit", "unset"):
            continue
        if name in ("display", "visibility"):
            bit = _NO_DISPLAY if name == "display" else _INVISIBLE
            mask |= bit
            value = value & ~bit | (bit if words[0] in ("none", "hidden") else 0)
        if name == "font":  # shorthand: resets what it doesn't name
            # The family comes last and may be called anything ("Foo Bold").
            size = next((i for i, w in enumerate(words) if w[0].isdigit() and not w.isdigit()), len(words))
            words = words[:size]
        if name in ("font-style", "font"):
            mask |= ITALIC
            value = value & ~ITALIC | (ITALIC if {"italic", "oblique"} & set(words) else 0)
        if name in ("font-weight", "font"):
            mask |= BOLD
            bold = any(w in ("bold", "bolder") or (w.isdecimal() and int(w[:5]) >= 600) for w in words)
            value = value & ~BOLD | (BOLD if bold else 0)
    return mask, value


def _strip_comments(css: str) -> str:
    out = []
    pos = 0
    while (start := css.find("/*", pos)) >= 0:
        out.append(css[pos:start])
        end = css.find("*/", start + 2)
        if end < 0:
            return "".join(out)
        pos = end + 2
    out.append(css[pos:])
    return " ".join(out)


def _rules(css: str) -> Iterable[tuple[str, str]]:
    """The stylesheet's top-level ``(selectors, declarations)``."""
    pos = 0
    while (brace := css.find("{", pos)) >= 0:
        # "@import ...;" and "@charset ...;" have no block of their own.
        selectors = css[pos:brace].rpartition(";")[2].strip()
        end = css.find("}", brace)
        if end < 0:
            return
        if selectors.startswith("@"):
            depth = 1
            i = brace + 1
            for m in re.compile(r"[{}]").finditer(css, i):
                depth += 1 if m.group() == "{" else -1
                if depth == 0:
                    end = m.start()
                    break
            else:
                return
        else:
            yield selectors, css[brace + 1 : end]
        pos = end + 1


class Stylesheet:
    """The italic/bold rules of one content document's stylesheets, in order."""

    def __init__(self, sources: Iterable[str] = ()) -> None:
        # Last class of the selector, or else its tag -> its rules, as
        # ((specificity, position), tag or "", classes, change).
        self._rules: dict[str, list[tuple[tuple[int, int, int], str, frozenset[str], _Change]]] = {}
        # Tag or "", and classes, of what a rule that isn't simple shows.
        self._shown: list[tuple[str, frozenset[str]]] = []
        self._hides = False
        n = 0
        for css in sources:
            for selectors, declarations in _rules(_strip_comments(css[:MAX_CSS_CHARS])):
                change = _parse_declarations(declarations)
                if change == _NO_CHANGE:
                    continue
                for selector in selectors.split(","):
                    m = _SELECTOR_RE.fullmatch(selector.strip())
                    if not m:
                        self._note_shown(selector.strip(), change)
                    if not m or not m.group(0):
                        continue
                    tag = (m.group(1) or "").lower()
                    if tag == "*":
                        tag = ""
                    classes = [c for c in m.group(2).split(".") if c]
                    if not tag and not classes:
                        continue  # "*": says nothing about emphasis
                    n += 1
                    key = f".{classes[-1]}" if classes else tag
                    rule = ((len(classes), 1 if tag else 0, n), tag, frozenset(classes), change)
                    self._rules.setdefault(key, []).append(rule)
                    self._hides = self._hides or bool(change[1] & (_NO_DISPLAY | _INVISIBLE))

    def _note_shown(self, selector: str, change: _Change) -> None:
        mask, value = change
        if not mask & ~value & (_NO_DISPLAY | _INVISIBLE) or _PSEUDO_ELEMENT_RE.search(selector):
            return
        m = _SELECTOR_RE.match(_COMBINATOR_RE.split(selector)[-1])
        if m:
            tag = (m.group(1) or "").lower().replace("*", "")
            self._shown.append((tag, frozenset(c for c in m.group(2).split(".") if c)))

    def _changes(self, el, tag: str) -> list[_Change]:
        """What the rules for ``el`` and its own ``style`` decide, in order."""
        out: list[_Change] = []
        if self._rules:
            matches = list(self._rules.get(tag, ()))
            classes = (el.get("class") or "").split()
            for c in classes:
                matches += [r for r in self._rules.get(f".{c}", ()) if r[1] in ("", tag) and r[2].issubset(classes)]
            out = [r[3] for r in sorted(matches, key=lambda r: r[0])]
        inline = el.get("style")
        if inline:
            out.append(_parse_declarations(inline))
        return out

    def hides(self, el) -> bool:
        """Whether a rule of the stylesheets keeps ``el`` from being shown."""
        tag = el.tag
        if not self._hides or not isinstance(tag, str):
            return False
        state = 0
        for mask, value in self._changes(el, tag):
            state = state & ~mask | value
        if not state & (_NO_DISPLAY | _INVISIBLE):
            return False
        classes = (el.get("class") or "").split()
        return not any(t in ("", tag) and c.issubset(classes) for t, c in self._shown)

    def style_of(self, el, inherited: int) -> int:
        """``el``'s own style, given its parent's."""
        tag = el.tag
        if not isinstance(tag, str):
            return inherited
        style = inherited | _TAG_STYLES.get(tag, 0)
        for mask, value in self._changes(el, tag):
            style = style & ~mask | value
        return style & (ITALIC | BOLD)

    def inherited_by(self, el) -> int:
        """The style ``el`` gets from its ancestors."""
        style = 0
        for ancestor in reversed(list(el.iterancestors())):
            style = self.style_of(ancestor, style)
        return style


def respace(raw: str, styles: bytes | None, text: str) -> bytes | None:
    """``raw``'s styles for ``text``, which is ``raw`` with nothing but its
    whitespace changed. A space has the style both its neighbours have."""
    if styles is None or not any(styles):
        return None
    kept = iter([s for c, s in zip(raw, styles) if not c.isspace()])
    out = bytearray(len(text))
    gap: int | None = None
    before = 0
    for i, c in enumerate(text):
        if c.isspace():
            gap = i if gap is None else gap
            continue
        style = next(kept, 0)
        if gap is not None:
            out[gap:i] = bytes([before & style]) * (i - gap)
            gap = None
        out[i] = before = style
    return bytes(out)


def ranges(styles: bytes | None) -> list[tuple[int, int, str]]:
    """``(start, end, "italic" | "bold")``, in text order."""
    out: list[tuple[int, int, str]] = []
    if styles is None:
        return out
    for bit, name in _NAMES:
        start = None
        for i, s in enumerate(styles):
            if s & bit and start is None:
                start = i
            elif not s & bit and start is not None:
                out.append((start, i, name))
                start = None
        if start is not None:
            out.append((start, len(styles), name))
    return sorted(out)
