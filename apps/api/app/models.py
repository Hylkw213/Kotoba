"""API-facing Pydantic models (the `documents`/`jobs` wire schema).

These mirror the SQLite `documents`/`jobs` tables (see `app/schema.sql`) and
the plan's Data model section. `textpipe.types` already defines
`DocumentText`/`Chunk`/etc. for `text.json`/`chunks.json` — those are
served as-is (see `routers/documents.py`), not re-modeled here.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from app.text_input import PlainText

DocumentStatus = Literal["uploaded", "extracting", "ready", "failed"]
JobStatus = Literal["pending", "running", "done", "failed", "cancelled"]
JobKind = Literal["extract", "export"]
ChunkAudioStatus = Literal["pending", "synthesizing", "ready", "failed", "degraded"]
DocumentFormat = Literal["pdf", "epub", "mobi", "txt", "md", "docx"]
AudioMode = Literal["stream", "save", "full"]

# A voice id ends up as a folder name under data/docs/<doc>/audio/
# (audio_store.chunk_audio_dir), so it must look like a real voice or blend
# id (kokoro: `af_heart`, `af_blend_1a2b3c4d`): never a path separator or
# "..". Checked wherever one comes in: query params (routers/audio.py) and
# request bodies (`VoiceId` below).
VOICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}$")


def is_valid_voice_id(v: str) -> bool:
    return bool(VOICE_ID_RE.match(v)) and ".." not in v


def _check_voice_id(v: str) -> str:
    if not is_valid_voice_id(v):
        raise ValueError("invalid voice id")
    return v


VoiceId = Annotated[str, AfterValidator(_check_voice_id)]
# Allowed skip button intervals (seconds); anything else 422s.
SkipInterval = Literal[10, 15, 30, 45, 60]
OpusBitrate = Literal[16, 24, 32, 48]


class Document(BaseModel):
    id: str
    title: str
    filename: str
    # Derived from `filename`'s extension (see `services/documents.py::
    # _format_from_filename`) rather than a DB column -- cheap to derive,
    # and it's exactly what decided which `source.<ext>` was written at
    # upload time. `page_count` is pages for pdf, spine-document count
    # ("sections") for the other formats -- the web layer picks the label.
    format: DocumentFormat = "pdf"
    page_count: int | None = None
    status: DocumentStatus
    error: str | None = None
    created_at: str
    engine_id: str | None = None
    voice_id: str | None = None
    # The voice (of engine "recording") of the person who reads this book, also
    # while another one is chosen; null until it can be used.
    recording_voice_id: str | None = None
    # Its text is still being made from its audiobook: it gets longer.
    text_growing: bool = False
    speed: float = 1.0
    skip_captions: bool = False
    skip_footnotes: bool = False
    skip_tables: bool = False
    # Copyright page / bylines-affiliations / dedication ("metadata" blocks
    # -- see textpipe's `BoxKind`) -- skipped by default for new documents,
    # unlike the other skip_* toggles (see schema.sql).
    skip_front_matter: bool = True
    skip_references: bool = True
    position_sentence_id: str | None = None
    position_offset_s: float = 0.0
    # EFFECTIVE start of the book: the detected first-chapter start when the
    # global `start_at_body` setting is on, else None (start at the top).
    start_sentence_id: str | None = None
    start_chapter_id: str | None = None
    # When the position was last written (ISO, UTC; None = never). The
    # phone companion compares it with its own saved position's time.
    last_active_at: str | None = None
    total_words: int | None = None
    # The book's EFFECTIVE language ("en", "es", "pt-BR"...): the one chosen
    # in "Edit details" (`language_override`, None = automatic), else the one
    # detected at extraction. None = unknown. See services/doc_language.py.
    language: str | None = None
    detected_language: str | None = None
    language_override: str | None = None
    # The user learns its language with this book (off until turned on).
    learning: bool = False
    # The file's text is a bad scan: words cut in two or missing.
    text_damaged: bool = False
    # The imported file's path relative to the library folder root, set
    # only for documents auto-imported from the configured library folder
    # (see app/services/library_sync.py -- via `POST /api/library/sync` or
    # the startup sync in app/startup.py's lifespan), NULL/None for every
    # plain upload. The frontend uses this to split the sidebar's
    # "Documents" (NULL) and "Library" (non-NULL) tabs (see App.tsx).
    library_book_id: str | None = None
    # True = the scheduler synthesizes the whole document in the background
    # (a library card's "Generate" / the Library tab's "Generate all").
    # False (default) = audio is only synthesized while the document is
    # actually playing. See scheduler/queue_selection.py::QueueSelector.docs_for_engine.
    background_synthesis: bool = False
    # Whether `GET /api/docs/{id}/cover` has an image to serve. Derived at
    # read time from `doc_dir.glob("cover.*")` (see `services/documents.py::
    # row_to_document`), the same way `format` is derived from `filename`
    # -- no DB column/migration needed, since this is purely a filesystem
    # fact (see `app/services/covers.py`).
    has_cover: bool = False
    # The cover file's mtime in integer ms (None without a cover); clients
    # append it as `?v=` to `GET /api/docs/{id}/cover` so the URL is
    # immutable and cacheable forever.
    cover_version: int | None = None
    # `text.json`'s mtime in integer ms (None until there is one): differs
    # once the text was extracted again, so the phone knows its saved copy
    # is an older one.
    text_version: int | None = None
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
    # Opened without adding: discarded (no trash) when not read for a while -- see schema.sql.
    ephemeral: bool = False
    # Live (not deleted) bookmarks/notes of this book (`routers/bookmarks.py`).
    bookmark_count: int = 0
    collection_ids: list[str] = []
    # Effective author / series (a manual "Edit details" override, else the
    # value detected from the file) -- see services/book_details.py. None =
    # unknown; `series_index` is None without a series.
    author: str | None = None
    series: str | None = None
    series_index: float | None = None
    # Per-book audio mode (ADR 0033): stream | save | full. See schema.sql.
    audio_mode: AudioMode = "save"
    # When the book finished preparing from the queue (ISO, UTC); None =
    # never / audio since removed. Read by the Queue page's Completed list;
    # lives on Document (already in the web store) rather than the storage
    # listing, which scans the audio tree on every call.
    prepared_at: str | None = None
    # Set when only the rest of the book was asked for ("From where you
    # are"): the sentence preparing starts at. None = the whole book.
    prepare_from_sentence_id: str | None = None
    # The text can be opened and played: `ready`, or a long book whose first
    # chapters are done while the rest is still `extracting` (early_text.py).
    readable: bool = False
    # Latest extraction progress while `status == "extracting"` -- mirrors
    # the `extract.progress` SSE payload (`{stage, pct}`), persisted so a
    # freshly-loaded library grid shows the current stage immediately
    # rather than waiting for the next SSE tick. `stage` is one of
    # textpipe's pipeline stages (extract|ocr|structure|blocks|chunk) or
    # "starting"; `pct` is 0..100 within that stage, or None when the
    # stage doesn't report fine-grained progress. Both None once
    # extraction finishes, whether it succeeded or failed. See
    # `app/services/extraction.py`.
    extract_stage: str | None = None
    extract_pct: float | None = None


class AudioModeUpdate(BaseModel):
    mode: AudioMode


class DocumentSettingsUpdate(BaseModel):
    engine_id: str | None = None
    voice_id: VoiceId | None = None
    # With a new voice: the part being listened to. Parts before it keep the
    # voice they were made in (services/mixed_voices.py). Left out = the
    # saved position.
    from_chunk_id: str | None = None
    background_synthesis: bool | None = None
    # Range 0.5-3.5 (same as the web/phone UIs); anything outside it is a
    # 422 rather than silently clamped. Quantized to 0.05 by the routers
    # (see routers/documents.py::update_settings).
    speed: float | None = Field(default=None, ge=0.5, le=3.5)
    skip_captions: bool | None = None
    skip_footnotes: bool | None = None
    skip_tables: bool | None = None
    skip_front_matter: bool | None = None
    skip_references: bool | None = None
    finished: bool | None = None
    learning: bool | None = None
    # Only `false` is accepted ("Keep this book") -- a kept document can't
    # be turned back into a listen-only one (400, see update_settings).
    ephemeral: bool | None = None


class DocumentDetailsUpdate(BaseModel):
    """`PATCH /api/docs/{id}/details`: only the fields sent are applied; a
    blank/null author, series or series_index clears it, and a blank/null
    language means automatic."""

    title: PlainText | None = Field(default=None, max_length=500)
    author: PlainText | None = Field(default=None, max_length=500)
    series: PlainText | None = Field(default=None, max_length=500)
    series_index: float | None = Field(default=None, ge=0, le=100000)
    language: str | None = Field(default=None, max_length=35)


class DeletedForGood(BaseModel):
    """`DELETE /api/docs/trash/{id}`."""

    # The book's file in the library folder, when it is still there: the
    # folder can't be reached, isn't set any more, or refuses the delete.
    file_left: str | None = None


class LanguageImpact(BaseModel):
    """`GET /api/docs/{id}/language-impact`: what choosing a language would
    do to the book's audio."""

    # Parts of the book that would be spoken differently, and how many of
    # those already have audio in the book's voice.
    changed_chunks: int
    prepared_chunks: int


class VoiceRef(BaseModel):
    """One voice of one voice model."""

    engine_id: str = Field(min_length=1, max_length=64)
    voice_id: VoiceId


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
    default_skip_references: bool = True
    # VRAM (MB) the governor always keeps free for the desktop compositor /
    # games / anything else on the card -- see `app/services/vram.py` and
    # `EngineManager`'s governor docstring. NOT a per-document default like
    # the fields above -- a live, global switch: applied to
    # `app.state.engines` immediately on write (`routers/settings.py`), not
    # just persisted for later. Default mirrors `GPU_VRAM_RESERVE_MB`'s own
    # default (see `config.get_gpu_vram_reserve_mb_default`).
    vram_reserve_mb: int = Field(default=4096, ge=0, le=24000)
    # The actual, specific absolute host path to the folder to scan for
    # PDF/EPUB/MOBI files -- must resolve to a subpath of (or exactly) the
    # host's home directory, which is bind-mounted into the api container
    # automatically (see config.get_host_home_dir, docker-compose.yml).
    # None means "not configured yet" -- see SettingsUpdate.library_folder_path
    # below for the clear-vs-leave-unchanged write semantics.
    library_folder_path: str | None = None
    # A file opened from the file manager is added, not only opened.
    add_opened_files: bool = False
    # GLOBAL, not per-document: skip photo-credit ("credit") blocks in
    # playback/synthesis/export. Live like `vram_reserve_mb` (see
    # routers/settings.py).
    skip_credits: bool = True
    # GLOBAL: start books at their first chapter instead of the cover /
    # copyright pages (see Document.start_sentence_id).
    start_at_body: bool = True
    # GLOBAL: players jump back a few seconds when playback resumes after a pause.
    auto_rewind: bool = True
    # GLOBAL: skip back / forward button intervals, in seconds (SkipInterval).
    skip_back_s: SkipInterval = 15
    skip_forward_s: SkipInterval = 30
    # GLOBAL: "Pause all downloads". While true the scheduler does no
    # background synthesis for queued books (live playback still gets its
    # lookahead); the queue itself is untouched. Also settable through
    # `PUT /api/generation/paused`.
    downloads_paused: bool = False
    # GLOBAL: "Engines per book", an upper LIMIT on the engine pool (1-24).
    # Queued books are prepared one at a time with every engine on the same
    # book (ADR 36); the pool grows and shrinks on its own with free video
    # memory (services/engine_scaler.py). None (the default; an empty field
    # in Settings) = no limit, capped internally at 24 engines.
    parallel_prepare: int | None = Field(default=None, ge=1, le=24)
    # GLOBAL: Opus bitrate (kbps) NEW audio is encoded at ("Audio quality":
    # 16 smallest / 24 small, the default / 32 balanced / 48 best). Live
    # (audio_store.set_opus_bitrate_kbps); parts already made keep their bitrate.
    opus_bitrate_kbps: OpusBitrate = 24
    # Preferred voice per book language: {engine_id: {"es": "ef_dora"}},
    # keyed by primary language subtag. A new book in a language listed here
    # gets that voice instead of the engine's first one; never asked, set in
    # Settings. The default voice's own language isn't listed: books in it
    # keep the default voice. See app/services/doc_language.py.
    preferred_voices: dict[str, dict[str, str]] = Field(default_factory=dict)
    # Voices marked as favourites, in the order they were added. Kept as
    # engine + voice, whether or not either is installed right now.
    favourite_voices: list[VoiceRef] = Field(default_factory=list)
    # GLOBAL: when a book changes voice, the parts already heard keep theirs
    # (services/mixed_voices.py). Counts from the next voice change on.
    keep_earlier_voices: bool = True
    # Language learning (#325), primary subtags ("es"): the languages the
    # user reads already, and (read only) those of the books in Learning.
    languages_read: list[str] = Field(default_factory=list)
    languages_learning: list[str] = Field(default_factory=list)
    # GLOBAL: books in the library folder are named after their title
    # (services/library_tidy.py). Off unless the user turns it on; then a folder
    # with books in it is still only touched after `POST /api/library/tidy`.
    organize_library: bool = False
    # GLOBAL: books in a collection are in a folder with its name, in the
    # library folder (services/library_folders.py). Off, and agreed to, the same
    # way (`POST /api/library/collection-folders`).
    collection_folders: bool = False
    # GLOBAL: collections, book details and reading settings are also files in
    # the library folder, which count when edited (services/library_files.py).
    library_files: bool = True


class SettingsUpdate(BaseModel):
    default_engine_id: str | None = None
    default_voice_id: VoiceId | None = None
    # Same range/rounding contract as DocumentSettingsUpdate.speed above.
    default_speed: float | None = Field(default=None, ge=0.5, le=3.5)
    default_skip_captions: bool | None = None
    default_skip_footnotes: bool | None = None
    default_skip_tables: bool | None = None
    default_skip_front_matter: bool | None = None
    default_skip_references: bool | None = None
    skip_credits: bool | None = None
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
    add_opened_files: bool | None = None
    start_at_body: bool | None = None
    auto_rewind: bool | None = None
    skip_back_s: SkipInterval | None = None
    skip_forward_s: SkipInterval | None = None
    downloads_paused: bool | None = None
    # Nullable AND clearable: an explicit `null` clears the limit (back to
    # automatic); absent leaves it unchanged (see `model_fields_set` in
    # routers/settings.py::update_settings).
    parallel_prepare: int | None = Field(default=None, ge=1, le=24)
    keep_earlier_voices: bool | None = None
    # Replaces the whole list.
    languages_read: list[str] | None = Field(default=None, max_length=30)
    organize_library: bool | None = None
    collection_folders: bool | None = None
    library_files: bool | None = None
    opus_bitrate_kbps: OpusBitrate | None = None
    # Replaces the whole map (absent/None = unchanged, {} = all automatic).
    preferred_voices: dict[str, dict[str, str]] | None = None
    # Replaces the whole list (absent/None = unchanged, [] = none).
    favourite_voices: list[VoiceRef] | None = Field(default=None, max_length=500)


class PositionUpdate(BaseModel):
    position_sentence_id: str | None = None
    # A NaN made the write fail, an Infinity was saved and read back as null (#262).
    position_offset_s: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    # How long ago this was the place, for one that couldn't be sent then: it
    # is dropped when the book was read on elsewhere since. Left out = now.
    age_s: float | None = Field(default=None, ge=0, le=10 * 365 * 86400, allow_inf_nan=False)
    # The same by the sender's own clock (epoch ms): which of two places from
    # one phone or window is the newer, however long each was on its way.
    at_ms: int | None = Field(default=None, ge=0)
    # Which window sent it, or which start of the phone app (with its device id).
    client: str | None = Field(default=None, max_length=64)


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


class GenerationItem(BaseModel):
    """One document's row in the generation-queue panel (`GET
    /api/generation`, see `app/services/generation.py::queue_state`).
    `total`/`ready`/`failed`/`fraction` are exactly `SynthesisProgress
    Response`'s definitions (`routers/audio.py::get_synthesis_progress`),
    sourced from the very same `audio_store.synthesis_summary` call, so
    the panel's numbers and a library card's progress bar can never
    disagree."""

    doc_id: str
    title: str
    # 0-based place in the queue -- items[i].position == i, ALWAYS, for
    # every entry in `GenerationState.items`. The one exception is
    # `GenerationState.playing_item`, which reuses this same model for a
    # doc that isn't in the queue at all -- see that field's docstring for
    # why `position` there is a meaningless `-1` sentinel rather than a
    # real slot.
    position: int
    # OBSERVED, not guessed: `services/generation.py::queue_state` sets
    # this from `Scheduler.active_doc_ids()` -- ground truth from
    # `Scheduler._reserved` (what the engine loops are ACTUALLY
    # dispatching for right now), not "whatever's at queue position 0" or
    # "whatever's playing". Multiple items can read "generating"
    # simultaneously (different engines each working on their own doc);
    # While `GenerationState.paused` is true only the playing doc can read
    # "generating", when it is read on the CPU (ADR 56). See that
    # method's docstring for the anti-flicker grace window and exactly why
    # the old queue-position/playing guess was wrong (three real bugs).
    # While `GenerationState.downloads_paused` is true a queued item that
    # is not the playing doc always reads "queued" (no new enum value: the
    # panel pairs it with `downloads_paused` to say "paused"), even inside
    # the grace window after its last chunk finished.
    # "failed": the book is still in the queue table (so Retry works) but
    # every part is either ready or failed and at least one failed -- it can
    # never finish on its own. The scheduler gives it no work and the engine
    # pool no demand; it never blocks the next book, and the Queue page shows
    # it in its own "Couldn't finish" section. Not counted in
    # `GenerationState.remaining_total`.
    state: Literal["generating", "queued", "failed"]
    engine_id: str | None
    voice_id: str | None
    # Chunks, at base speed 1.0 (see synthesis_summary's docstring). A book
    # prepared from the reading position on counts only those from there on.
    total: int
    ready: int  # ready + degraded, i.e. "generated"
    failed: int
    fraction: float  # 0..1 -- a doc with no chunks reads 1.0, see get_synthesis_progress
    remaining: int  # total - ready
    # remaining / Scheduler.recent_chunk_rate(); None when that rate is
    # None (too few/stale samples to say anything honest -- see its
    # docstring), never a fabricated number.
    eta_s: float | None
    # Its voice's engine doesn't answer (still starting, or it stopped): the
    # book goes on by itself once it does. Never for a "failed" one.
    waits_for_voice: bool = False


class DiskFull(BaseModel):
    """The disk holding the data folder is full (#243), or the folder can't
    be written to (#244, `kind="not_writable"`): preparing waits, and goes
    on by itself once it can save again. See `services/disk_space.py`."""

    kind: Literal["full", "not_writable"] = "full"

    # What to tell the user, e.g. "The disk is full: free some space for
    # Kotoba to go on preparing audio (12 MB free)."
    message: str
    free_bytes: int | None = None
    # A drive isn't connected, or one of several is full: what to say about
    # each book that waits for it. None: it is about all books.
    away: dict[str, str] | None = None


class StorageLocation(BaseModel):
    """A place audio is kept: see `services/audio_locations.py`."""

    id: str  # "internal" is Kotoba's own folder
    name: str
    path: str
    is_default: bool  # where the audio of a book that has none yet goes
    available: bool  # its drive is connected
    same_drive_as: str | None = None  # an earlier location in the list
    free_bytes: int | None = None
    total_bytes: int | None = None
    books: int = 0


class StorageMove(BaseModel):
    doc_id: str
    title: str
    to: str
    state: Literal["moving", "waiting", "failed"]
    # Only of the one that is moving.
    done_bytes: int = 0
    total_bytes: int = 0
    error: str | None = None


class StorageLocations(BaseModel):
    locations: list[StorageLocation]
    moves: list[StorageMove]


class StorageDrive(BaseModel):
    """A mounted drive audio isn't kept on yet: see `services/drives.py`."""

    path: str
    name: str
    free_bytes: int
    total_bytes: int


class StorageLocationAdd(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class StorageMoveRequest(BaseModel):
    doc_ids: list[str] = Field(default=[], max_length=100_000)
    # Every book on this location too, also those in the Trash.
    all_from: str | None = None
    to: str


class GenerationState(BaseModel):
    """`GET /api/generation`'s payload, and the body of every
    `generation.queue` SSE event (published on the global topic, see
    `app/services/events.py::GLOBAL_TOPIC` and `app/services/
    generation.py`) -- on every queue mutation, and when a queued document
    finishes generating on its own (`services/scheduler/`'s completion
    listener). Built fresh on every read, never cached -- the queue is a
    handful of documents at most."""

    # The queue is held (the graphics card is full: `Scheduler.held`). The book that is
    # listened to may still be read, on the CPU (ADR 56): its item says so.
    paused: bool
    vram_pressure: bool
    # "Pause all downloads" (`settings.downloads_paused`): queued books are
    # not being synthesized in the background; only the playing doc is.
    # Independent of `paused`.
    downloads_paused: bool = False
    # The disk is full (#243): no audio can be saved until there is room.
    # Preparing goes on by itself then; the player and the Queue page say so
    # meanwhile, rather than waiting without a word.
    disk_full: DiskFull | None = None
    # A SINGLE primary doc, for a caller that only looks at one field
    # (kept for backward compat / simple readers -- prefer `items[*].state`
    # plus `playing_item` for the full, honest, possibly-multi-engine
    # picture). Derived in `queue_state`: the playing doc when it's
    # genuinely active right now (playing always outranks the queue, see
    # `Scheduler._doc_rank_key`), else the lowest-position queued item
    # that's active, else None when nothing is being synthesized at all.
    # Like `items[*].state`, this is OBSERVED via `Scheduler.
    # active_doc_ids()`, never guessed from queue position.
    active_doc_id: str | None
    # A doc being listened to right now, whether or not it's also queued --
    # it outranks the queue (see Scheduler._doc_rank_key), so the panel
    # says so explicitly rather than leaving the user to infer it.
    playing_doc_id: str | None
    # The queued book that goes first because it is listened to, wherever it is
    # in the queue. Also for a moment after a pause, unlike `playing_doc_id`.
    listened_doc_id: str | None = None
    # Whether "Prepare now" can put another book first at this moment. Not
    # while a queued book is listened to on the CPU: that one is prepared alone.
    can_prepare_now: bool = True
    items: list[GenerationItem]  # queue order; items[i].position == i
    # The playing-but-UNQUEUED doc's own progress, when the scheduler is
    # actively synthesizing it purely because the user is listening right
    # now (`playing_doc_id in Scheduler.active_doc_ids()`) and it has no
    # `queue_position` of its own. Without this field that doc was
    # entirely invisible to the panel -- occupying the engine while some
    # queued-but-undispatched book falsely showed "generating" instead
    # (see the generation-queue bugfix notes in `services/generation.py::
    # queue_state`). Deliberately a SEPARATE field rather than an entry in
    # `items` -- `items` must stay exactly "the queue"
    # (`items[i].position == i`, always), and this doc isn't queued at
    # all. None whenever there's no playing doc, the playing doc IS
    # queued (it already gets its own `items` entry, marked "generating"
    # there when it's actually active), or the playing doc isn't actually
    # being synthesized right now (vram_pressure and a voice that needs the
    # graphics card, or nothing left to generate for it).
    playing_item: GenerationItem | None = None
    rate_chunks_per_s: float | None
    remaining_total: int
    eta_s: float | None


class TimelineChapter(BaseModel):
    title: str
    start_ms: int
    end_ms: int


class TimelineSegment(BaseModel):
    """One part that has audio in an export: its audio plus the pause after it."""

    chunk_id: str
    # Same id space as `position_sentence_id`: the part's first sentence.
    sentence_id: str
    # Every sentence of the part, in order, so a position on any of them
    # leads to this segment.
    sentence_ids: list[str]
    start_ms: int
    end_ms: int


class ExportTimeline(BaseModel):
    """`<export file>.timeline.json`: what the phone needs to follow the book
    while it plays the exported file."""

    export_id: str
    doc_id: str
    duration_ms: int
    chapters: list[TimelineChapter]
    segments: list[TimelineSegment]


class ExportStarted(BaseModel):
    job_id: str
    # How much of it was already there: {"done": n, "total": n}.
    resumed_from: dict[str, int] | None = None
    # Only sent for an export that was running already.
    already_running: bool = False


class SentencePositions(BaseModel):
    """`positions.json`, written by `textpipe.positions` (see there)."""

    version: int = 1
    # Width and height of each page, in PDF points.
    pages: list[tuple[float, float]] = []
    # Sentence id -> rectangles [page, x0, y0, x1, y1], pages from 0.
    sentences: dict[str, list[tuple[int, float, float, float, float]]] = {}


class ChunksResponse(BaseModel):
    """`chunks.json` contents plus a readiness map for the doc's active
    (engine, voice, speed). Empty/all-pending until M3 wires up synthesis.
    """

    chunks: list[dict]
    readiness: dict[str, ChunkAudioStatus]


class Bookmark(BaseModel):
    """A bookmark/note (see services/bookmarks.py). `end_sentence_id` makes it
    a range; `lost` = re-extract couldn't find the passage again. Deleted rows
    (`deleted_at`) only appear in `updated_since` listings, for phone sync."""

    id: str
    document_id: str
    sentence_id: str
    offset_s: float = 0.0
    end_sentence_id: str | None = None
    quote: str
    chapter_title: str | None = None
    note: str | None = None
    lost: bool = False
    created_at: str
    updated_at: str
    deleted_at: str | None = None
    # Server-clock time of the last write: the `updated_since` cursor.
    synced_at: str | None = None


class BookmarkCreate(BaseModel):
    # Client-made uuid (the phone creates offline). Re-posting an existing id
    # is an upsert: the newer `updated_at` wins.
    id: str | None = Field(default=None, min_length=8, max_length=64)
    sentence_id: str
    end_sentence_id: str | None = None
    offset_s: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    # Fallbacks for when the api can't read the book's text itself.
    quote: PlainText | None = None
    chapter_title: PlainText | None = None
    note: PlainText | None = Field(default=None, max_length=10000)
    created_at: str | None = None
    updated_at: str | None = None


class BookmarkUpdate(BaseModel):
    note: PlainText | None = Field(default=None, max_length=10000)
    offset_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    updated_at: str | None = None


class Collection(BaseModel):
    """A user shelf of books (`routers/collections.py`). `book_count`
    counts live (not trashed) books only."""

    id: str
    name: str
    sort_order: int
    created_at: str
    book_count: int = 0
    # Live book ids in shelf order.
    document_ids: list[str] = []


class CollectionCreate(BaseModel):
    name: PlainText


class CollectionUpdate(BaseModel):
    name: PlainText


class IdList(BaseModel):
    """An ordered list of ids (reorder collections / reorder items)."""

    ids: list[str]


class ReadNext(BaseModel):
    """The books to read next, first one first (`routers/read_next.py`):
    without the finished and the trashed ones."""

    document_ids: list[str]


class ListeningSession(BaseModel):
    """One listening session (`routers/stats.py`). The client makes the id
    and re-posts the same session as it grows (a flush every minute), so the
    api upserts."""

    id: str = Field(min_length=8, max_length=64)
    document_id: str
    # 'desktop' or 'phone:<pair id>'.
    device: str = Field(pattern=r"^(desktop|phone:[A-Za-z0-9_.-]{1,64})$")
    started_at: str
    ended_at: str
    listened_s: float = Field(ge=0, le=86400)
    content_s: float = Field(default=0.0, ge=0, le=7 * 86400)
    start_sentence_id: str | None = None
    end_sentence_id: str | None = None
    # Playback ran off the end of the book: sets `documents.finished_at`.
    reached_end: bool = False


class StatsDay(BaseModel):
    date: str  # local day, YYYY-MM-DD
    listened_s: float
    content_s: float


class StatsBook(BaseModel):
    document_id: str
    title: str
    listened_s: float
    content_s: float
    sessions: int
    last_listened_at: str


class StatsFinished(BaseModel):
    document_id: str
    title: str
    finished_at: str


class Stats(BaseModel):
    from_date: str
    to_date: str
    days: list[StatsDay]  # one per day in the range, zero-filled
    books: list[StatsBook]  # most listened first
    total_listened_s: float
    total_content_s: float
    finished: list[StatsFinished]  # finished within the range
    finished_this_year: int  # calendar year of `to_date`
    streak_days: int  # consecutive days up to today with listening
