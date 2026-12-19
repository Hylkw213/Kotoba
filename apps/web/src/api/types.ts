/** Wire types mirroring `apps/api/app/models.py` (documents/jobs) and
 * `packages/textpipe/textpipe/types.py` (text.json/chunks.json). Keep in
 * sync by hand — there's no shared schema generation yet.
 */

export type DocumentStatus = "uploaded" | "extracting" | "ready" | "failed";
export type DocumentFormat = "pdf" | "epub" | "mobi";

export type AudioMode = "stream" | "save" | "full";

export interface Document {
  id: string;
  title: string;
  filename: string;
  /** Derived from `filename`'s extension (see `apps/api/app/routers/
   * documents.py::_format_from_filename`). `page_count` is pages for pdf,
   * spine-document count ("sections") for epub/mobi -- see `Library.tsx`. */
  format: DocumentFormat;
  page_count: number | null;
  status: DocumentStatus;
  error: string | null;
  created_at: string;
  engine_id: string | null;
  voice_id: string | null;
  speed: number;
  skip_captions: boolean;
  skip_footnotes: boolean;
  skip_tables: boolean;
  /** Copyright page / bylines-affiliations / dedication ("metadata"
   * blocks) — defaults true for new documents, unlike the other skip_*
   * toggles (see `apps/api/app/schema.sql`). */
  skip_front_matter: boolean;
  skip_references: boolean;
  position_sentence_id: string | null;
  position_offset_s: number;
  /** Effective start of the book's real content (after cover/copyright/
   * contents...), or null when `Settings.start_at_body` is off or there is
   * nothing to skip. Where a book with no saved position starts. */
  start_sentence_id?: string | null;
  start_chapter_id?: string | null;
  total_words: number | null;
  /** The book's language: the one chosen in "Edit details", else as detected ("en", "es", "pt-BR"...),
   * from the file's metadata or its text; null/absent = unknown. See
   * `apps/api/app/services/doc_language.py` and `lib/language.ts`. */
  language?: string | null;
  /** What was detected, and the user's choice (null = automatic). */
  detected_language?: string | null;
  language_override?: string | null;
  /** The imported file's path relative to the configured library folder
   * root (e.g. "Asimov/Foundation/Foundation.epub"), or `null` for a
   * plain upload -- the discriminator the sidebar's "Documents"/"Library"
   * tabs filter on (see `App.tsx`). Read-only: set once, at auto-import
   * time (`POST /api/library/sync`), never touched afterward. */
  library_book_id: string | null;
  /** Whether a cover-art thumbnail was extracted for this document (see
   * `GET /api/docs/{id}/cover`, `docCoverUrl` in `api/client.ts`) --
   * `Library.tsx`'s grid points an `<img>` straight at that URL when this
   * is `true`, falling back to a placeholder tile otherwise (or if the
   * image itself still 404s/fails despite this flag -- don't trust it
   * blindly, see that component's `onError` handler). */
  has_cover: boolean;
  cover_version: number | null;
  /** How far through the document's text the saved reading position is,
   * as a 0..1 fraction -- kept in step with `position_sentence_id` by the
   * API on every position write, and filled from a KOReader `.sdr`
   * sidecar next to a library book when one exists (see
   * `apps/api/app/services/koreader_sidecar.py`). `null` = never
   * positioned / not computable yet. Drives the "N% read" bar on
   * `Library.tsx`'s cards. */
  reading_progress: number | null;
  /** When the saved position was last written (ISO UTC) -- by the desktop
   * player or the phone companion. `null` = never written (e.g. progress
   * only imported from a KOReader sidecar). Orders `ContinueRow.tsx`. */
  last_active_at: string | null;
  /** True = the scheduler synthesizes this whole document in the
   * background (a library card's "Download audiobook"). False (the
   * default) = audio is only synthesized
   * while the document is actually playing -- opening a book never
   * starts the GPU. See `apps/api/app/services/scheduler.py`. */
  background_synthesis: boolean;
  /** Per-book audio mode (ADR 0033), cycled by the reader's top-bar icon:
   * `stream` = listen only, 15 min ahead, audio not kept; `save` = 15 min
   * ahead, audio kept; `full` = whole book via the generation queue. */
  audio_mode: AudioMode;
  /** When the book finished preparing from the queue (ISO, UTC); absent/null = never or audio removed. */
  prepared_at?: string | null;
  /** Explicit "mark as finished" toggle (library card's hamburger menu) --
   * independent of `reading_progress`/`position_sentence_id`, so resuming
   * playback doesn't silently clear it. See `apps/api/app/schema.sql`. */
  finished: boolean;
  /** Recycle-bin timestamp: `null` = active, otherwise when `DELETE
   * /api/docs/{id}` moved this document to the trash -- only ever
   * non-`null` on a document returned by `GET /api/docs/trash`
   * (`listTrash` in `api/client.ts`); every other endpoint filters
   * trashed documents out. See `Trash.tsx` and `apps/api/app/services/
   * trash.py`. */
  deleted_at: string | null;
  /** "Listen only": the user doesn't want this book kept -- closing it
   * deletes it for good, skipping the trash (see `store/reader.ts`'s
   * `openDocument`/`closeDocument`). Absent = `false`. */
  ephemeral?: boolean;
  /** Live bookmarks/notes in this book (see `Bookmark`). */
  bookmark_count?: number;
  /** Ids of the collections (user shelves) this book is in. */
  collection_ids?: string[];
  /** Effective author / series (a manual override, else detected from the
   * file); `null` = unknown. `series_index` is `null` without a series. */
  author?: string | null;
  series?: string | null;
  series_index?: number | null;
  /** Latest extraction progress while `status === "extracting"` -- one of
   * textpipe's pipeline stages (`extract`/`ocr`/`structure`/`blocks`/
   * `chunk`) or `"starting"`, mirrored from the `extract.progress` SSE
   * payload so a freshly-loaded library grid shows the current stage
   * immediately (see `apps/api/app/services/extraction.py`). `null`/absent
   * once extraction finishes, whichever way. `Library.tsx` turns this (plus
   * `extract_pct`) into a stage label -- see `extractionStageLabel`. */
  extract_stage?: string | null;
  /** 0..100 within `extract_stage`, or `null` when that stage doesn't
   * report fine-grained progress (most of them just go 0 -> 100 almost
   * instantly -- only `blocks`, sentence-splitting, ticks per paragraph). */
  extract_pct?: number | null;
}

export interface DocumentSettingsUpdate {
  engine_id?: string | null;
  voice_id?: string | null;
  background_synthesis?: boolean | null;
  speed?: number | null;
  skip_captions?: boolean | null;
  skip_footnotes?: boolean | null;
  skip_tables?: boolean | null;
  skip_front_matter?: boolean | null;
  skip_references?: boolean | null;
  finished?: boolean | null;
  /** Only `false` ("Keep this book") is accepted -- 400 otherwise. */
  ephemeral?: boolean | null;
}

export interface PositionUpdate {
  position_sentence_id: string | null;
  position_offset_s: number;
}

export type BoxKind =
  | "title"
  | "section-header"
  | "text"
  | "list-item"
  | "caption"
  // Photo credit line: skippable via the global skip_credits setting.
  | "credit"
  | "footnote"
  | "table"
  // Author bylines/affiliations/emails/copyright lines on a paper's first
  // page — always `skippable: true`, gated by the skip_front_matter
  // toggle (see `isBlockSkipped` in `player/textIndex.ts`).
  | "metadata"
  // An entry of a reference list, gated by the skip_references toggle.
  | "reference"
  // Embedded images from EPUB/PDF — never chunked/spoken, always
  // `skippable: true`. Placed above captions in document order. Carries
  // image_path/alt/width/height instead of text (which is always "").
  | "image";

export interface Chapter {
  id: string;
  index: number;
  title: string;
  level: number;
  start_page: number;
  block_ids: string[];
  /** The chapter's own detected language ("en", "es"...), null when too
   * short to tell; absent in text.json from before chapter detection. Can
   * differ from `Document.language` in a bilingual book. */
  language?: string | null;
}

export interface Sentence {
  id: string;
  block_id: string;
  char_start: number;
  char_end: number;
}

export interface Block {
  id: string;
  chapter_id: string;
  kind: BoxKind;
  page: number;
  skippable: boolean;
  text: string;
  char_start: number;
  char_end: number;
  sentences: Sentence[];
  // Only set for kind == "image" (null for every other kind).
  // `image_path` is relative to the document's output dir, e.g.
  // "images/ab12cd34ef56.jpg" — content-hash-named so identical bytes
  // dedupe to one file. See `apps/api/app/routers/documents.py::
  // get_document_image` for how the API serves them.
  image_path?: string | null;
  alt?: string | null;
  width?: number | null;
  height?: number | null;
}

export interface DocumentText {
  title: string;
  page_count: number;
  chapters: Chapter[];
  blocks: Block[];
}

export interface Chunk {
  id: string;
  index: number;
  chapter_id: string;
  block_id: string;
  sentence_ids: string[];
  char_start: number;
  char_end: number;
  text: string;
  normalized_text: string;
  text_hash: string;
  gap_before_ms: number;
  is_heading: boolean;
}

export type ChunkAudioStatus = "pending" | "synthesizing" | "ready" | "failed" | "degraded";

export interface ChunksResponse {
  chunks: Chunk[];
  readiness: Record<string, ChunkAudioStatus>;
}

export interface ChunkDurationsResponse {
  base_speed: number;
  durations: (number | null)[];
}

// SSE event payloads (see apps/api/app/services/extraction.py,
// app/services/engine_status.py).
export interface ExtractProgressEvent {
  stage: string;
  pct: number | null;
  /** Present only on the GLOBAL topic (`GET /api/events`) -- the per-doc
   * topic (`GET /api/docs/{id}/events`) doesn't need it, the topic already
   * says which document. `App.tsx`'s global subscription uses this to
   * route the update to the right `documents` row for the library grid;
   * see `onLibraryExtractProgress` in `store/reader.ts`. */
  doc_id?: string;
}

export interface ExtractDoneEvent {
  doc_id: string;
  page_count: number;
  chapter_count: number;
  chunk_count: number;
  elapsed_s: number;
}

export interface ExtractFailedEvent {
  doc_id: string;
  error: string | null;
}

/** Published once a cover thumbnail has actually been written to disk --
 * AFTER `extract.done` (which fires once the document's text/chunks are
 * ready, before the cover extraction step finishes). Published on BOTH the
 * per-doc topic and the global topic, only when a cover was actually
 * written (never for a cover-less document). See `onCoverReady` in
 * `store/reader.ts` for why the library grid needs this as its own event
 * rather than trusting `has_cover` off the `extract.done` refetch. */
export interface CoverReadyEvent {
  doc_id: string;
}

/** Published on the global topic after every `PUT /api/docs/{id}/position`
 * (the phone companion's, and the desktop's own -- which echoes back). The
 * library card patches these fields in place; see `onDocPosition` in
 * `store/reader.ts`. */
export interface DocPositionEvent {
  doc_id: string;
  position_sentence_id: string | null;
  position_offset_s: number;
  reading_progress: number | null;
  finished: boolean;
  last_active_at: string | null;
}

// ---- M3: audio / engines (see the pinned M3 API contract) ----

export type TimingSource = "native" | "aligned" | "interpolated" | "none";

export interface WordTiming {
  w: string;
  s: number;
  e: number;
  char_start: number;
  char_end: number;
}

/** Body of `GET /api/docs/{id}/audio/{chunk_id}.json`. `char_start`/`char_end`
 * on each word are offsets into the CHUNK's source `text` (0-based, chunk
 * relative) — add the chunk's own (global) `char_start` to get an offset
 * into `DocumentText`'s global text/sentence coordinate space. */
export interface ChunkAudioMeta {
  chunk_id: string;
  engine_id: string;
  voice_id: string;
  speed: number;
  duration_s: number;
  /** Length of the audio the `.webm`/`.opus` routes serve: `duration_s` plus
   * the trailing chunk pause. Absent on older servers. */
  playback_duration_s?: number;
  timing_source: TimingSource;
  words: WordTiming[];
  text_hash: string;
  degraded: boolean;
}

export interface AudioPendingBody {
  status: "pending" | "synthesizing";
}

export interface AudioFailedBody {
  status: "failed";
  error?: string | null;
}

export type EngineAvailability = "unreachable" | "idle" | "loading" | "ready" | "error";

export interface EngineProgress {
  stage: string;
  pct: number | null;
}

export interface EngineVoice {
  id: string;
  name: string;
  gender?: string | null;
  description?: string | null;
  preview_url?: string | null;
  user_uploaded?: boolean;
  /** BCP-47-ish code (e.g. "en-US", "en-GB", "es") — defaults to "en-US"
   * on the wire for engines that predate this field (see
   * `engines/common/schemas.py::Voice`). */
  language?: string;
  /** Short human label for `language` (e.g. "American English") — used to
   * group voices into language sections in `EngineVoicePicker`. Defaults
   * to "English" on the wire alongside `language`. */
  language_label?: string;
  /** Voice pack present locally (blends: always true). Absent on old
   * engines => treat as installed. */
  installed?: boolean;
  size_bytes?: number | null;
  /** Non-null => this voice is a user blend of these presets. */
  blend?: BlendComponent[] | null;
  /** False for the protected default voice. */
  removable?: boolean;
}

export interface BlendComponent {
  voice: string;
  weight: number;
}

export interface Engine {
  id: string;
  display_name: string;
  coresident: boolean;
  default_voice: string;
  availability: EngineAvailability;
  loaded: boolean;
  warm: boolean;
  device: string;
  /** VRAM currently held by this engine's process, in MB — `null` when
   * unloaded, unreachable, or the engine couldn't report it (e.g. no
   * `torch.cuda` device). Surfaced in `SettingsDialog`'s GPU section so
   * the user can see what it holds. */
  vram_used_mb?: number | null;
  progress?: EngineProgress | null;
  /** Short, human-readable reason (e.g. "engine not reachable — is the
   * container running?") — safe to render inline. The raw underlying
   * exception text (e.g. "[Errno -3] Temporary failure in name
   * resolution") is kept separately in `error_detail`, for a `title`
   * tooltip only (see `components/engineAvailability.ts`). */
  error?: string | null;
  /** Raw exception text behind `error` for an `unreachable` engine — only
   * ever shown in a tooltip, never inline. `null`/absent otherwise. */
  error_detail?: string | null;
  /** Set by the VRAM governor (see `apps/api/app/services/engines.py`)
   * while `acquire()` is refusing to load this engine because doing so
   * would exceed the VRAM budget even after unloading idle engines — a
   * short human reason like "waiting for VRAM (need 4700 MB, 1200 MB
   * free)". `null`/absent once admission next succeeds. Independent of
   * `availability`/`error` (the engine's own `/health` is untouched by an
   * admission refusal — the governor never even calls `/load`). */
  waiting_for_vram?: string | null;
  /** Present only on the ONE `engine.status` SSE event a governor action
   * (a load refusal, or an idle-eviction to free VRAM/under pressure)
   * itself publishes — a human reason like "unloaded to keep 4.0 GB free
   * for other apps". Not part of the resting `GET /api/engines` shape;
   * `StatusBanner` uses it only transiently off the live event. */
  gpu_action_reason?: string | null;
  max_chars: number;
  supports_speed: boolean;
  timing_source: TimingSource;
  license?: string | null;
  supports_voice_management?: boolean;
  supports_blends?: boolean;
  voices: EngineVoice[];
}

export interface SynthesisPriorityResponse {
  queued: number;
}

// SSE payloads for `/api/docs/{id}/events` (chunk.ready/chunk.failed) and
// `/api/events` (engine.status). Per the pinned contract each is a single
// object per event (NOT an array) — one SSE message per engine/chunk.
export interface ChunkReadyEvent {
  chunk_id: string;
  engine_id: string;
  voice_id: string;
  speed: number;
  duration_s: number;
  degraded: boolean;
  /** Seconds of audio this engine makes per second on this computer; null
   * until it has made some. */
  synth_speed_x?: number | null;
}

export interface ChunkFailedEvent {
  chunk_id: string;
  engine_id: string;
  voice_id: string;
  speed: number;
  error: string;
}

/** `engine.status` (global SSE topic) publishes the SAME merged-status
 * dict `GET /api/engines` returns per engine (see `EngineManager._fetch_
 * status` in the API) — keyed `id`, not `engine_id` — so this is just an
 * alias for `Engine` rather than a bespoke slim shape. Kept as its own
 * name at the call sites (`applyEngineStatus`) for readability. */
export type EngineStatusEvent = Engine;

// ---- M4: export ----

import type { ProgressSnapshot } from "./exports";

export type ExportFormat = "m4b" | "mp3";
export type JobStatus = "pending" | "running" | "done" | "failed" | "cancelled";

export interface ExportRequest {
  format: ExportFormat;
  engine_id?: string | null;
  voice_id?: string | null;
  speed?: number | null;
  include_skippable?: boolean;
}

export interface Job {
  id: string;
  doc_id: string;
  kind: "extract" | "export";
  status: JobStatus;
  progress: number;
  message: string | null;
  result_path: string | null;
  created_at: string;
  finished_at: string | null;
}

// SSE payloads for `export.*` on the doc's topic.
export interface ExportProgressEvent {
  job_id: string;
  progress: number;
  message: string;
  snapshot?: ProgressSnapshot | null;
}

export interface ExportDoneEvent {
  job_id: string;
  result_path: string;
  duration_s: number;
}

export interface ExportFailedEvent {
  job_id: string;
  error: string;
}

export interface ExportCancelledEvent {
  job_id: string;
}

// ---- App-level settings (defaults for newly uploaded documents) ----

/** Mirrors `apps/api/app/models.py::Settings` -- the singleton `GET/PUT
 * /api/settings` row. Applied to a document only at upload time (see
 * `apps/api/app/routers/documents.py::upload_document`); changing these
 * later never touches documents that already exist -- except the live,
 * global switches (`vram_reserve_mb`, `skip_credits`, `downloads_paused`,
 * ...), applied immediately. */
export interface Settings {
  default_engine_id: string;
  default_voice_id: string;
  default_speed: number;
  default_skip_captions: boolean;
  default_skip_footnotes: boolean;
  default_skip_tables: boolean;
  default_skip_front_matter: boolean;
  default_skip_references: boolean;
  /** VRAM (MB) the governor always keeps free for the desktop/games (see
   * `apps/api/app/services/vram.py`) — live: applied to
   * the running governor immediately on `PUT /api/settings`, not just
   * persisted. Mirrors `apps/api/app/models.py::Settings.vram_reserve_mb`. */
  vram_reserve_mb: number;
  /** Filesystem path to a folder of PDF/EPUB/MOBI books auto-imported into the
   * "Library" sidebar tab (recursively scanned, no database), or `null`
   * when not configured -- see `LibraryTab.tsx` and `SettingsDialog.tsx`'s
   * Library section. Must resolve under the api host's `$HOME` (bind-
   * mounted read-write into the container, see docker-compose.yml);
   * `PUT /api/settings` 400s with an actionable `detail` message
   * otherwise. */
  library_folder_path?: string | null;
  /** "Listen only": new uploads are created `ephemeral` (see `Document.
   * ephemeral`) -- discarded once closed. Library imports never are. */
  default_ephemeral?: boolean;
  /** GLOBAL (not per-document): don't read photo-credit lines ("credit"
   * blocks). Live; absent/true = on (the default). */
  skip_credits?: boolean;
  /** GLOBAL: keep synthesized audio on this computer forever (nothing is
   * auto-deleted). Default false. See `docs/audio-retention-plan.md`. */
  keep_synthesized_audio?: boolean;
  /** Days of non-use before audio is removed (1-365, default 7); only
   * used while `keep_synthesized_audio` is false. */
  audio_retention_days?: number;
  /** GLOBAL: start books at the first chapter (skip cover/copyright/
   * contents...). Default true. */
  start_at_body?: boolean;
  /** GLOBAL: jump back a few seconds when playback resumes after a pause.
   * Default true. */
  auto_rewind?: boolean;
  /** GLOBAL: skip back / forward button seconds (10, 15, 30, 45 or 60).
   * Defaults 15 / 30. */
  skip_back_s?: number;
  skip_forward_s?: number;
  /** GLOBAL: upper limit (1-24) on how many books are prepared at once.
   * `null`/absent = no limit: the engine pool grows and shrinks with free
   * video memory (live, no restart). */
  parallel_prepare?: number | null;
  /** GLOBAL: remember which pool size held before (pool size and video
   * memory used by other apps, nothing else) and return to it fast. Off
   * deletes what was learned. Default true. */
  learn_pool_size?: boolean;
  /** GLOBAL: Opus bitrate (kbps) new audio is encoded at: 16, 24, 32 or 48.
   * Audio already made keeps its own. Default 24. */
  opus_bitrate_kbps?: number;
  /** Preferred voice per book language: `{engine_id: {"es": "ef_dora"}}`,
   * keyed by primary language. A new book in that language gets this
   * voice without asking; unlisted languages are automatic. */
  preferred_voices?: PreferredVoices;
}

export type PreferredVoices = Record<string, Record<string, string>>;

export interface SettingsUpdate {
  default_engine_id?: string | null;
  default_voice_id?: string | null;
  default_speed?: number | null;
  default_skip_captions?: boolean | null;
  default_skip_footnotes?: boolean | null;
  default_skip_tables?: boolean | null;
  default_skip_front_matter?: boolean | null;
  default_skip_references?: boolean | null;
  vram_reserve_mb?: number | null;
  skip_credits?: boolean | null;
  start_at_body?: boolean | null;
  auto_rewind?: boolean | null;
  skip_back_s?: number | null;
  skip_forward_s?: number | null;
  parallel_prepare?: number | null;
  learn_pool_size?: boolean | null;
  opus_bitrate_kbps?: number | null;
  /** Replaces the whole map; omit to leave unchanged, `{}` = all automatic. */
  preferred_voices?: PreferredVoices;
  /** Omit (or `undefined`) to leave unchanged; `""` clears it to `null`;
   * a non-empty string is validated server-side (see `Settings.
   * library_folder_path` above). */
  library_folder_path?: string | null;
  default_ephemeral?: boolean | null;
  keep_synthesized_audio?: boolean | null;
  audio_retention_days?: number | null;
}

// ---- Audio storage (`GET /api/storage/audio`) ----
export interface StorageVoice {
  engine_id: string;
  voice_id: string;
  chunks_ready: number;
  chunks_total: number;
  bytes: number;
}

export interface StorageExport {
  job_id: string;
  format: string;
  bytes: number;
}

export interface StorageDoc {
  doc_id: string;
  title: string;
  total_bytes: number;
  audio_bytes: number;
  exports_bytes: number;
  last_used_at: string | null;
  /** `null` for downloaded docs: downloaded audio never expires. */
  expires_at: string | null;
  /** The book was downloaded (whole-book audio kept on purpose), as
   * opposed to audio made while listening, which expires. */
  downloaded?: boolean;
  voices: StorageVoice[];
  exports: StorageExport[];
}

export interface StorageAudio {
  total_bytes: number;
  keep_synthesized_audio: boolean;
  audio_retention_days: number;
  docs: StorageDoc[];
}

// ---- Library folder auto-import ("sync") ----
// Mirrors `apps/api/app/services/library_sync.py::LibrarySyncResult` --
// the summary `POST /api/library/sync` returns (see `LibraryTab.tsx`'s
// "Rescan folder" button and `SettingsDialog.tsx`'s post-save sync).

export interface LibrarySyncResult {
  imported: number;
  skipped: number;
  total: number;
  errors: number;
}

// ---- VRAM governor (`GET /api/gpu`) ----
// Mirrors `apps/api/app/services/engines.py::EngineManager.vram_status`.

/** Live snapshot of the whole card's VRAM budget. `available: false` means
 * the host sysfs VRAM files aren't readable (no GPU, not Linux, a
 * permissions/bind-mount problem) — every other field is `null` and the
 * governor is fully disabled (no admission refusals, no pressure
 * shedding); `SettingsDialog`'s GPU section should say so rather than
 * rendering a budget bar with nulls. */
export interface GpuStatus {
  available: boolean;
  total_mb: number | null;
  used_mb: number | null;
  budget_mb: number | null;
  reserve_mb: number;
  /** `used_mb` minus every loaded engine's own reported `vram_used_mb` —
   * the desktop compositor, games, anything else on the card. `null` only
   * when `available` is `false`. */
  others_mb: number | null;
  /** Loaded engines' own reported VRAM use, keyed by engine id — engines
   * that are unloaded or haven't reported a number are simply absent. */
  engines: Record<string, number>;
  /** `true` while synthesis is paused because even unloading every engine
   * couldn't bring usage back under budget (some other process alone
   * exceeds it) — see `StatusBanner`'s sticky notice. Clears itself
   * automatically. */
  pressure: boolean;
}

// ---- Synthesis coverage ("how much of this book is generated") --
// Mirrors `apps/api/app/routers/audio.py::SynthesisProgressResponse`
// (`GET /api/docs/{id}/synthesis`) -- always reports base-speed (1.0)
// coverage, since every other speed is derived from the base file.

export interface ChapterSynthesisProgress {
  chapter_id: string;
  total: number;
  ready: number;
}

export interface SynthesisProgress {
  engine_id: string;
  voice_id: string;
  total: number;
  ready: number;
  degraded: number;
  failed: number;
  pending: number;
  synthesizing: number;
  /** (ready + degraded) / total -- both count as "generated" (a degraded
   * chunk has real, playable audio, just from a fallback path). 1.0 for a
   * document with zero chunks (vacuously "nothing left to generate"). */
  fraction: number;
  per_chapter: ChapterSynthesisProgress[];
}

// ---- M11: the explicit generation queue ----
// Mirrors `apps/api/app/models.py::GenerationItem`/`GenerationState` (see
// `apps/api/app/services/generation.py` and `apps/api/app/routers/
// generation.py`) -- the panel's "Now generating"/"Queue" sections, the
// library card's `#N queued` badge, and the Reader's inline generate
// button all read off this same shape, so a book's position/percentage can
// never disagree between them.

/** One book in the queue (or, for `GenerationState.playing_item`, a book
 * that ISN'T in the queue at all -- see that field). `position` is
 * 0-based (`-1` sentinel for `playing_item`, meaningless there). `state`
 * is OBSERVED by the backend (`Scheduler.active_doc_ids()`, ground truth
 * from what's actually reserved/dispatching), never guessed from queue
 * position -- several items can read `"generating"` at once (independent
 * engines), and NONE do while `GenerationState.paused` is true. Note the
 * scheduler can also be busy synthesizing a *playing* document that isn't
 * queued at all -- see `GenerationState.playing_item` for that case,
 * which is reported separately, not as an item here.
 * `total`/`ready`/`failed`/`fraction` come from the same `synthesis_summary`
 * helper `GET /api/docs/{id}/synthesis` uses, so this number and a library
 * card's own bar can never disagree. */
export interface GenerationItem {
  doc_id: string;
  title: string;
  position: number;
  /** `"failed"`: every part is ready or failed and some failed, so the book
   * can never finish on its own (the Queue page's "Couldn't finish"). */
  state: "generating" | "queued" | "failed";
  engine_id: string | null;
  voice_id: string | null;
  total: number;
  /** ready + degraded, i.e. "generated" -- same convention as
   * `SynthesisProgress`, just pre-summed since this shape has no separate
   * `degraded` count of its own. */
  ready: number;
  failed: number;
  /** 0..1, same definition (and "a doc with no chunks is 100%" rule) as
   * `SynthesisProgress.fraction` above. */
  fraction: number;
  /** `total - ready` -- how many chunks are left to generate. */
  remaining: number;
  /** `remaining / rate_chunks_per_s`, or `null` when the rate itself is
   * `null` (see `GenerationState.rate_chunks_per_s`). */
  eta_s: number | null;
}

/** `GET /api/generation`'s shape, and what every queue-mutation endpoint
 * (`POST .../queue`, `DELETE .../queue/{id}`, `POST .../order`) returns
 * too -- callers never need a follow-up GET after a mutation, they just
 * take the response straight into the store (see `store/reader.ts`). */
export interface GenerationState {
  /** Nothing is synthesized at all -- today only `vram_pressure` (another
   * app is hogging the GPU). "Pause all downloads" is `downloads_paused`. */
  paused: boolean;
  vram_pressure: boolean;
  /** "Pause all downloads": queued books aren't synthesized in the
   * background; the playing book still is. */
  downloads_paused?: boolean;
  /** A SINGLE primary doc for a caller that doesn't want to walk
   * `items`/`playing_item` itself -- the playing doc when it's genuinely
   * active right now, else the lowest-position active queued item, else
   * `null`. `GenerationPanel`/`Library`/`Reader` all use `items[*].state`
   * (and `playing_item`) instead, since several docs can independently be
   * `"generating"` (different engines) and this field can only ever name
   * one of them. */
  active_doc_id: string | null;
  /** A doc being listened to right now, if any -- it outranks the queue
   * (`services/scheduler.py`'s `_next_job` ranking), so the panel says so
   * plainly rather than letting the queue's own numbers look stalled. */
  playing_doc_id: string | null;
  /** The queue itself, in order -- `items[i].position === i`, ALWAYS (a
   * playing-but-unqueued doc is never smuggled in here, see
   * `playing_item`). */
  items: GenerationItem[];
  /** The playing-but-UNQUEUED doc's own progress (title/cover/%), when the
   * scheduler is actively synthesizing it purely because it's being
   * listened to right now and it has no queue slot of its own. `null`
   * whenever there's no playing doc, the playing doc IS queued (it
   * already has an `items` entry, marked `"generating"` there when
   * that's true), or the playing doc isn't actually being synthesized
   * right now (paused, vram_pressure, or nothing left to generate for
   * it). Render this as its own row ("generating because you're
   * listening"), not folded into the queue list -- see
   * `GenerationPanel.tsx`. */
  playing_item: GenerationItem | null;
  /** Chunks/second over a recent rolling window, or `null` when there
   * isn't enough recent throughput to say anything honest (see
   * `Scheduler.recent_chunk_rate`) -- never a fabricated number. */
  rate_chunks_per_s: number | null;
  remaining_total: number;
  /** `remaining_total / rate_chunks_per_s`, or `null` when the rate is. */
  eta_s: number | null;
}

/** `generation.queue` (global SSE topic, see `api/sse.ts`'s
 * `globalEventsUrl`) publishes the FULL `GenerationState` on every queue
 * mutation and on auto-dequeue at completion -- deliberately NOT on every
 * finished chunk (the panel's own poll covers the moving numbers, see
 * `GenerationPanel.tsx`). Aliased like `EngineStatusEvent` since the
 * payload IS the resting shape, not a bespoke event body. */
export type GenerationQueueEvent = GenerationState;

// ---- phone "now playing" (`/api/phone/now-playing`, SSE `now_playing`) ----

/** What the phone companion is playing. The SSE event `now_playing` carries
 * this, or `null` when nothing is loaded any more. */
export interface NowPlaying {
  doc_id: string | null;
  export_id: string | null;
  title: string | null;
  chapter_title: string | null;
  playing: boolean;
  position_ms: number;
  duration_ms: number | null;
  speed: number;
  sentence_id: string | null;
  /** Offset into `sentence_id`'s chunk, same meaning as a saved position's
   * `position_offset_s`. */
  offset_s?: number | null;
  updated_at: string;
  device_name: string | null;
}

/** What the desktop web player reports about itself
 * (`PUT /api/desktop/now-playing`); see docs/kotoba-connect.md. */
export interface DesktopPlaybackState {
  doc_id: string;
  title: string | null;
  chapter_title: string | null;
  playing: boolean;
  position_ms: number;
  duration_ms: number | null;
  speed: number;
  sentence_id: string | null;
  offset_s: number | null;
}

/** A command for a player (`POST /api/phone/command`, or the SSE
 * `desktop_command` event the desktop receives). */
export interface ConnectCommand {
  id?: string;
  action: "play" | "pause" | "toggle" | "seek" | "skip" | "chapter" | "speed" | "stop" | "open";
  /** seek: absolute. */
  position_ms?: number;
  /** skip: relative, e.g. -15000 / +30000. */
  delta_ms?: number;
  /** chapter: previous / next. */
  delta?: -1 | 1;
  speed?: number;
  /** open: load this book at this spot. */
  doc_id?: string;
  sentence_id?: string | null;
  offset_s?: number | null;
  autoplay?: boolean;
}

/** `GET /api/phone/remote-status` and SSE `phone_remote`. */
export interface PhoneRemoteStatus {
  connected: boolean;
  device_name: string | null;
}

/** A bookmark or note (`apps/api/app/routers/bookmarks.py`). `end_sentence_id`
 * makes it a range; `lost` = a re-extract couldn't find the passage again. */
export interface Bookmark {
  id: string;
  document_id: string;
  sentence_id: string;
  offset_s: number;
  end_sentence_id: string | null;
  quote: string;
  chapter_title: string | null;
  note: string | null;
  lost: boolean;
  created_at: string;
  updated_at: string;
  deleted_at: string | null;
}

export interface BookmarkCreate {
  sentence_id: string;
  end_sentence_id?: string | null;
  offset_s?: number;
  note?: string | null;
}

/** SSE `bookmarks.changed` (global topic): a bookmark was created, edited or
 * deleted, here or by the phone. */
export interface BookmarksChangedEvent {
  doc_id: string;
  id: string;
}

/** `PATCH /api/docs/{id}/details` ("Edit details"): only the keys present
 * are applied; blank/null author, series or index clears it. */
export interface DocumentDetailsUpdate {
  title?: string;
  author?: string | null;
  series?: string | null;
  series_index?: number | null;
  /** null = automatic. */
  language?: string | null;
}

/** `GET /api/docs/{id}/language-impact`: parts that would be spoken
 * differently, and how many of those already have audio. */
export interface LanguageImpact {
  changed_chunks: number;
  prepared_chunks: number;
}

/** A user shelf (`GET /api/collections`). `document_ids` are the live
 * (not trashed) books in shelf order. */
export interface Collection {
  id: string;
  name: string;
  sort_order: number;
  created_at: string;
  book_count: number;
  document_ids: string[];
}

// ---- Listening stats (`apps/api/app/routers/stats.py`) ----

export interface ListeningSessionPayload {
  id: string;
  document_id: string;
  device: "desktop";
  started_at: string;
  ended_at: string;
  listened_s: number;
  content_s: number;
  start_sentence_id: string | null;
  end_sentence_id: string | null;
  reached_end: boolean;
}

export interface StatsDay {
  date: string; // local day, YYYY-MM-DD
  listened_s: number;
  content_s: number;
}

export interface StatsBook {
  document_id: string;
  title: string;
  listened_s: number;
  content_s: number;
  sessions: number;
  last_listened_at: string;
}

export interface StatsFinished {
  document_id: string;
  title: string;
  finished_at: string;
}

export interface Stats {
  from_date: string;
  to_date: string;
  days: StatsDay[];
  books: StatsBook[];
  total_listened_s: number;
  total_content_s: number;
  finished: StatsFinished[];
  finished_this_year: number;
  streak_days: number;
}

/** `GET /api/engines/pool` (and the `engines.pool` SSE event): the
 * automatic engine pool (`services/engine_scaler.py`). */
export interface EnginePool {
  /** The engine the pool grows: the one the book being prepared uses. */
  engine_id?: string;
  /** How many engines the api wants running. */
  desired: number;
  /** How many are in the pool right now. */
  running: number;
  /** Effective cap: the fixed `parallel_prepare` count, or 24. */
  limit: number;
  limit_setting?: number | null;
  /** VRAM one engine holds (measured, else the expected figure). */
  per_engine_mb: number | null;
  vram_free_mb: number | null;
  reserve_mb: number;
  /** False on the CPU, while downloads are paused, or without VRAM info. */
  auto_available: boolean;
  /** available | cpu | no_vram_info | downloads_paused | busy | low_vram | limit | saturated | fixed
   * (`fixed`: "Engines per book" is set, so exactly that many run while a book is prepared) */
  reason?: string;
  /** With reason `busy`: the other program using the graphics card (its
   * process name, e.g. "eu4"); the pool stays at one engine meanwhile. */
  busy_with?: string | null;
  /** The size past which another engine made less than 10% more audio
   * (measured while preparing); the pool stays there for a while. */
  ceiling?: number | null;
  /** Pool size that has held before with other apps using about as much
   * video memory as now (`pool_history.py`); growth to it is fast. */
  learned?: number | null;
}

/** One part that gave up, from `GET /api/docs/{id}/synthesis/failures`. */
export interface FailedPart {
  chunk_id: string;
  /** 0-based; show `index + 1`. */
  index: number;
  chapter_title: string | null;
  /** The first ~300 characters of the part. */
  text: string;
  error: string | null;
  attempts: number;
  updated_at: string | null;
}

/** `GET /api/logs/location`: where the desktop app keeps its logs. */
export interface LogsLocation {
  dir: string | null;
  files: string[];
  version: string | null;
}

/** One voice model (ADR 0038), from `GET /api/models` and the
 * `models.changed` SSE event: Kokoro (always on) or one of the engines
 * the user turns on in Settings. */
/** `unavailable`: this computer can't run it (see `VoiceModel.unavailable`). */
export type VoiceModelState = "off" | "starting" | "downloading" | "loading" | "ready" | "error" | "unavailable";
/** Why a model can't run here: no graphics card for a GPU-only model, or
 * the app can't start it on this platform yet (Windows). */
export type ModelUnavailable = "needs_gpu" | "not_offered";

export interface VoiceModel {
  id: string;
  display_name: string;
  description: string | null;
  license: string | null;
  /** False for Kokoro: always on, nothing to download separately. */
  optional: boolean;
  gpu_only: boolean;
  enabled: boolean;
  downloaded: boolean;
  state: VoiceModelState;
  progress: EngineProgress | null;
  error: string | null;
  /** Download size on this computer's device, MB (null = unknown). */
  download_mb: number | null;
  on_disk_mb: number;
  device: "gpu" | "cpu";
  /** Times faster than real time it prepares audio here: measured on this
   * computer once it has made enough (`speed_measured`), else a first
   * guess from the catalog. */
  speed_x: number | null;
  speed_measured: boolean;
  languages: string[];
  timing_source: TimingSource | null;
  /** Set when this computer can't run the model: it is listed (Settings
   * says why) but has no voices, and its languages don't count. */
  unavailable?: ModelUnavailable | null;
}

export interface ModelsChangedEvent {
  models: VoiceModel[];
}
