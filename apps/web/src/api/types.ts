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

export interface EngineStatusEntry {
  id: string;
  display_name: string;
  availability: "ready" | "idle" | "loading" | "error" | "unreachable";
  error?: string | null;
  [key: string]: unknown;
}
