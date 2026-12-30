"""Which books still wait for the check of how their text is spoken, after an
update changed that (`startup_repairs`).

That check runs while the app is in use (ADR 56), so a book can be asked for
before its turn. Reading it aloud goes on: a part with the old text is made
again later. Who makes something of the whole book that stays waits with
`checked`, which also gives the book the next turn. In a module of its own,
because who waits and who checks can't import each other.

A check can fail, for one book or all of them. Then nobody waits any more: it
can fail every time. But that such a book is complete isn't sure (`unsure`), so
it isn't called prepared, and keeps the audio that would have been deleted.

In memory on purpose: every start checks them again."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from app.services import shutdown


class Round:
    """One check of all books."""

    def __init__(self) -> None:
        self._left: dict[str, Any] | None = None  # None: not known yet which
        self._waiting: dict[str, asyncio.Event] = {}
        self.over = False  # also when it was cut off
        self._unchecked: set[str] = set()
        self._checked_none = False  # it failed before it knew which books there are
        self._read_in: set[str] = set()

    def waits(self, doc_id: str) -> bool:
        return self._left is None or doc_id in self._left

    async def checked(self, doc_id: str) -> None:
        if self.waits(doc_id):
            await self._waiting.setdefault(doc_id, asyncio.Event()).wait()

    def failed(self, doc_id: str) -> None:
        self._unchecked.add(doc_id)

    def read_in(self, doc_id: str) -> None:
        self._unchecked.discard(doc_id)
        self._read_in.add(doc_id)

    def unsure(self, doc_id: str) -> bool:
        return doc_id in self._unchecked or (self._checked_none and doc_id not in self._read_in)

    def in_turn(self, rows: Iterable[Any]) -> Iterator[Any]:
        """`rows` in their order, but those someone waits for first. A book is
        done when the next one is asked for."""
        self._left = {row["id"]: row for row in rows}
        self._tell()  # not every book needs a check
        while self._left:
            doc_id = next((d for d in self._waiting if d in self._left), None) or next(iter(self._left))
            yield self._left[doc_id]
            del self._left[doc_id]
            self._tell()

    def end(self) -> None:
        """Also when it stopped halfway: nobody waits for ever."""
        self._checked_none = self._left is None
        self._unchecked.update(self._left or ())
        self._left = {}
        self._tell()

    def _tell(self) -> None:
        for doc_id in [d for d in self._waiting if not self.waits(d)]:
            self._waiting.pop(doc_id).set()


_round: Round | None = None
_last: Round | None = None  # also when it is over


@contextmanager
def new_round() -> Iterator[Round]:
    global _round, _last
    mine = _round = _last = Round()
    closing = False
    try:
        yield mine
    except asyncio.CancelledError:
        closing = True
        raise
    finally:
        mine.over = True
        # When Kotoba closes, who waits is stopped too, and nobody must go on
        # with the old text until then: see `_now`.
        if not shutdown.is_shutting_down():
            if _round is mine:
                _round = None
            if not closing:
                mine.end()


def _now() -> Round | None:
    """The check that is busy, or was when Kotoba began to close."""
    global _round
    if _round is not None and _round.over and not shutdown.is_shutting_down():
        _round = None  # Kotoba started again in this process (the tests)
    return _round


def waits(doc_id: str) -> bool:
    return (now := _now()) is not None and now.waits(doc_id)


async def checked(doc_id: str) -> None:
    """Returns once `doc_id` is checked, or when nothing checks it."""
    if (now := _now()) is not None:
        await now.checked(doc_id)


def unsure(doc_id: str) -> bool:
    """Whether its check failed, so that parts of it can still have the old text."""
    return _last is not None and _last.unsure(doc_id)


def read_in(doc_id: str) -> None:
    """It was read (again) by this version, so it has today's text."""
    if _last is not None:
        _last.read_in(doc_id)
