"""API-facing Pydantic models (the `documents`/`jobs` wire schema).

These mirror the SQLite `documents`/`jobs` tables (see `app/schema.sql`) and
the plan's Data model section. `textpipe.types` already defines
`DocumentText`/`Chunk`/etc. for `text.json`/`chunks.json` — those are
served as-is (see `routers/documents.py`), not re-modeled here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DocumentStatus = Literal["uploaded", "extracting", "ready", "failed"]
JobStatus = Literal["pending", "running", "done", "failed", "cancelled"]
JobKind = Literal["extract", "export"]
ChunkAudioStatus = Literal["pending", "synthesizing", "ready", "failed", "degraded"]
DocumentFormat = Literal["pdf", "epub"]
# "Free the GPU" / GPU-sharing mode (see `app/services/engines.py::
# EngineManager.set_gpu_mode` and `app/services/scheduler.py`'s gpu_mode
# branches in `_next_job`):
#   full   - today's behavior: unbounded background prefetch for every
#            open document, engines unload only per `ENGINE_IDLE_UNLOAD_S`.
#   shared - background prefetch capped to a couple of chunks ahead for
#            only the actively-playing document; engines (Kokoro included)
#            self-unload after a short idle window.
#   paused - no synthesis at all; every loaded engine is unloaded
#            immediately. Already-cached audio still plays.
GpuMode = Literal["full", "shared", "paused"]


class Document(BaseModel):
    id: str
    title: str
    filename: str
    # Derived from `filename`'s extension (see `routers/documents.py::
    # _format_from_filename`) rather than a DB column -- cheap to derive,
    # and it's exactly what decided which `source.<ext>` was written at
    # upload time. `page_count` is pages for pdf, spine-document count
    # ("sections") for epub -- the web layer picks the label.
    format: DocumentFormat = "pdf"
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
    # Copyright page / bylines-affiliations / dedication ("metadata" blocks
    # -- see textpipe's `BoxKind`) -- skipped by default for new documents,
    # unlike the other skip_* toggles (see schema.sql).
    skip_front_matter: bool = True
    position_sentence_id: str | None = None
    position_offset_s: float = 0.0
    total_words: int | None = None
    # The imported file's path relative to the library folder root, set
    # only for documents auto-imported from the configured library folder
    # (see app/services/library_sync.py -- via `POST /api/library/sync` or
    # the startup sync in app/main.py's lifespan), NULL/None for every
    # plain upload. The frontend uses this to split the sidebar's
    # "Documents" (NULL) and "Library" (non-NULL) tabs (see App.tsx).
    library_book_id: str | None = None
    # True = the scheduler synthesizes the whole document in the background
    # (a library card's "Generate" / the Library tab's "Generate all").
    # False (default) = audio is only synthesized while the document is
    # actually playing. See scheduler.py::_docs_for_engine.
    background_synthesis: bool = False
    # Whether `GET /api/docs/{id}/cover` has an image to serve. Derived at
    # read time from `doc_dir.glob("cover.*")` (see `routers/documents.py::
    # _row_to_document`), the same way `format` is derived from `filename`
    # -- no DB column/migration needed, since this is purely a filesystem
    # fact (see `app/services/extraction.py`'s cover-generation code).
    has_cover: bool = False
    # 0..1 fraction of the document's text the saved reading position is
    # at (see app/services/reading_progress.py); None until a position has
    # been written for this doc. The library grid's "N% read" bar.
    reading_progress: float | None = None
    # Explicit "mark as finished" toggle (library card's hamburger menu) --
    # independent of reading_progress/position_sentence_id, see schema.sql.
    finished: bool = False
    # Recycle-bin timestamp: None = active, otherwise when `DELETE
    # /api/docs/{id}` soft-deleted this document (see schema.sql's
    # comment on the column and app/services/trash.py). Only ever
    # non-None on a row returned by `GET /api/docs/trash` -- every other
    # document-fetching endpoint filters deleted rows out.
    deleted_at: str | None = None


class DocumentSettingsUpdate(BaseModel):
    engine_id: str | None = None
    voice_id: str | None = None
    background_synthesis: bool | None = None
    # UI's own range is 0.8-3.0; server allows a bit wider (0.5-3.0) and
    # rejects anything outside it with a 422 rather than silently clamping
    # (see routers/documents.py::update_settings, which rounds to 1 decimal).
    speed: float | None = Field(default=None, ge=0.5, le=3.0)
    skip_captions: bool | None = None
    skip_footnotes: bool | None = None
    skip_tables: bool | None = None
    skip_front_matter: bool | None = None
    finished: bool | None = None


class Settings(BaseModel):
    """App-level defaults applied to newly uploaded documents (see
    `routers/documents.py::upload_document`) -- mirrors the singleton
    `settings` table (id=1, see `schema.sql`). Existing documents keep
    their own settings regardless of later changes here."""

    default_engine_id: str = "kokoro"
    default_voice_id: str = "af_heart"
    default_speed: float = 1.0
    default_skip_captions: bool = False
    default_skip_footnotes: bool = False
    default_skip_tables: bool = False
    default_skip_front_matter: bool = True
    # NOT a per-document default like the fields above -- a live, global
    # switch (see the GpuMode docstring above) that takes effect
    # immediately on write, independent of any document's own settings.
    gpu_mode: GpuMode = "full"
    # VRAM (MB) the governor always keeps free for the desktop compositor /
    # games / anything else on the card -- see `app/services/vram.py` and
    # `EngineManager`'s governor docstring. Live like `gpu_mode`: applied to
    # `app.state.engines` immediately on write (`routers/settings.py`), not
    # just persisted for later. Default mirrors `GPU_VRAM_RESERVE_MB`'s own
    # default (see `config.get_gpu_vram_reserve_mb_default`).
    vram_reserve_mb: int = Field(default=4096, ge=0, le=24000)
    # The actual, specific absolute host path to the folder to scan for
    # PDF/EPUB files -- must resolve to a subpath of (or exactly) the
    # host's home directory, which is bind-mounted into the api container
    # automatically (see config.get_host_home_dir, docker-compose.yml).
    # None means "not configured yet" -- see SettingsUpdate.library_folder_path
    # below for the clear-vs-leave-unchanged write semantics.
    library_folder_path: str | None = None


class SettingsUpdate(BaseModel):
    default_engine_id: str | None = None
    default_voice_id: str | None = None
    # Same range/rounding contract as DocumentSettingsUpdate.speed above.
    default_speed: float | None = Field(default=None, ge=0.5, le=3.0)
    default_skip_captions: bool | None = None
    default_skip_footnotes: bool | None = None
    default_skip_tables: bool | None = None
    default_skip_front_matter: bool | None = None
    gpu_mode: GpuMode | None = None
    vram_reserve_mb: int | None = Field(default=None, ge=0, le=24000)
    # Unlike every other field on this model, `None`/absent does NOT mean
    # "leave unchanged" here -- it does for every field above, but a
    # nullable field needs some way for the client to explicitly clear it
    # back to "not configured", and `None` is already taken. So: an empty
    # string `""` clears `library_folder_path` to NULL; `None`/absent
    # leaves it unchanged; any other non-empty string is validated (must
    # resolve under the host's home directory -- see
    # app/services/library_scan.py::resolve_library_path) and, if valid,
    # stored verbatim. See routers/settings.py::update_settings for the
    # write.
    library_folder_path: str | None = None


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
