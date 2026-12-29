"""The user's own order of a list they may see only part of."""

from __future__ import annotations

from collections.abc import Sequence


def reordered(current: Sequence[str], wanted: Sequence[str]) -> list[str]:
    """`current` with the ids in `wanted` in that order, in the places those
    ids had; every other id stays where it is. Unknown ids are left out."""
    known = set(current)
    moved = [i for i in dict.fromkeys(wanted) if i in known]
    places, order = set(moved), iter(moved)
    return [next(order) if i in places else i for i in current]
