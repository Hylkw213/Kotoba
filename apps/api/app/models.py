"""API-facing Pydantic models (the `documents`/`jobs` wire schema).

These mirror the SQLite `documents`/`jobs` tables (see `app/schema.sql`) and
the plan's Data model section. `textpipe.types` already defines
`DocumentText`/`Chunk`/etc. for `text.json`/`chunks.json` — those are
served as-is (see `routers/documents.py`), not re-modeled here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

DocumentStatus = Literal["uploaded", "extracting", "ready", "failed"]
JobStatus = Literal["pending", "running", "done", "failed"]
JobKind = Literal["extract", "export"]
ChunkAudioStatus = Literal["pending", "synthesizing", "ready", "failed", "degraded"]


class Document(BaseModel):
    id: str
    title: str
    filename: str
    page_count: int | None = None
    status: DocumentStatus
    error: str | None = None
    created_at: str
    engine_id: str | None = None
    voice_id: str | None = None
    speed: float = 1.0
    skip_captions: bool = False
    skip_footnotes: bool = False
    skip_tables: bool = False
    position_sentence_id: str | None = None
    position_offset_s: float = 0.0
    total_words: int | None = None


class DocumentSettingsUpdate(BaseModel):
    engine_id: str | None = None
    voice_id: str | None = None
    speed: float | None = None
    skip_captions: bool | None = None
    skip_footnotes: bool | None = None
    skip_tables: bool | None = None


class PositionUpdate(BaseModel):
    position_sentence_id: str | None = None
    position_offset_s: float = 0.0


class Job(BaseModel):
    id: str
    doc_id: str
    kind: JobKind
    status: JobStatus
    progress: float = 0.0
    message: str | None = None
    result_path: str | None = None
    created_at: str
    finished_at: str | None = None


class ChunkReadiness(BaseModel):
    chunk_id: str
    status: ChunkAudioStatus = "pending"


class ChunksResponse(BaseModel):
    """`chunks.json` contents plus a readiness map for the doc's active
    (engine, voice, speed). Empty/all-pending until M3 wires up synthesis.
    """

    chunks: list[dict]
    readiness: dict[str, ChunkAudioStatus]
