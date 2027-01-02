/** The web app's view of the api's wire format, in two layers (issue #110):
 *
 * 1. GENERATED -- `./openapi.d.ts`, written by `openapi-typescript` from the
 *    api's OpenAPI schema (`apps/api/openapi.json`, itself written from the
 *    app object, no server, by `scripts/generate-api-types.sh` -- run it via
 *    `just generate-api-types` after touching any Python model). Everything
 *    the api declares with a response model is re-exported below under the
 *    same name the app already used, so import sites are unchanged.
 *    `scripts/check-api-types.sh` (CI) fails when the committed generated
 *    files no longer match what the schema currently produces.
 *
 * 2. HANDWRITTEN -- the parts that have no response model yet, each marked
 *    "no response model": textpipe's wire format (`Block`/`Sentence`/
 *    `DocumentText`/`Chunk` -- `GET /api/docs/{id}/text` and `.../chunks`
 *    return raw file contents), the SSE payloads, and the engine catalog /
 *    audio meta files (engine-owned). Give one of them a response model in
 *    `apps/api/app/models.py` and move it to the generated section.
 *
 * The doc comments on the generated re-exports keep the field-level notes
 * that live nowhere else (the Python model's `#` comments don't reach the
 * schema); where a note conflicts with the generated shape, the generated
 * shape wins -- that is the point.
 */
import type { ProgressSnapshot } from "./exports";
import type { components } from "./openapi";

export type DocumentStatus = "uploaded" | "extracting" | "ready" | "failed";
export type DocumentFormat = "pdf" | "epub" | "mobi" | "txt" | "md" | "docx";

export type AudioMode = "stream" | "save" | "full";

/* =====================================================================
 * Generated: re-exported from ./openapi.d.ts
 * (do not hand-edit the shapes -- regenerate, see the file header)
 * ===================================================================== */

/** One document row (`GET /api/docs`, `POST /api/docs`, the settings/
 * details/position mutations, ...).
 *
 * Field notes that live nowhere else:
 * - `format` is derived from `filename`'s extension (see
 *   `apps/api/app/services/documents.py::_format_from_filename`);
 *   `page_count` is pages for pdf, spine-document count ("sections") for
 *   epub/mobi -- see `Library.tsx`.
 * - `skip_front_matter` defaults `true` for new documents, unlike the other
 *   skip_* toggles (copyright/bylines/dedication "metadata" blocks).
 * - `language`: the one chosen in "Edit details" (`language_override`, null =
 *   automatic), else `detected_language`; null = unknown. See
 *   `apps/api/app/services/doc_language.py` and `lib/language.ts`.
 * - `start_sentence_id`/`start_chapter_id`: effective start of the book's
 *   real content, null when `Settings.start_at_body` is off or there is
 *   nothing to skip -- where a book with no saved position starts.
 * - `library_book_id`: the imported file's path relative to the configured
 *   library folder root (e.g. "Asimov/Foundation/Foundation.epub"), null
 *   for a plain upload -- the discriminator the sidebar's
 *   "Documents"/"Library" tabs filter on (see `App.tsx`). Read-only: set
 *   once at auto-import time (`POST /api/library/sync`).
 * - `has_cover`: whether a cover thumbnail was extracted (served by
 *   `GET /api/docs/{id}/cover`, `docCoverUrl` in `api/client.ts`) --
 *   `Library.tsx` points an `<img>` at it when true, but don't trust it
 *   blindly (it can be true while the image still 404s; see that
 *   component's `onError` handler).
 * - `reading_progress`: 0..1 how far the saved position is into the text,
 *   kept in step with `position_sentence_id` by the API and filled from a
 *   KOReader `.sdr` sidecar when one exists; drives the "N% read" bar.
 * - `last_active_at`: when the saved position was last written (ISO UTC),
 *   by the desktop player or the phone; null = never (e.g. progress only
 *   imported from a sidecar). Orders `ContinueRow.tsx`.
 * - `background_synthesis`: true = the scheduler synthesizes this whole
 *   document in the background (a library card's "Generate audiobook");
 *   false (default) = audio is only synthesized while playing -- opening
 *   a book never starts the GPU.
 * - `audio_mode`: per-book audio mode (ADR 0033), cycled by the reader's
 *   top-bar icon: `stream` = listen only, 15 min ahead, audio not kept;
 *   `save` = 15 min ahead, audio kept; `full` = whole book via the
 *   generation queue.
 * - `prepared_at`: when the book finished preparing from the queue (ISO,
 *   UTC); null = never or audio removed.
 * - `prepare_from_sentence_id`: only the rest of the book was asked for,
 *   from this sentence on ("From where you are"); null = the whole book.
 * - `finished`: explicit "mark as finished" toggle (library card's
 *   hamburger menu) -- independent of `reading_progress`/
 *   `position_sentence_id`, so resuming playback doesn't silently clear
 *   it.
 * - `deleted_at`: recycle-bin timestamp; null = active, otherwise when
 *   `DELETE /api/docs/{id}` moved this document to the trash -- only ever
 *   non-null on a document returned by `GET /api/docs/trash`
 *   (`listTrash` in `api/client.ts`). See `Trash.tsx`.
 * - `ephemeral`: opened without adding it -- only under Continue, not among
 *   the books. The api forgets it once nobody has read it for 30 days
 *   (`services/trash.py`); deleting it skips the trash.
 * - `bookmark_count`: live bookmarks/notes in this book (see `Bookmark`).
 * - `collection_ids`: ids of the collections (user shelves) this book is
 *   in.
 * - `author`/`series`/`series_index`: effective author/series (a manual
 *   override, else detected from the file); null = unknown.
 * - `extract_stage`/`extract_pct`: latest extraction progress while
 *   `status === "extracting"` -- one of textpipe's pipeline stages
 *   (`extract`/`ocr`/`structure`/`blocks`/`chunk`) or `"starting"`,
 *   mirrored from the `extract.progress` SSE payload; null/absent once
 *   extraction finishes. `Library.tsx` turns these into a stage label
 *   (see `extractionStageLabel`). */
export type Document = components["schemas"]["Document"];

/** `PATCH /api/docs/{id}/settings`. Only `ephemeral: false` ("Keep this
 * book") is accepted -- 400 otherwise. */
export type DocumentSettingsUpdate =
  components["schemas"]["DocumentSettingsUpdate"];

/** `PUT /api/docs/{id}/position` body (also `DocPositionEvent`'s meaning). */
export type PositionUpdate = components["schemas"]["PositionUpdate"];

/** `GET /api/docs/{id}/chunks`. `chunks` is overridden with the handwritten
 * `Chunk` (textpipe's wire type): the api returns raw file contents with no
 * response model, so the schema can only say "a list of objects". */
export type ChunksResponse = Omit<
  components["schemas"]["ChunksResponse"],
  "chunks"
> & { chunks: Chunk[] };

/** An audiobook read by a person, as the voice of a book
 * (`/api/docs/{id}/recording`). `pct` counts the stage it is in; `own_text`:
 * the book's text was made from what is said. */
export type Recording = components["schemas"]["Recording"];

/** `GET /api/docs/{id}/positions`: where the sentences of a PDF stand on its
 * pages. Empty when that isn't known. */
export type SentencePositions = components["schemas"]["SentencePositions"];

/** `GET /api/docs/{id}/audio/durations`. */
export type ChunkDurationsResponse =
  components["schemas"]["ChunkDurationsResponse"];

/** App-level settings, the singleton `GET/PUT /api/settings` row. Applied
 * to a document only at upload time (see
 * `apps/api/app/routers/documents.py::upload_document`); changing them
 * later never touches documents that already exist -- except the live,
 * global switches (`vram_reserve_mb`, `skip_credits`, `downloads_paused`,
 * ...), applied immediately.
 *
 * Field notes that live nowhere else:
 * - `vram_reserve_mb`: VRAM (MB) the governor always keeps free for the
 *   desktop/games (see `apps/api/app/services/vram.py`) -- live: applied
 *   to the running governor immediately on `PUT /api/settings`.
 * - `library_folder_path`: filesystem path to a folder of PDF/EPUB/MOBI
 *   books auto-imported into the "Library" sidebar tab (recursively
 *   scanned, no database), or null when not configured -- see
 *   `LibraryTab.tsx` and `SettingsDialog.tsx`'s Library section. Must
 *   resolve under the api host's `$HOME` (bind-mounted read-write into
 *   the container, see docker-compose.yml); `PUT /api/settings` 400s
 *   with an actionable `detail` message otherwise.
 * - `downloads_paused`: "Pause all downloads" -- queued books aren't
 *   synthesized in the background; the playing book still is.
 * - `add_opened_files`: "Open with > Kotoba" adds the file; off, it only
 *   opens it (`Document.ephemeral`).
 * - `skip_credits` (default on): don't read photo-credit lines ("credit"
 *   blocks). Live.
 * - `start_at_body` (default on): start books at the first chapter (skip
 *   cover/copyright/contents...).
 * - `auto_rewind` (default on): jump back a few seconds when playback
 *   resumes after a pause.
 * - `skip_back_s`/`skip_forward_s` (defaults 15/30): skip button seconds
 *   (10, 15, 30, 45 or 60).
 * - `parallel_prepare` (null = no limit): upper limit (1-24) on how many
 *   books are prepared at once; null/absent = the engine pool grows and
 *   shrinks with free video memory (live, no restart).
 * - `opus_bitrate_kbps` (16/24/32/48, default 24): Opus bitrate (kbps)
 *   new audio is encoded at; audio already made keeps its own.
 * - `preferred_voices`: preferred voice per book language
 *   (`{engine_id: {"es": "ef_dora"}}`, keyed by primary language) -- a
 *   new book in that language gets this voice without asking; unlisted
 *   languages are automatic.
 * - `keep_earlier_voices` (default on): when a book gets another voice, the
 *   parts already heard keep theirs; counts from the next change on.
 * - `organize_library` (default off): books in the library folder are named
 *   after their title, in a folder that had books only after a yes
 *   (`tidyLibrary`). */
export type Settings = components["schemas"]["Settings"];

/** `PUT /api/settings` body.
 * - `preferred_voices` replaces the whole map; omit to leave unchanged,
 *   `{}` = all automatic.
 * - `library_folder_path`: omit (or `undefined`) to leave unchanged,
 *   `""` clears it to `null`; a non-empty string is validated
 *   server-side (see `Settings.library_folder_path`). */
export type SettingsUpdate = components["schemas"]["SettingsUpdate"];

/** `POST /api/docs/{id}/export` body (see `api/exports.ts`). */
export type ExportRequest = Omit<components["schemas"]["ExportRequest"], "one_voice"> & { one_voice?: boolean };

/** One background job row (`GET /api/jobs/{id}` -- extract or export). */
export type Job = components["schemas"]["Job"];

/** `GET /api/docs/{id}/synthesis` ("how much of this book is generated").
 * Always reports base-speed (1.0) coverage, since every other speed is
 * derived from the base file.
 * - `fraction`: (ready + degraded) / total -- both count as "generated"
 *   (a degraded chunk has real, playable audio, just from a fallback
 *   path). 1.0 for a document with zero chunks (vacuously "nothing left
 *   to generate").
 * - `per_chapter`: per-chapter breakdown (see `ChapterSynthesisProgress`). */
export type SynthesisProgress =
  components["schemas"]["SynthesisProgressResponse"];

/** One chapter of `SynthesisProgress.per_chapter`. */
export type ChapterSynthesisProgress =
  components["schemas"]["ChapterSynthesisProgress"];

/** One book in the generation queue (or, for
 * `GenerationState.playing_item`, a book that ISN'T in the queue at all).
 * `position` is 0-based (`-1` sentinel for `playing_item`, meaningless
 * there). `state` is OBSERVED by the backend (`Scheduler.active_doc_ids()`,
 * ground truth from what's actually reserved/dispatching), never guessed
 * from queue position -- several items can read `"generating"` at once
 * (independent engines), and only the playing one can while
 * `GenerationState.paused` is true (read on the CPU); `"failed"` = every part is ready or failed and some failed, so
 * the book can never finish on its own (the Queue page's "Couldn't
 * finish"). `total`/`ready`/`failed`/`fraction` come from the same
 * `synthesis_summary` helper `GET /api/docs/{id}/synthesis` uses, so this
 * number and a library card's own bar can never disagree.
 * - `ready`: ready + degraded, i.e. "generated" -- same convention as
 *   `SynthesisProgress`, just pre-summed (this shape has no separate
 *   `degraded` count).
 * - `remaining`: `total - ready` -- how many chunks are left.
 * - `eta_s`: `remaining / rate_chunks_per_s`, or null when the rate is. */
export type GenerationItem = components["schemas"]["GenerationItem"];

/** `GET /api/generation`'s shape, and what every queue-mutation endpoint
 * (`POST .../queue`, `DELETE .../queue/{id}`, `POST .../order`) returns
 * too -- callers never need a follow-up GET after a mutation (see
 * `store/reader.ts`).
 * - `paused`: the queue is held -- the graphics card is full
 *   (another app is hogging the GPU). The playing book may still be read on the CPU: its
 *   item reads `"generating"` then. "Pause all downloads" is
 *   `downloads_paused`.
 * - `active_doc_id`: a SINGLE primary doc for a caller that doesn't want
 *   to walk `items`/`playing_item` itself -- the playing doc when it's
 *   genuinely active right now, else the lowest-position active queued
 *   item, else null. Several docs can independently be `"generating"`
 *   (different engines) and this field can only ever name one of them.
 * - `playing_doc_id`: a doc being listened to right now, if any -- it
 *   outranks the queue (`services/scheduler.py`'s `_next_job` ranking).
 * - `items`: the queue itself, in order -- `items[i].position === i`,
 *   ALWAYS (a playing-but-unqueued doc is never smuggled in here).
 * - `playing_item`: the playing-but-UNQUEUED doc's own progress
 *   (title/cover/%) when the scheduler is actively synthesizing it
 *   purely because it's being listened to and it has no queue slot of
 *   its own; null whenever there's no playing doc, the playing doc IS
 *   queued, or the playing doc isn't actually being synthesized right
 *   now. Render this as its own row ("generating because you're
 *   listening"), not folded into the queue list -- see
 *   `QueueTab.tsx`.
 * - `rate_chunks_per_s`: chunks/second over a recent rolling window, or
 *   null when there isn't enough recent throughput to say anything
 *   honest (see `Scheduler.recent_chunk_rate`) -- never a fabricated
 *   number.
 * - `eta_s`: `remaining_total / rate_chunks_per_s`, or null when the
 *   rate is. */
export type GenerationState = components["schemas"]["GenerationState"];

/** What the phone companion is playing (`GET /api/phone/now-playing`,
 * SSE `now_playing` carries this, or null when nothing is loaded any
 * more).
 * - `offset_s`: offset into `sentence_id`'s chunk, same meaning as a
 *   saved position's `position_offset_s`. */
export type NowPlaying = components["schemas"]["NowPlaying"];

/** The summary `POST /api/library/sync` returns (Settings' "Rescan now"
 * button and its post-save sync, both in `SettingsDialog.tsx`). */
export type LibrarySyncResult = components["schemas"]["LibrarySyncResult"];
export type LibraryStatus = components["schemas"]["LibraryStatus"];
export type LibraryFilesStatus = components["schemas"]["LibraryFilesStatus"];
export type LibraryTidy = components["schemas"]["LibraryTidy"];
export type LibraryTidyResult = components["schemas"]["LibraryTidyResult"];

/** A bookmark or note (`apps/api/app/routers/bookmarks.py`).
 * `end_sentence_id` makes it a range; `lost` = a re-extract couldn't find
 * the passage again. */
export type Bookmark = components["schemas"]["Bookmark"];

/** `POST /api/docs/{id}/bookmarks` body. */
export type BookmarkCreate = components["schemas"]["BookmarkCreate"];

/** `PATCH /api/docs/{id}/details` ("Edit details"): only the keys present
 * are applied; blank/null author, series or index clears it. */
export type DocumentDetailsUpdate =
  components["schemas"]["DocumentDetailsUpdate"];

/** `GET /api/docs/{id}/language-impact`: parts that would be spoken
 * differently, and how many of those already have audio. */
export type LanguageImpact = components["schemas"]["LanguageImpact"];

/** A user shelf (`GET /api/collections`). `document_ids` are the live
 * (not trashed) books in shelf order. */
export type Collection = components["schemas"]["Collection"];

/** The Read next list (`GET /api/read-next`), first one first. */
export type ReadNext = components["schemas"]["ReadNext"];

/** One listening session (`POST /api/listening-sessions`). `device` is
 * always `"desktop"` today -- the phone reports via `NowPlaying` instead. */
export type ListeningSessionPayload =
  components["schemas"]["ListeningSession"];

/** `GET /api/stats` (listening stats, `apps/api/app/routers/stats.py`). */
export type Stats = components["schemas"]["Stats"];

/** One day of `Stats.days`. `date` is a local day, YYYY-MM-DD. */
export type StatsDay = components["schemas"]["StatsDay"];

/** One book of `Stats.books`. */
export type StatsBook = components["schemas"]["StatsBook"];

/** One finished book of `Stats.finished`. */
export type StatsFinished = components["schemas"]["StatsFinished"];

/** One part that gave up, from `GET /api/docs/{id}/synthesis/failures`.
 * `index` is 0-based (show `index + 1`); `text` is the first ~300
 * characters of the part. */
export type FailedPart = components["schemas"]["FailedPart"];

/* =====================================================================
 * Handwritten: no response model (see the file header)
 * ===================================================================== */

/** textpipe's wire format (`text.json`, `packages/textpipe/textpipe/
 * types.py`) -- `GET /api/docs/{id}/text` returns raw file contents, so
 * there is no response model to generate from. */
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
  /** A code listing: shown, never read aloud. Has no sentences. */
  | "code"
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
  /** The next part of the long sentence before it. Missing in a book read in
   * before this existed. */
  continues?: boolean;
}

/** Italic or bold text; offsets into the block's own `text`. */
export interface Emphasis {
  start: number;
  end: number;
  style: "italic" | "bold";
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
  /** EPUB and MOBI only; missing for a book not re-extracted since it exists. */
  emphasis?: Emphasis[];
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
  /** The api's own answer, for the voice the book has. Only used for a
   * recording: its narrator left this part out. */
  skipped?: boolean;
}

export type ChunkAudioStatus = "pending" | "synthesizing" | "ready" | "failed" | "degraded";

/** On the global topic and the book's. `recording` null: it was taken away.
 * `parts_changed`: other parts can be played now, or are left out.
 * `voice_changed`: the book got the recording as its voice, or lost it. */
export interface RecordingChangedEvent {
  doc_id: string;
  recording: Recording | null;
  parts_changed: boolean;
  voice_changed: boolean;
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

/** The first chapters of a long book can be opened; `extract.done` follows
 * when the rest is there. */
export interface ExtractReadableEvent {
  doc_id: string;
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

/** The cover, title and author of a book that was just added have been read,
 * before its text is. Global topic. See `onDocPreview` in `store/reader.ts`. */
export interface DocPreviewEvent {
  doc_id: string;
}

/** Published on the global topic after every `PUT /api/docs/{id}/position`
 * (the phone companion's, and the desktop's own -- which echoes back). The
 * library card patches these fields in place; see `onDocPosition` in
 * `store/reader.ts`. */
/** SSE `doc.deleted` / `doc.restored` (global topic): a book went to the
 * Trash (or, only opened, was removed for good) or came back from it, here
 * or on another client such as the phone (#264). */
export interface DocRemovedEvent {
  doc_id: string;
}

export interface DocLearningEvent {
  doc_id: string;
  learning: boolean;
  /** It can have got a voice in its language with it. */
  engine_id: string | null;
  voice_id: string | null;
}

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
  /** How the user made this voice; null or absent => it comes with the model. */
  made?: "blend" | "design" | "clone" | "pace" | null;
  /** False for the protected default voice. */
  removable?: boolean;
}

/** How fast a voice speaks, slowest first. */
export type Pace = "very-slow" | "slow" | "calm" | "brisk" | "fast";

/** One try at a voice made from a description. */
export interface DesignTake {
  take_id: string;
  audio_wav_b64: string;
  sample_rate: number;
  duration_s: number;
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
  /** What is listened to is read without the graphics card: it speaks on the
   * CPU, or starts there (ADR 56). */
  reads_without_gpu?: boolean;
  /** `loading` before anyone asked for it: nothing to tell. */
  ahead?: boolean;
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
  /** Languages a voice can be made in from a description; empty or absent =
   * this engine can't. */
  voice_design_languages?: string[];
  /** The same for cloning a recording, and for changing a voice's pace. */
  voice_clone_languages?: string[];
  voice_pace_languages?: string[];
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

export type ExportFormat = "m4b" | "mp3";
export type JobStatus = "pending" | "running" | "done" | "failed" | "cancelled";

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

export type PreferredVoices = Record<string, Record<string, string>>;

/** One voice of one voice model. */
export type VoiceRef = components["schemas"]["VoiceRef"];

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
  /** The book was downloaded (whole-book audio kept on purpose), as
   * opposed to audio made while listening. */
  downloaded?: boolean;
  /** Audio the book doesn't play: made in voices it no longer has. */
  unused_bytes?: number;
  /** The storage location it is at (`StorageLocation.id`). */
  location_id?: string;
  /** Its drive isn't connected: its sizes aren't known. */
  away?: boolean;
  chunks_total?: number;
  /** The parts it does play that have audio, per voice, most first. */
  plays?: { engine_id: string; voice_id: string; parts: number }[];
  voices: StorageVoice[];
  exports: StorageExport[];
}

export interface StorageAudio {
  total_bytes: number;
  docs: StorageDoc[];
}

export type StorageLocations = components["schemas"]["StorageLocations"];
export type StorageLocation = components["schemas"]["StorageLocation"];
export type StorageDrive = components["schemas"]["StorageDrive"];
export type StorageMove = components["schemas"]["StorageMove"];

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
  /** `true` while something waits for room on the graphics card: the queue,
   * the book that is listened to, or parts in another voice — see `StatusBanner`'s sticky notice. Clears itself
   * automatically. */
  pressure: boolean;
}

// ---- M11: the explicit generation queue ----

/** `generation.queue` (global SSE topic, see `api/sse.ts`'s
 * `globalEventsUrl`) publishes the FULL `GenerationState` on every queue
 * mutation and on auto-dequeue at completion -- deliberately NOT on every
 * finished chunk (the panel's own poll covers the moving numbers, see
 * `QueueTab.tsx`). Aliased like `EngineStatusEvent` since the
 * payload IS the resting shape, not a bespoke event body. */
export type GenerationQueueEvent = GenerationState;

// ---- phone "now playing" (`/api/phone/now-playing`, SSE `now_playing`) ----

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

/** SSE `bookmarks.changed` (global topic): a bookmark was created, edited or
 * deleted, here or by the phone. */
export interface BookmarksChangedEvent {
  doc_id: string;
  id: string;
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
  /** available | cpu | no_vram_info | downloads_paused | busy | low_vram | low_ram | limit | saturated | fixed | crashed
   * (`fixed`: "Engines per book" is set, so exactly that many run while a book is prepared;
   * `low_ram`: the computer's memory, not video memory, keeps the pool from growing, #247;
   * `crashed`: the voice died on the graphics card and keeps off it for a while) */
  reason?: string;
  /** With reason `busy`: the other program using the graphics card (its
   * process name, e.g. "eu4"); the pool stays at one engine meanwhile. */
  busy_with?: string | null;
  /** The size past which another engine made less than 10% more audio
   * (measured while preparing); the pool stays there for a while. */
  ceiling?: number | null;
  /** The computer's available memory (RAM) in MB; null when unknown. */
  ram_free_mb?: number | null;
  /** RAM one more engine holds (what a loaded engine reports, else engines.yaml). */
  ram_per_engine_mb?: number | null;
  /** How many engines fit in RAM in all (the running ones included); null when unknown. */
  ram_fits?: number | null;
}

/** `GET /api/logs/location`: where the desktop app keeps its logs. */
export interface LogsLocation {
  dir: string | null;
  files: string[];
  version: string | null;
}

// ---- ADR 0038: the voice models (`GET /api/models`) ----

/** One voice model (ADR 0038), from `GET /api/models` and the
 * `models.changed` SSE event: Kokoro (always on) or one of the engines
 * the user downloads in Settings. `state` "off": not downloaded; "ready":
 * downloaded (its engine may be stopped: it starts when needed). */
/** `unavailable`: this computer can't run it (see `VoiceModel.unavailable`). */
export type VoiceModelState = "off" | "starting" | "downloading" | "loading" | "ready" | "error" | "unavailable";
/** Why a model can't run here: no graphics card for a GPU-only model, or
 * the app can't start it on this platform yet (Windows). */
export type ModelUnavailable = "needs_gpu" | "card_later" | "not_offered";

export interface VoiceModel {
  id: string;
  display_name: string;
  description: string | null;
  license: string | null;
  /** False for Kokoro: always on, nothing to download separately. */
  optional: boolean;
  gpu_only: boolean;
  /** Downloaded or downloading: it can be chosen. */
  enabled: boolean;
  /** Its engine runs now (or is starting); it stops when idle. */
  running?: boolean;
  /** Its engine has the model in memory. */
  loaded?: boolean;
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

/** Global `settings.changed`: the settings were written (`"settings"`), or
 * every document's start moved (`"start_at_body"`, `"body_start"`,
 * `"language"`) or books were changed on the phone or with the `kotoba` command (`"books"`),
 * so documents need refetching too. */
export interface SettingsChangedEvent {
  reason: string;
}

/** `GET /api/backup/estimate` */
export interface BackupEstimate {
  books: number;
  /** Voices the user made; always in the backup. */
  voices: number;
  base_bytes: number;
  audio_bytes: number;
  library_bytes: number;
  library_files: number;
}

/** `GET /api/backup/status`: the running or last backup or restore. */
export interface BackupStatus {
  kind: "backup" | "restore" | null;
  /** `ready`: a restore that takes effect at the next start. */
  state: "idle" | "running" | "done" | "ready" | "failed" | "cancelled";
  done_bytes: number;
  total_bytes: number;
  error: string | null;
  window_settings: Record<string, string> | null;
  /** How the restore this start finished went (null: there was none). */
  last_restore: "ok" | "failed" | null;
  /** Books in the library folder a finished backup left out: they couldn't be read. */
  library_unreadable: string[];
}
