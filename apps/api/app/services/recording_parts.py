"""What the rest of the app has to know of a recording (an audiobook read by a
person, `services/recordings`): its parts are audio like any other, but nothing
can make them when they are missing, and some parts of a book aren't read."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

# The voice engine a recording's parts are saved under. There is no such
# engine: nothing in `engines.yaml`, and nothing to start.
ENGINE_ID = "recording"
# In the book's folder: the audio files as they were added, what was heard in
# them, and which part has which stretch.
FOLDER = "recording"
PLACED = "placed.json"
COVER = "recording/cover.jpg"


def unread_parts(doc_dir: Path) -> dict[str, Any]:
    """Part -> its text hash, for the parts the reader left out. A part with
    another hash is another part by now: the book was read in again."""
    try:
        return json.loads((doc_dir / FOLDER / PLACED).read_text(encoding="utf-8"))["unread"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def text_mark(text: str) -> str:
    """Says whether a part still has the same text. Its `text_hash` also
    changes with how its words are pronounced, and a recording doesn't."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def still_fits(sidecar: dict[str, Any], chunk: dict[str, Any]) -> bool:
    """Whether this is a recording of just this part's text."""
    meta = sidecar.get("meta")
    return (
        sidecar.get("engine_id") == ENGINE_ID and isinstance(meta, dict)
        and meta.get("text") == text_mark(chunk.get("text") or "")
    )
