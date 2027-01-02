"""What the rest of the app has to know of a recording (an audiobook read by a
person, `services/recordings`): its parts are audio like any other, but nothing
can make them when they are missing, and some parts of a book aren't read."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from app.atomic_write import write_atomic

# The voice engine a recording's parts are saved under. There is no such
# engine: nothing in `engines.yaml`, and nothing to start.
ENGINE_ID = "recording"
# In the book's folder: the audio files as they were added, what was heard in
# them, and which part has which stretch.
FOLDER = "recording"
PLACED = "placed.json"
COVER = "recording/cover.jpg"
BEFORE = "before.json"  # the voice the book had before the recording's


def remember_voice(doc_dir: Path, voice: tuple[str | None, str | None]) -> None:
    """`voice` is about to make way for the recording: it comes back when
    the recording goes."""
    if all(voice) and voice[0] != ENGINE_ID and (doc_dir / FOLDER).is_dir():
        write_atomic(doc_dir / FOLDER / BEFORE, json.dumps(voice))


def voice_before(doc_dir: Path) -> tuple[str, str] | None:
    try:
        engine, voice = json.loads((doc_dir / FOLDER / BEFORE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return (engine, voice) if isinstance(engine, str) and isinstance(voice, str) else None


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
