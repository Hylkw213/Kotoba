/** Typed fetch wrappers for the M2 `/api/docs` endpoints, plus the M3
 * audio/engine/synthesis endpoints (see the pinned M3 API contract). */

import { risingNow } from "../lib/risingNow";
import { textInUnits } from "../lib/codePoints";
import type {
  AudioMode,
  Bookmark,
  ListeningSessionPayload,
  Stats,
  BookmarkCreate,
  Collection,
  ReadNext,
  Recording,
  Document,
  NowPlaying,
  ConnectCommand,
  DesktopPlaybackState,
  PhoneRemoteStatus,
  DocumentDetailsUpdate,
  DocumentSettingsUpdate,
  DocumentText,
  ChunksResponse,
  Engine,
  EngineVoice,
  BlendComponent,
  DesignTake,
  ExportRequest,
  GenerationState,
  EnginePool,
  GpuStatus,
  Job,
  LanguageImpact,
  LibraryStatus,
  LibraryFilesStatus,
  LibraryTidy,
  LibraryTidyResult,
  LibrarySyncResult,
  Pace,
  PositionUpdate,
  Settings,
  SettingsUpdate,
  StorageAudio,
  StorageDrive,
  StorageLocations,
  SynthesisPriorityResponse,
  SynthesisProgress,
  FailedPart,
  LogsLocation,
  VoiceModel,
  SentencePositions,
  BackupEstimate,
  BackupStatus,
} from "./types";
import type { ExportListItem, ResumedFrom } from "./exports";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "ApiError";
  }
}

/** How long the open-document requests may take before they're abandoned. */
export const OPEN_TIMEOUT_MS = 30_000;

/** Thrown (as an `ApiError` with status 0) when a request exceeds its timeout. */
export const TIMEOUT_MESSAGE = "Kotoba's engine didn't respond in time.";

export async function request<T>(path: string, init?: RequestInit, timeoutMs?: number): Promise<T> {
  if (timeoutMs == null) return requestInner<T>(path, init);
  // The timer covers the body read too: a stream that stalls mid-body must
  // reject as well. Aborting rejects both fetch() and res.text().
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const outer = init?.signal;
  if (outer) {
    if (outer.aborted) controller.abort();
    else outer.addEventListener("abort", () => controller.abort(), { once: true });
  }
  try {
    return await requestInner<T>(path, { ...init, signal: controller.signal });
  } catch (err) {
    if (controller.signal.aborted && !outer?.aborted) throw new ApiError(0, TIMEOUT_MESSAGE);
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

async function requestInner<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      // ignore — non-JSON error body
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  // An answer that breaks off halfway is a failed request, never an empty one:
  // as `undefined` it would end up in the library as a book.
  const text = await res.text();
  return text ? (JSON.parse(text) as T) : (undefined as T);
}

/** Into the library folder, too, when there is one; `once`: only to open it,
 * nothing is added. A book made from this very file is answered instead of
 * added again. */
export async function uploadDocument(file: File, once = false): Promise<Document> {
  const form = new FormData();
  form.append("file", file);
  return request<Document>(`/api/docs?${once ? "once" : "library"}=true&reuse=true`, { method: "POST", body: form });
}

/** An audiobook, in one file or many, as the voice of `docId`; without one
 * it becomes a book of its own. Answers that book. */
export function addRecording(files: File[], docId: string | null, signal?: AbortSignal): Promise<Document> {
  const form = new FormData();
  // With its folder: the api puts them in order by it ("Disc 2/01.mp3").
  for (const file of files) form.append("files", file, file.webkitRelativePath || file.name);
  if (docId) form.append("document_id", docId);
  return request<Document>("/api/recordings", { method: "POST", body: form, signal });
}

export function listRecordings(): Promise<Recording[]> {
  return request<Recording[]>("/api/recordings");
}

export function removeRecording(docId: string): Promise<void> {
  return request<void>(`/api/docs/${docId}/recording`, { method: "DELETE" });
}

export function retryRecording(docId: string): Promise<Recording> {
  return request<Recording>(`/api/docs/${docId}/recording/retry`, { method: "POST" });
}

/** Gives the recording of `docId` to another book, or (null) makes it a book
 * of its own. Answers the book that has it now. */
export function moveRecording(docId: string, to: string | null): Promise<Document> {
  return request<Document>(`/api/docs/${docId}/recording/move`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ document_id: to }),
  });
}

export function listDocuments(): Promise<Document[]> {
  return request<Document[]>("/api/docs");
}

export const JSON_HEADERS = { "content-type": "application/json" };

export function listCollections(): Promise<Collection[]> {
  return request<Collection[]>("/api/collections");
}

export function createCollection(name: string): Promise<Collection> {
  return request<Collection>("/api/collections", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ name }) });
}

export function renameCollection(id: string, name: string): Promise<Collection> {
  return request<Collection>(`/api/collections/${id}`, { method: "PATCH", headers: JSON_HEADERS, body: JSON.stringify({ name }) });
}

export async function deleteCollection(id: string): Promise<void> {
  await request<void>(`/api/collections/${id}`, { method: "DELETE" });
}

export function reorderCollections(ids: string[]): Promise<Collection[]> {
  return request<Collection[]>("/api/collections/order", { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ ids }) });
}

/** The books in a collection. `ids` may be part of them: the others keep their place. */
export function reorderCollectionBooks(id: string, ids: string[]): Promise<Collection> {
  return request<Collection>(`/api/collections/${id}/order`, { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ ids }) });
}

export function getReadNext(): Promise<ReadNext> {
  return request<ReadNext>("/api/read-next");
}

/** Adds the book, or moves it, to `position` (0 = first); at the end without one. */
export function putReadNext(docId: string, position?: number): Promise<ReadNext> {
  return request<ReadNext>(`/api/read-next/items/${docId}${position == null ? "" : `?position=${position}`}`, { method: "PUT" });
}

export function removeReadNext(docId: string): Promise<ReadNext> {
  return request<ReadNext>(`/api/read-next/items/${docId}`, { method: "DELETE" });
}

export function reorderReadNext(ids: string[]): Promise<ReadNext> {
  return request<ReadNext>("/api/read-next/order", { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify({ ids }) });
}

export function addToCollection(id: string, docId: string): Promise<Collection> {
  return request<Collection>(`/api/collections/${id}/items/${docId}`, { method: "PUT" });
}

export function removeFromCollection(id: string, docId: string): Promise<Collection> {
  return request<Collection>(`/api/collections/${id}/items/${docId}`, { method: "DELETE" });
}

export function getDocument(id: string): Promise<Document> {
  return request<Document>(`/api/docs/${id}`, undefined, OPEN_TIMEOUT_MS);
}

export async function deleteDocument(id: string): Promise<void> {
  await request<void>(`/api/docs/${id}`, { method: "DELETE" });
}

export function listTrash(): Promise<Document[]> {
  return request<Document[]>("/api/docs/trash");
}

/** For good, from the Trash: also its file in the library folder. Answers
 * that file's name when it couldn't be deleted. */
export async function deleteForever(id: string): Promise<string | null> {
  return (await request<{ file_left: string | null }>(`/api/docs/trash/${id}`, { method: "DELETE" })).file_left;
}

export function restoreDocument(id: string): Promise<Document> {
  return request<Document>(`/api/docs/${id}/restore`, { method: "POST" });
}

/** The offsets in it are UTF-16 units, not the api's code points. */
export async function getDocumentText(id: string): Promise<DocumentText> {
  return textInUnits(await request<DocumentText>(`/api/docs/${id}/text`, undefined, OPEN_TIMEOUT_MS));
}

/** The offsets are the api's code points: `chunksInUnits` turns them into
 * string indexes, for which it needs the text. */
export function getDocumentChunks(id: string): Promise<ChunksResponse> {
  return request<ChunksResponse>(`/api/docs/${id}/chunks`, undefined, OPEN_TIMEOUT_MS);
}

export function getDocumentPositions(id: string): Promise<SentencePositions> {
  return request<SentencePositions>(`/api/docs/${id}/positions`, undefined, OPEN_TIMEOUT_MS);
}

/** The book's original file; answers range requests (`lib/pdf.ts`). */
export function docSourceUrl(id: string): string {
  return `/api/docs/${encodeURIComponent(id)}/source`;
}

export function updateDocumentSettings(
  id: string,
  update: DocumentSettingsUpdate,
): Promise<Document> {
  return request<Document>(`/api/docs/${id}/settings`, {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(update),
  });
}

export function updateDocumentDetails(id: string, update: DocumentDetailsUpdate): Promise<Document> {
  return request<Document>(`/api/docs/${id}/details`, {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(update),
  });
}

export function getLanguageImpact(id: string, language: string | null): Promise<LanguageImpact> {
  const query = language ? `?language=${encodeURIComponent(language)}` : "";
  return request<LanguageImpact>(`/api/docs/${id}/language-impact${query}`);
}

export function setAudioMode(id: string, mode: AudioMode): Promise<Document> {
  return request<Document>(`/api/docs/${id}/audio-mode`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ mode }),
  });
}

const WINDOW_ID = Math.random().toString(36).slice(2);

/** `keepalive` is for the save fired from `beforeunload` (see
 * `PlayerContext.persistPositionNow`): without it the browser is free to
 * cancel the request as the page unloads, losing the last position. */
export function updateDocumentPosition(
  id: string,
  update: PositionUpdate,
  opts?: { keepalive?: boolean },
): Promise<Document> {
  return request<Document>(`/api/docs/${id}/position`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    // Which of two places from this window is the newer, however long each was on its way.
    body: JSON.stringify({ ...update, client: WINDOW_ID, at_ms: update.at_ms ?? risingNow() }),
    keepalive: opts?.keepalive,
  });
}

/** Has a book whose text still has to be read start now, before the waiting
 * ones. Does nothing for a book that isn't waiting. */
export function readDocumentNext(id: string): Promise<void> {
  return request<void>(`/api/docs/${id}/read-next`, { method: "POST" });
}

/** Re-runs text extraction against a document's already-stored source PDF
 * (same worker-pool path as upload) -- rebuilds chapters/blocks after a
 * `textpipe` improvement without losing settings/position/cached audio.
 * Returns the document with `status: "extracting"` already set (the API
 * flips it synchronously before this resolves); 409 if it's already
 * extracting. Live `extract.progress`/`extract.done`/`extract.failed`
 * updates arrive over SSE, same as the initial upload. */
/** Puts an uploaded book in the library folder, in the background: the
 * `library.placed` event says when it is there. */
export function moveToLibrary(id: string): Promise<Document> {
  return request<Document>(`/api/docs/${id}/to-library`, { method: "POST" });
}

export function reextractDocument(id: string): Promise<Document> {
  return request<Document>(`/api/docs/${id}/reextract`, { method: "POST" });
}

// ---- Embedded images (EPUB/PDF pictures) ----

/** Builds the URL to fetch one image file extracted during text processing.
 * `imageName` is the basename from `Block.image_path` (e.g. the last segment
 * of "images/ab12cd34ef56.jpg" — just "ab12cd34ef56.jpg"), extracted by
 * `docImageUrl(docId, block.image_path)`. The endpoint (`GET
 * /api/docs/{id}/images/{name}`) performs path validation on the name. */
export function docImageUrl(docId: string, imagePath: string | null | undefined): string | null {
  if (!imagePath) return null;
  const name = imagePath.split("/").pop();
  if (!name) return null;
  return `/api/docs/${docId}/images/${name}`;
}

/** Just the URL -- point an `<img>` straight at it (same pattern as
 * `enginePreviewUrl`/`exportDownloadUrl`), don't fetch-and-blob it. 404s
 * (no cover) are handled by the `<img>`'s own `onError` in `Library.tsx`. */
export function docCoverUrl(docId: string, version?: number | null): string {
  const base = `/api/docs/${encodeURIComponent(docId)}/cover`;
  return version != null ? `${base}?v=${version}` : base;
}

// ---- M3: audio ----

/** Speed is quantized to 0.1 and rendered as "1.0"/"1.5" in URLs/paths
 * (per the pinned contract). */
export function formatSpeed(speed: number): string {
  return speed.toFixed(1);
}

export interface AudioSettingsKey {
  e: string;
  v: string;
  s: number | string;
}

/** The speed every audio/timing fetch requests, regardless of what a
 * document is actually configured to play at (M8). Playback speed is the
 * media element's own `playbackRate` (M10.3 -- see
 * `player/MediaElementEngine.ts`), so one cached copy serves every speed,
 * which is what collapses the `(engine, voice, speed)` cache key down to
 * just `(engine, voice)` for every consumer. */
export const PLAYBACK_AUDIO_SPEED = 1.0;

/** Builds the (cacheable, query-param-addressed) URL for a chunk's audio or
 * timing sidecar. `e`/`v` are REQUIRED per the contract; `s` is ALWAYS
 * `PLAYBACK_AUDIO_SPEED` ("1.0") regardless of `settings.s` -- see that
 * constant's docstring. `settings.s` is still accepted (kept on
 * `AudioSettingsKey`/callers' settings keys for other purposes, e.g. the UI
 * showing the document's configured speed) but deliberately unused here.
 *
 * `ext: "webm"` is the M10.1 route (`GET .../audio/{chunk}.webm`) --
 * MediaSource-compatible WebM/Opus, what `Prefetcher` fetches for playback
 * since M10.3 (client-side speed is now `element.playbackRate`, not a
 * re-encode, so there's exactly one cached copy either way). `"opus"` is
 * kept for `services/export.py`'s desktop-download path. */
export function audioUrl(
  docId: string,
  chunkId: string,
  settings: AudioSettingsKey,
  ext: "opus" | "webm" | "json",
): string {
  void settings.s;
  const params = new URLSearchParams({ e: settings.e, v: settings.v, s: formatSpeed(PLAYBACK_AUDIO_SPEED) });
  return `/api/docs/${docId}/audio/${chunkId}.${ext}?${params.toString()}`;
}

export interface ChunkDurationsResponse {
  base_speed: number;
  durations: (number | null)[];
  /** Seconds of audio this engine makes per second on this computer; null
   * until it has made some. */
  synth_speed_x?: number | null;
}

/** Fetches real chunk durations (base speed) for a document and engine/voice.
 * Returns durations indexed by chunk index, with null for chunks not yet
 * synthesized. */
export function getChunkDurations(
  docId: string,
  engineId: string,
  voiceId: string,
): Promise<ChunkDurationsResponse> {
  const params = new URLSearchParams({ e: engineId, v: voiceId });
  return request<ChunkDurationsResponse>(
    `/api/docs/${docId}/audio/durations?${params.toString()}`,
  );
}

// ---- M3: synthesis control ----

export function postSynthesisPriority(
  docId: string,
  chunkIds: string[],
): Promise<SynthesisPriorityResponse> {
  return request<SynthesisPriorityResponse>(`/api/docs/${docId}/synthesis/priority`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ chunk_ids: chunkIds }),
  });
}

/** A stretch of the book in one voice; `end_index` is the part after it. */
export interface VoiceSegment {
  engine_id: string;
  voice_id: string;
  first_chunk_id: string;
  last_chunk_id: string;
  first_index: number;
  end_index: number;
  parts: number;
  /** Still being made in this voice; the old audio plays until then. */
  to_make: number;
}

export interface MixedVoices {
  kept: { engine_id: string; voice_id: string; parts: number }[];
  total_parts: number;
  segments: VoiceSegment[];
  /** Indexes of the parts still being made in another voice. */
  waiting: number[];
  /** Which part plays in which voice, to compare; null = one voice. */
  mix_id: string | null;
  /** What has to be made to have the whole book in its own voice. */
  remake_parts: number;
  remake_seconds: number;
  error?: string | null;
}

/** Which parts of the book play in which voice (#161). */
export function getMixedVoices(docId: string): Promise<MixedVoices> {
  return request<MixedVoices>(`/api/docs/${docId}/mixed-voices`);
}

/** The whole book in its own voice again. */
export function setOneVoice(docId: string): Promise<MixedVoices> {
  return request<MixedVoices>(`/api/docs/${docId}/mixed-voices`, { method: "DELETE" });
}

/** Gives a stretch another voice, made in the background; null = the book's
 * own voice again. */
export function setVoiceRange(
  docId: string,
  range: { first_chunk_id: string; last_chunk_id: string },
  voice: { engine_id: string; voice_id: string } | null,
): Promise<MixedVoices> {
  return request<MixedVoices>(`/api/docs/${docId}/mixed-voices/range`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ first_chunk_id: range.first_chunk_id, last_chunk_id: range.last_chunk_id, ...voice }),
  });
}

export function postSynthesisPause(docId: string): Promise<{ paused: boolean }> {
  return request(`/api/docs/${docId}/synthesis/pause`, { method: "POST" });
}

export function postSynthesisResume(docId: string): Promise<{ paused: boolean }> {
  return request(`/api/docs/${docId}/synthesis/resume`, { method: "POST" });
}

// ---- M3: engines ----

export function listEngines(): Promise<Engine[]> {
  return request<Engine[]>("/api/engines");
}

/** Live VRAM-governor numbers (see `EngineManager.vram_status` /
 * `GET /api/gpu` in the API) — polled by `SettingsDialog`'s GPU section
 * while it's open. */
export function getGpuStatus(): Promise<GpuStatus> {
  return request<GpuStatus>("/api/gpu");
}

/** Automatic engine pool state (`GET /api/engines/pool`). */
export function getEnginePool(): Promise<EnginePool> {
  return request<EnginePool>("/api/engines/pool");
}

export function deleteVoice(engineId: string, voiceId: string): Promise<void> {
  return request<void>(`/api/engines/${engineId}/voices/${encodeURIComponent(voiceId)}`, {
    method: "DELETE",
  });
}

export function createBlend(
  engineId: string,
  name: string,
  components: BlendComponent[],
): Promise<EngineVoice> {
  return request<EngineVoice>(`/api/engines/${engineId}/voices/blends`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ name, components }),
  });
}

/** Makes one take of a voice that fits `description`. Takes a while: about as
 * long as the take itself, plus loading the model the first time. */
export function makeDesignTake(engineId: string, description: string, language: string): Promise<DesignTake> {
  return request<DesignTake>(`/api/engines/${engineId}/voices/designs/takes`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ description, language }),
  });
}

export function saveDesign(engineId: string, takeId: string, name: string): Promise<EngineVoice> {
  return request<EngineVoice>(`/api/engines/${engineId}/voices/designs`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ take_id: takeId, name }),
  });
}

/** A voice that sounds like the person in `file` (audio or video). */
export function cloneVoice(engineId: string, file: File, name: string, language: string): Promise<EngineVoice> {
  const form = new FormData();
  form.append("file", file);
  form.append("name", name);
  form.append("language", language);
  return request<EngineVoice>(`/api/engines/${engineId}/voices/clones`, { method: "POST", body: form });
}

export function paceVoice(engineId: string, name: string, voice: string, pace: Pace): Promise<EngineVoice> {
  return request<EngineVoice>(`/api/engines/${engineId}/voices/paces`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ name, voice, pace }),
  });
}

/** Loads a voice model ahead of time, if that doesn't unload another one. */
export async function preloadEngine(engineId: string): Promise<void> {
  await request(`/api/engines/${engineId}/load?if_room=true`, { method: "POST" });
}

/** How a voice would sound, before it is saved: a sample as base64 WAV. */
async function tryVoice(engineId: string, kind: string, init: RequestInit): Promise<string> {
  const r = await request<{ audio_wav_b64: string }>(`/api/engines/${engineId}/voices/${kind}/try`, {
    method: "POST",
    ...init,
  });
  return r.audio_wav_b64;
}

const json = (body: unknown): RequestInit => ({
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

export function tryBlend(engineId: string, components: BlendComponent[]): Promise<string> {
  return tryVoice(engineId, "blends", json({ components }));
}

export function tryClone(engineId: string, file: File, language: string): Promise<string> {
  const form = new FormData();
  form.append("file", file);
  form.append("language", language);
  return tryVoice(engineId, "clones", { body: form });
}

export function tryPace(engineId: string, voice: string, pace: Pace): Promise<string> {
  return tryVoice(engineId, "paces", json({ voice, pace }));
}

export function enginePreviewUrl(engineId: string, voiceId: string): string {
  return `/api/engines/${engineId}/voices/${encodeURIComponent(voiceId)}/preview.opus`;
}

// ---- M4: export ----

/** `resumed_from` is `null` when the plan couldn't be computed upfront (a
 * genuinely fresh job then reports `done: 0` via its own first progress
 * snapshot instead) -- see `POST /api/docs/{id}/exports` in
 * `routers/exports.py`. */
export function createExport(
  docId: string,
  body: ExportRequest,
): Promise<{ job_id: string; resumed_from: ResumedFrom | null }> {
  return request<{ job_id: string; resumed_from: ResumedFrom | null }>(`/api/docs/${docId}/exports`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function getJob(jobId: string): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}`);
}

/** Includes exports of selected chapters, which the api leaves out by default. */
export function listExports(docId: string): Promise<ExportListItem[]> {
  return request<ExportListItem[]>(`/api/docs/${docId}/exports?partial=true`);
}

export async function deleteExport(jobId: string): Promise<void> {
  await request<void>(`/api/exports/${jobId}`, { method: "DELETE" });
}

export async function cancelExport(jobId: string): Promise<void> {
  await request<void>(`/api/exports/${jobId}/cancel`, { method: "POST" });
}

// ---- App-level settings ----

export function getSettings(): Promise<Settings> {
  return request<Settings>("/api/settings");
}

export function updateSettings(update: SettingsUpdate): Promise<Settings> {
  return request<Settings>("/api/settings", {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(update),
  });
}

// ---- Voice models (ADR 0038) ----

export function listModels(): Promise<VoiceModel[]> {
  return request<VoiceModel[]>("/api/models");
}

/** Downloads a voice model (`enabled: true`), or cancels its download
 * (`false`). There is no on/off: a downloaded model's engine runs only
 * while something needs it (ADR 0038). */
export function setModelEnabled(id: string, enabled: boolean): Promise<VoiceModel[]> {
  return request<VoiceModel[]>(`/api/models/${encodeURIComponent(id)}`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
}

/** Deletes a voice model's download (refused while it is in use). */
export function removeModelDownload(id: string): Promise<VoiceModel[]> {
  return request<VoiceModel[]>(`/api/models/${encodeURIComponent(id)}/download`, { method: "DELETE" });
}

// ---- Library folder auto-import ("sync") ----

/** `POST /api/library/sync` -- scans the configured library folder and
 * imports every not-yet-imported PDF/EPUB it finds (Settings' "Rescan now"
 * button and its post-save sync, both in `SettingsDialog.tsx`). A 400
 * (library not configured/not resolvable) surfaces via the thrown
 * `ApiError`'s `.message` (the server's `detail`), same as every other
 * endpoint here. */
export function syncLibrary(): Promise<LibrarySyncResult> {
  return request<LibrarySyncResult>("/api/library/sync", { method: "POST" });
}

/** `GET /api/library/status` -- whether the last sync could reach the
 * library folder (a network share that stopped answering can't, #251). The
 * `library.status` event says when it changes. */
export function getLibraryStatus(): Promise<LibraryStatus> {
  return request<LibraryStatus>("/api/library/status");
}

/** `GET /api/library/tidy` -- what naming the books in the library folder
 * after their titles would rename. The `library.tidy` event says it may have changed. */
export function getLibraryTidy(): Promise<LibraryTidy> {
  return request<LibraryTidy>("/api/library/tidy");
}

/** Renames them, and new books from now on. */
export function tidyLibrary(): Promise<LibraryTidyResult> {
  return request<LibraryTidyResult>("/api/library/tidy", { method: "POST" });
}

/** Puts every old name back and turns tidying off. Counts files, not books. */
export function undoLibraryTidy(): Promise<LibraryTidyResult> {
  return request<LibraryTidyResult>("/api/library/tidy/undo", { method: "POST" });
}

export function getLibraryFiles(): Promise<LibraryFilesStatus> {
  return request<LibraryFilesStatus>("/api/library/files");
}

/** The same three for a folder per collection (ADR 52). */
export function getCollectionFolders(): Promise<LibraryTidy> {
  return request<LibraryTidy>("/api/library/collection-folders");
}

export function applyCollectionFolders(): Promise<LibraryTidyResult> {
  return request<LibraryTidyResult>("/api/library/collection-folders", { method: "POST" });
}

export function undoCollectionFolders(): Promise<LibraryTidyResult> {
  return request<LibraryTidyResult>("/api/library/collection-folders/undo", { method: "POST" });
}

// ---- Synthesis coverage ----

/** Fetches how much of a document has been synthesized (base speed 1.0),
 * for the doc's current engine/voice by default -- pass `engineId`/
 * `voiceId` to check a specific (engine, voice) pair instead (e.g. after
 * switching voices, before the doc row's own fields have caught up). */
export function getSynthesisProgress(
  docId: string,
  engineId?: string | null,
  voiceId?: string | null,
): Promise<SynthesisProgress> {
  const params = new URLSearchParams();
  if (engineId) params.set("e", engineId);
  if (voiceId) params.set("v", voiceId);
  const qs = params.toString();
  return request<SynthesisProgress>(`/api/docs/${docId}/synthesis${qs ? `?${qs}` : ""}`);
}

// ---- M11: the explicit generation queue ----
// See `api/types.ts`'s `GenerationState`/`GenerationItem` docstrings and
// `apps/api/app/routers/generation.py` -- every mutation below returns the
// full fresh `GenerationState`, so callers (the store's `enqueueGeneration`/
// `dequeueGeneration`/`reorderGeneration`) never issue a follow-up GET.

export function getGeneration(): Promise<GenerationState> {
  return request<GenerationState>("/api/generation");
}

/** `position` omitted appends to the end of the queue; `0` means "generate
 * this next" (the API shifts everything else down). Re-enqueuing an
 * already-queued doc with no `position` leaves its place alone -- see
 * `services/generation.py::enqueue`'s idempotency note. */
export function enqueueGeneration(
  docId: string,
  position?: number | null,
  /** true: only from the reading position on; false: the whole book; left
   * out: the whole book, or as it was for one already in the queue. */
  fromPosition?: boolean,
): Promise<GenerationState> {
  const body: { doc_id: string; position?: number | null; from_position?: boolean } = { doc_id: docId };
  if (position !== undefined) body.position = position;
  if (fromPosition !== undefined) body.from_position = fromPosition;
  return request<GenerationState>("/api/generation/queue", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Queue several books at once; `position` null appends, `0` puts them first. */
export function enqueueGenerationBatch(docIds: string[], position: number | null): Promise<GenerationState> {
  return request<GenerationState>("/api/generation/queue/batch", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ doc_ids: docIds, position }),
  });
}

/** "Pause all" / "Resume" for background downloads (playback still synthesizes). */
export function setDownloadsPaused(paused: boolean): Promise<GenerationState> {
  return request<GenerationState>("/api/generation/paused", {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ paused }),
  });
}

/** "Prepare now": first in the queue, also before the book being listened to
 * (that one keeps its buffer). */
export function prepareGenerationNow(docId: string): Promise<GenerationState> {
  return request<GenerationState>(`/api/generation/now/${encodeURIComponent(docId)}`, { method: "POST" });
}

export function dequeueGeneration(docId: string): Promise<GenerationState> {
  return request<GenerationState>(`/api/generation/queue/${encodeURIComponent(docId)}`, {
    method: "DELETE",
  });
}

/** Full reorder (the panel's ↑/↓ controls) -- ids not currently queued are
 * ignored server-side, and currently-queued ids left out of `docIds` keep
 * their relative order at the end (see `services/generation.py::reorder`). */
/** "Retry": re-arms the book's failed parts. */
export function retryGeneration(docId: string): Promise<GenerationState> {
  return request<GenerationState>(`/api/generation/retry/${encodeURIComponent(docId)}`, { method: "POST" });
}

/** The parts of a book that gave up, with their stored error text. */
export function getSynthesisFailures(docId: string): Promise<FailedPart[]> {
  return request<FailedPart[]>(`/api/docs/${encodeURIComponent(docId)}/synthesis/failures`);
}

export function getLogsLocation(): Promise<LogsLocation> {
  return request<LogsLocation>("/api/logs/location");
}

export function reorderGeneration(docIds: string[]): Promise<GenerationState> {
  return request<GenerationState>("/api/generation/order", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ doc_ids: docIds }),
  });
}

export function getStorageAudio(): Promise<StorageAudio> {
  return request<StorageAudio>("/api/storage/audio");
}

export function getStorageLocations(): Promise<StorageLocations> {
  return request<StorageLocations>("/api/storage/locations");
}

/** The mounted drives no audio is kept on yet. */
export function getStorageDrives(): Promise<StorageDrive[]> {
  return request<StorageDrive[]>("/api/storage/drives");
}

/** `path`: a folder, or a whole drive (Kotoba then makes its own folder on it). */
export function addStorageLocation(path: string): Promise<StorageLocations> {
  return request<StorageLocations>("/api/storage/locations", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ path }) });
}

export function setDefaultStorageLocation(id: string): Promise<StorageLocations> {
  return request<StorageLocations>(`/api/storage/locations/${encodeURIComponent(id)}/default`, { method: "PUT" });
}

/** `forget`: a drive that won't come back; its books lose their audio. */
export function removeStorageLocation(id: string, forget = false): Promise<StorageLocations> {
  return request<StorageLocations>(`/api/storage/locations/${encodeURIComponent(id)}${forget ? "?forget=true" : ""}`, { method: "DELETE" });
}

/** Moves the books' audio and exports there, in the background. `allFrom`:
 * with every book on that location, also those in the Trash. */
export function moveAudio(docIds: string[], to: string, allFrom?: string): Promise<StorageLocations> {
  return request<StorageLocations>("/api/storage/moves", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify({ doc_ids: docIds, to, all_from: allFrom }) });
}

export async function cancelAudioMove(docId: string): Promise<void> {
  await request<void>(`/api/storage/moves/${encodeURIComponent(docId)}`, { method: "DELETE" });
}

/** 409 (ApiError.status) while the doc is playing. */
export async function deleteDocAudio(docId: string): Promise<void> {
  await request<void>(`/api/docs/${encodeURIComponent(docId)}/audio`, { method: "DELETE" });
}

/** Deletes the audio the book doesn't play. 409 while it is exported or
 * parts are being made in another voice. */
export async function deleteUnusedAudio(docId: string): Promise<void> {
  await request<void>(`/api/docs/${encodeURIComponent(docId)}/audio/unused`, { method: "DELETE" });
}

export function getPhoneNowPlaying(): Promise<NowPlaying | null> {
  return request<NowPlaying | null>("/api/phone/now-playing");
}

export function getPhoneRemoteStatus(): Promise<PhoneRemoteStatus> {
  return request<PhoneRemoteStatus>("/api/phone/remote-status");
}

/** Queues a command for the phone's player. 409 (`ApiError.status`) when no
 * phone has the remote stream open. */
export async function postPhoneCommand(command: ConnectCommand): Promise<void> {
  await request<unknown>("/api/phone/command", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(command),
  });
}

/** The desktop web player's own state, for the phone's remote. */
export async function putDesktopNowPlaying(state: DesktopPlaybackState): Promise<void> {
  await request<unknown>("/api/desktop/now-playing", {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(state),
  });
}

export async function deleteDesktopNowPlaying(opts?: { keepalive?: boolean }): Promise<void> {
  await request<unknown>("/api/desktop/now-playing", { method: "DELETE", keepalive: opts?.keepalive });
}

// ---- Bookmarks and notes ----

export function listBookmarks(docId: string): Promise<Bookmark[]> {
  return request<Bookmark[]>(`/api/docs/${docId}/bookmarks`);
}

export function createBookmark(docId: string, body: BookmarkCreate): Promise<Bookmark> {
  return request<Bookmark>(`/api/docs/${docId}/bookmarks`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function updateBookmark(id: string, update: { note: string | null }): Promise<Bookmark> {
  return request<Bookmark>(`/api/bookmarks/${id}`, {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(update),
  });
}

export async function deleteBookmark(id: string): Promise<void> {
  await request<void>(`/api/bookmarks/${id}`, { method: "DELETE" });
}

// ---- Listening stats ----

export async function postListeningSession(
  body: ListeningSessionPayload,
  opts?: { keepalive?: boolean },
): Promise<void> {
  await request<unknown>("/api/stats/sessions", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
    keepalive: opts?.keepalive,
  });
}

/** `from`/`to`: inclusive local days (YYYY-MM-DD). Days are bucketed in the
 * browser's time zone. */
export function getStats(from: string, to: string): Promise<Stats> {
  const tz = -new Date().getTimezoneOffset();
  return request<Stats>(`/api/stats?from=${from}&to=${to}&tz_offset=${tz}`);
}

export async function clearListeningHistory(): Promise<void> {
  await request<void>("/api/stats", { method: "DELETE" });
}

// ---- Backup (started through the desktop bridge, see lib/desktop.ts) ----

export function getBackupEstimate(): Promise<BackupEstimate> {
  return request<BackupEstimate>("/api/backup/estimate");
}

export function getBackupStatus(): Promise<BackupStatus> {
  return request<BackupStatus>("/api/backup/status");
}

/** Stops a running backup or restore, or forgets a prepared one. */
export function cancelBackup(): Promise<BackupStatus> {
  return request<BackupStatus>("/api/backup/cancel", { method: "POST" });
}
