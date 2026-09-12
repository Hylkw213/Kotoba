/** Wire types mirroring `apps/api/app/models.py` (documents/jobs) and
 * `packages/textpipe/textpipe/types.py` (text.json/chunks.json). Keep in
 * sync by hand — there's no shared schema generation yet.
 */

export type DocumentStatus = "uploaded" | "extracting" | "ready" | "failed";

export interface Document {
  id: string;
  title: string;
  filename: string;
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
  position_sentence_id: string | null;
  position_offset_s: number;
  total_words: number | null;
}

export interface DocumentSettingsUpdate {
  engine_id?: string | null;
  voice_id?: string | null;
  speed?: number | null;
  skip_captions?: boolean | null;
  skip_footnotes?: boolean | null;
  skip_tables?: boolean | null;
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
  | "footnote"
  | "table";

export interface Chapter {
  id: string;
  index: number;
  title: string;
  level: number;
  start_page: number;
  block_ids: string[];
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

// SSE event payloads (see apps/api/app/services/extraction.py,
// app/services/engine_status.py).
export interface ExtractProgressEvent {
  stage: string;
  pct: number | null;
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
  progress?: EngineProgress | null;
  error?: string | null;
  max_chars: number;
  supports_speed: boolean;
  timing_source: TimingSource;
  voice_kind: "preset" | "reference";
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
}

export interface ChunkFailedEvent {
  chunk_id: string;
  engine_id: string;
  voice_id: string;
  speed: number;
  error: string;
}

export interface EngineStatusEvent {
  engine_id: string;
  availability: EngineAvailability;
  loaded: boolean;
  warm: boolean;
  progress?: EngineProgress | null;
  error?: string | null;
}

// ---- M4: export ----

export type ExportFormat = "m4b" | "mp3";
export type JobStatus = "pending" | "running" | "done" | "failed";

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
