"""KOReader-compatible position and bookmark export/import.

KOReader is a document reader app with its own metadata format for bookmarks
and position tracking. This module handles converting between the app's
internal position format (position_sentence_id + position_offset_s) and
KOReader's bookmark format.

Design note — position representation:

The app tracks position via:
  - position_sentence_id: a sentence ID like "b1:s0" (block:sentence)
  - position_offset_s: offset in seconds within that sentence's audio

KOReader's format uses:
  - chapter/section: document structure reference
  - page/percentage: position within the document (for print books)
  - For audiobooks: we adapt this to store chapter_id, audio time, and notes

We use JSON for the export/import format (KOReader supports both Lua and JSON),
which is more natural for our Python/JSON-based architecture while maintaining
compatibility with KOReader's metadata ecosystem.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, asdict
from typing import Any

import aiosqlite


@dataclass
class KOReaderBookmark:
    """A single KOReader bookmark entry adapted for audiobooks."""

    # Structure reference
    chapter_id: str
    chapter_title: str
    # Audio position
    audio_time_s: float  # Absolute time within the document in seconds
    sentence_id: str  # The sentence_id this position refers to
    # Metadata
    text_preview: str  # A few words of context
    timestamp: int  # Unix timestamp when bookmark was created
    notes: str | None = None


@dataclass
class KOReaderMetadata:
    """KOReader metadata export containing position and bookmarks."""

    document_title: str
    document_id: str
    format: str  # "audiobook"
    # Current position
    current_position: KOReaderBookmark | None = None
    # Historical bookmarks
    bookmarks: list[KOReaderBookmark] | None = None


async def _get_chapters(db: aiosqlite.Connection, doc_id: str) -> dict[str, dict[str, Any]]:
    """Load chapter data from text.json to map chapter_id <-> chapter info."""
    from app.config import get_docs_dir

    text_path = get_docs_dir() / doc_id / "text.json"
    if not text_path.exists():
        return {}
    try:
        text_data = json.loads(text_path.read_text(encoding="utf-8"))
        return {ch["id"]: ch for ch in text_data.get("chapters", [])}
    except (json.JSONDecodeError, KeyError):
        return {}


async def _get_chunks(db: aiosqlite.Connection, doc_id: str) -> list[dict[str, Any]]:
    """Load chunks data from chunks.json to map sentence_id <-> chunk info."""
    from app.config import get_docs_dir

    chunks_path = get_docs_dir() / doc_id / "chunks.json"
    if not chunks_path.exists():
        return []
    try:
        chunks_data = json.loads(chunks_path.read_text(encoding="utf-8"))
        # chunks.json is either a list directly or an object with "chunks" key
        if isinstance(chunks_data, list):
            return chunks_data
        elif isinstance(chunks_data, dict):
            return chunks_data.get("chunks", [])
        return []
    except (json.JSONDecodeError, KeyError, TypeError):
        return []


async def _compute_cumulative_audio_time(
    chunks: list[dict[str, Any]], up_to_sentence_id: str | None = None
) -> float:
    """Compute cumulative audio time up to a given sentence_id.

    This estimates audio duration by sentence count. The real audio timing
    is computed during synthesis/export, but for bookmark position tracking
    we use this heuristic. In a real implementation, we'd store actual
    audio timings in a metadata file after synthesis.
    """
    total_s = 0.0
    for chunk in chunks:
        if not chunk.get("sentence_ids"):
            continue
        # Heuristic: ~2-3 seconds per sentence on average
        total_s += len(chunk.get("sentence_ids", [])) * 2.5
        if up_to_sentence_id and up_to_sentence_id in chunk.get("sentence_ids", []):
            return total_s
    return total_s


async def export_position_as_koreader(
    *,
    db: aiosqlite.Connection,
    doc_id: str,
    doc_title: str,
    position_sentence_id: str | None,
    position_offset_s: float = 0.0,
) -> KOReaderMetadata:
    """Convert internal position format to KOReader bookmark format.

    Args:
        db: Database connection
        doc_id: Document ID
        doc_title: Document title
        position_sentence_id: Current position (sentence ID like "b1:s0")
        position_offset_s: Offset within the sentence in seconds

    Returns:
        KOReaderMetadata containing the exported position
    """
    chapters = await _get_chapters(db, doc_id)
    chunks = await _get_chunks(db, doc_id)

    current_position = None
    if position_sentence_id and chunks:
        # Find the chapter and sentence info
        chapter_id = None
        chapter_title = "Unknown"
        text_preview = ""

        for chunk in chunks:
            if position_sentence_id in chunk.get("sentence_ids", []):
                chapter_id = chunk.get("chapter_id")
                text_preview = chunk.get("text", "")[:100]
                break

        if chapter_id and chapter_id in chapters:
            chapter_title = chapters[chapter_id].get("title", "Unknown")

        # Compute cumulative audio time
        audio_time_s = await _compute_cumulative_audio_time(chunks, position_sentence_id)
        audio_time_s += position_offset_s

        current_position = KOReaderBookmark(
            chapter_id=chapter_id or "",
            chapter_title=chapter_title,
            audio_time_s=audio_time_s,
            sentence_id=position_sentence_id,
            text_preview=text_preview,
            timestamp=int(time.time()),
            notes=None,
        )

    return KOReaderMetadata(
        document_title=doc_title,
        document_id=doc_id,
        format="audiobook",
        current_position=current_position,
        bookmarks=None,
    )


async def import_koreader_position(
    *,
    db: aiosqlite.Connection,
    doc_id: str,
    koreader_data: dict[str, Any],
) -> tuple[str | None, float]:
    """Convert KOReader bookmark format back to internal position format.

    Args:
        db: Database connection
        doc_id: Document ID
        koreader_data: KOReader metadata dict (typically from exported JSON)

    Returns:
        Tuple of (position_sentence_id, position_offset_s) or (None, 0.0) if invalid
    """
    chunks = await _get_chunks(db, doc_id)

    if not koreader_data or not chunks:
        return None, 0.0

    # Extract current_position from the metadata
    current_pos = koreader_data.get("current_position")
    if not current_pos:
        return None, 0.0

    sentence_id = current_pos.get("sentence_id")
    audio_time_s = current_pos.get("audio_time_s", 0.0)

    # Validate that the sentence_id exists in our chunks
    for chunk in chunks:
        if sentence_id in chunk.get("sentence_ids", []):
            # Found the sentence; return its ID and the offset within it
            return sentence_id, 0.0

    # Fallback: if sentence_id doesn't exist, try to find a close match
    # by looking for the nearest chapter and returning the first sentence
    chapter_id = current_pos.get("chapter_id")
    if chapter_id:
        for chunk in chunks:
            if chunk.get("chapter_id") == chapter_id:
                sentence_ids = chunk.get("sentence_ids", [])
                if sentence_ids:
                    return sentence_ids[0], 0.0

    return None, 0.0


def to_json(metadata: KOReaderMetadata) -> str:
    """Convert KOReaderMetadata to JSON string."""

    def serialize(obj: Any) -> Any:
        if isinstance(obj, KOReaderBookmark):
            return asdict(obj)
        elif isinstance(obj, KOReaderMetadata):
            data = {
                "document_title": obj.document_title,
                "document_id": obj.document_id,
                "format": obj.format,
                "current_position": (
                    asdict(obj.current_position) if obj.current_position else None
                ),
                "bookmarks": [asdict(b) for b in obj.bookmarks] if obj.bookmarks else None,
            }
            return data
        return obj

    return json.dumps(serialize(metadata), indent=2)


def from_json(json_str: str) -> KOReaderMetadata | None:
    """Parse JSON string to KOReaderMetadata."""
    try:
        data = json.loads(json_str)

        current_pos = None
        if data.get("current_position"):
            cp = data["current_position"]
            current_pos = KOReaderBookmark(
                chapter_id=cp.get("chapter_id", ""),
                chapter_title=cp.get("chapter_title", ""),
                audio_time_s=cp.get("audio_time_s", 0.0),
                sentence_id=cp.get("sentence_id", ""),
                text_preview=cp.get("text_preview", ""),
                timestamp=cp.get("timestamp", 0),
                notes=cp.get("notes"),
            )

        bookmarks = None
        if data.get("bookmarks"):
            bookmarks = []
            for b in data["bookmarks"]:
                bookmarks.append(
                    KOReaderBookmark(
                        chapter_id=b.get("chapter_id", ""),
                        chapter_title=b.get("chapter_title", ""),
                        audio_time_s=b.get("audio_time_s", 0.0),
                        sentence_id=b.get("sentence_id", ""),
                        text_preview=b.get("text_preview", ""),
                        timestamp=b.get("timestamp", 0),
                        notes=b.get("notes"),
                    )
                )

        return KOReaderMetadata(
            document_title=data.get("document_title", ""),
            document_id=data.get("document_id", ""),
            format=data.get("format", "audiobook"),
            current_position=current_pos,
            bookmarks=bookmarks,
        )
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
