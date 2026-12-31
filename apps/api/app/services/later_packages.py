"""What isn't there yet while Kotoba is still downloading it (ADR 58).

After an install, or an update that needs other Python packages, the desktop
app opens the window with the few packages that opening books takes. The voice,
the sentence model and the language tools are downloaded behind it, and the
desktop says when they are there (`PUT /api/setup`). It sets, for a start like
that:

- `KOTOBA_SETUP_PENDING=1`;
- `KOTOBA_LATER_PACKAGES`: the folder the other packages will be in. From the
  same lock file, so they fit the ones that run already. Not set when only the
  models are missing. In the environment and not in the request: a script in
  the page must not be able to say where code comes from.

Until then:

- voices are "loading", and who asks for one waits (`engines.py`);
- a book that is read in gets its sentences from simple rules instead of the
  model, and is read in again afterwards (`quick_sentences.py`);
- what needs a package that isn't there answers 503 (`main.py`).
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
from collections.abc import Callable

SENTENCES_ENV = "TEXTPIPE_SENTENCE_BACKEND"


class _State:
    def __init__(self) -> None:
        self.pending = False
        self.listeners: list[Callable[[], None]] = []


_state = _State()


def begin() -> None:
    """At the start of the api."""
    _state.listeners.clear()
    _state.pending = os.environ.get("KOTOBA_SETUP_PENDING") == "1"
    if _state.pending:
        os.environ[SENTENCES_ENV] = "punkt"  # the processes that read books inherit it


def pending() -> bool:
    return _state.pending


def when_there(listener: Callable[[], None]) -> None:
    """Calls it once everything is there; at once if it is already."""
    if _state.pending:
        _state.listeners.append(listener)
    else:
        listener()


async def wait() -> None:
    there = asyncio.Event()
    when_there(there.set)
    await there.wait()


def arrived() -> None:
    """Everything is there. Processes started from now on get it too: they
    take over this one's `sys.path` and environment."""
    if not _state.pending:
        return
    folder = os.environ.get("KOTOBA_LATER_PACKAGES")
    if folder and folder not in sys.path:
        sys.path.append(folder)  # last: what runs already stays what it is
    importlib.invalidate_caches()
    os.environ.pop(SENTENCES_ENV, None)
    _state.pending = False
    listeners, _state.listeners = _state.listeners, []
    for listener in listeners:
        listener()
