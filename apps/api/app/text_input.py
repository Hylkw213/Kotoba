"""Text people name things with, as it may come in (#270).

A name holding a control character (NUL, ESC, ...) was saved and then shown
blank, or as nothing at all: a collection chip with no name. `PlainText`
turns such a string away with a 422 when the body is read, like
`json_body` does for a lone surrogate. Tab, newline and carriage return are
let through: a note has lines, and a pasted title may carry one.
`without_control` is for text that can't be refused, such as a header.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator

# C0 (but tab, newline, carriage return), DEL and C1.
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

MESSAGE = "must not hold control characters"


def has_control(text: str) -> bool:
    return _CONTROL.search(text) is not None


def without_control(text: str) -> str:
    return _CONTROL.sub("", text)


def _check(text: str) -> str:
    if has_control(text):
        raise ValueError(MESSAGE)
    return text


PlainText = Annotated[str, AfterValidator(_check)]
