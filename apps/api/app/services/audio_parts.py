"""One part's files on disk: its `.opus` and the sidecar JSON beside it, what is
in them and how they are read together. Where they are and what is made of
them: `audio_store`."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, NamedTuple

SIDECAR_VERSION = 2
_WORD_KEYS = frozenset(("char_start", "char_end", "s", "e", "w"))


def _packable_word(w: Any) -> bool:
    return (
        isinstance(w, dict) and w.keys() == _WORD_KEYS
        and isinstance(w["s"], (int, float)) and isinstance(w["e"], (int, float))
    )


def pack_sidecar(sidecar: dict[str, Any]) -> str:
    """The on-disk text of `sidecar` (expanded shape): words as
    `[char_start, char_end, s_ms, e_ms, w]`, times in whole milliseconds,
    no whitespace. A word list of any other shape is kept as it is."""
    out = dict(sidecar)
    words = out.get("words")
    if isinstance(words, list) and all(_packable_word(w) for w in words):
        out["words"] = [
            [w["char_start"], w["char_end"], round(w["s"] * 1000), round(w["e"] * 1000), w["w"]] for w in words
        ]
        out["v"] = SIDECAR_VERSION
    else:
        out.pop("v", None)
    if isinstance(out.get("duration_s"), float):
        out["duration_s"] = round(out["duration_s"], 4)
    meta = out.get("meta")
    if isinstance(meta, dict) and isinstance(meta.get("gen_time_s"), float):
        out["meta"] = {**meta, "gen_time_s": round(meta["gen_time_s"], 3)}
    return json.dumps(out, separators=(",", ":"), ensure_ascii=False)


def unpack_sidecar(data: dict[str, Any]) -> dict[str, Any]:
    """The expanded shape (words as `{char_start, char_end, s, e, w}`) of a
    parsed sidecar in either on-disk format."""
    if data.get("v") != SIDECAR_VERSION:
        return data
    out = {k: v for k, v in data.items() if k != "v"}
    out["words"] = [
        {"char_start": cs, "char_end": ce, "s": s / 1000, "e": e / 1000, "w": w}
        for cs, ce, s, e, w in data.get("words") or []
    ]
    return out


def load_sidecar(jpath: Path) -> dict[str, Any]:
    """`jpath` read and expanded. Raises OSError / ValueError."""
    return unpack_sidecar(json.loads(jpath.read_text(encoding="utf-8")))


# Taken by everything that deletes chunk audio (`remove_tree`, `_remove_pair`),
# by `audio_rematch.install` while it renames a re-extracted book's audio,
# and, per file, by `compact_sidecars_sync` around its check-then-rename. A
# rename onto a sidecar path that a delete running at the same moment had
# just unlinked puts the file back: the book is left with word-timing files
# and no audio, and the rmtree can't remove the now non-empty directory
# (`delete_doc_dir` raises). Each holder keeps it briefly: one file, or one
# tree's rmtree.
AUDIO_DELETE_LOCK = threading.Lock()


class Part(NamedTuple):
    opus: bytes
    sidecar: dict[str, Any]
    stat: os.stat_result  # of the `.opus`


def read_part(opath: Path) -> Part:
    """A part's audio and its sidecar, which belong together: the part can get
    another voice's between two separate reads (#161). The sidecar is empty
    when there is none that can be read. Blocking."""
    with AUDIO_DELETE_LOCK, opath.open("rb") as f:
        try:
            sidecar = load_sidecar(opath.with_suffix(".json"))
        except (OSError, ValueError, TypeError, AttributeError):
            sidecar = {}
        return Part(f.read(), sidecar if isinstance(sidecar, dict) else {}, os.fstat(f.fileno()))
