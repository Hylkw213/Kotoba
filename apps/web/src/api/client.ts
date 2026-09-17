/** Typed fetch wrappers for the M2 `/api/docs` endpoints, plus the M3
 * audio/engine/synthesis endpoints (see the pinned M3 API contract). */

import type {
  Document,
  DocumentSettingsUpdate,
  DocumentText,
  ChunksResponse,
  Engine,
  EngineVoice,
  ExportRequest,
  GpuStatus,
  Job,
  LibraryBooksResponse,
  PositionUpdate,
  Settings,
  SettingsUpdate,
  SynthesisPriorityResponse,
  SynthesisProgress,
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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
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
  try {
    const text = await res.text();
    return text ? (JSON.parse(text) as T) : (undefined as T);
  } catch {
    return undefined as T;
  }
}

export async function uploadDocument(file: File): Promise<Document> {
  const form = new FormData();
  form.append("file", file);
  return request<Document>("/api/docs", { method: "POST", body: form });
}

export function listDocuments(): Promise<Document[]> {
  return request<Document[]>("/api/docs");
}

export function getDocument(id: string): Promise<Document> {
  return request<Document>(`/api/docs/${id}`);
}

export async function deleteDocument(id: string): Promise<void> {
  await request<void>(`/api/docs/${id}`, { method: "DELETE" });
}

export function getDocumentText(id: string): Promise<DocumentText> {
  return request<DocumentText>(`/api/docs/${id}/text`);
}

export function getDocumentChunks(id: string): Promise<ChunksResponse> {
  return request<ChunksResponse>(`/api/docs/${id}/chunks`);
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

export function updateDocumentPosition(id: string, update: PositionUpdate): Promise<Document> {
  return request<Document>(`/api/docs/${id}/position`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(update),
  });
}

/** Re-runs text extraction against a document's already-stored source PDF
 * (same worker-pool path as upload) -- rebuilds chapters/blocks after a
 * `textpipe` improvement without losing settings/position/cached audio.
 * Returns the document with `status: "extracting"` already set (the API
 * flips it synchronously before this resolves); 409 if it's already
 * extracting. Live `extract.progress`/`extract.done`/`extract.failed`
 * updates arrive over SSE, same as the initial upload. */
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
 * `libraryCoverUrl`), don't fetch-and-blob it. 404s (no cover) are handled
 * by the `<img>`'s own `onError` in `Library.tsx`. */
export function docCoverUrl(docId: string): string {
  return `/api/docs/${encodeURIComponent(docId)}/cover`;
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

/** Builds the (cacheable, query-param-addressed) URL for a chunk's audio or
 * timing sidecar. `e`/`v`/`s` are REQUIRED per the contract. */
export function audioUrl(
  docId: string,
  chunkId: string,
  settings: AudioSettingsKey,
  ext: "opus" | "json",
): string {
  const s = typeof settings.s === "number" ? formatSpeed(settings.s) : settings.s;
  const params = new URLSearchParams({ e: settings.e, v: settings.v, s });
  return `/api/docs/${docId}/audio/${chunkId}.${ext}?${params.toString()}`;
}

export interface ChunkDurationsResponse {
  base_speed: number;
  durations: (number | null)[];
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

export function loadEngine(id: string): Promise<void> {
  return request<void>(`/api/engines/${id}/load`, { method: "POST" });
}

export function unloadEngine(id: string): Promise<void> {
  return request<void>(`/api/engines/${id}/unload`, { method: "POST" });
}

/** Live VRAM-governor numbers (see `EngineManager.vram_status` /
 * `GET /api/gpu` in the API) — polled by `SettingsDialog`'s GPU section
 * while it's open. */
export function getGpuStatus(): Promise<GpuStatus> {
  return request<GpuStatus>("/api/gpu");
}

export function enginePreviewUrl(engineId: string, voiceId: string): string {
  return `/api/engines/${engineId}/voices/${encodeURIComponent(voiceId)}/preview.opus`;
}

/** Uploads a 5-15s reference clip as a new voice (reference-clip engines
 * only — Chatterbox/TADA; 400 for preset engines). Returns the created
 * `EngineVoice`; the engine list itself refreshes via the `engine.status`
 * SSE event the API publishes right after (see `applyEngineStatus`). */
export function uploadVoice(engineId: string, file: File | Blob, name: string): Promise<EngineVoice> {
  const form = new FormData();
  const filename = file instanceof File ? file.name : "recording.webm";
  form.append("file", file, filename);
  form.append("name", name);
  return request<EngineVoice>(`/api/engines/${engineId}/voices`, { method: "POST", body: form });
}

export async function deleteVoice(engineId: string, voiceId: string): Promise<void> {
  await request<void>(`/api/engines/${engineId}/voices/${encodeURIComponent(voiceId)}`, {
    method: "DELETE",
  });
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

export function exportDownloadUrl(jobId: string): string {
  return `/api/exports/${jobId}/download`;
}

export function listExports(docId: string): Promise<ExportListItem[]> {
  return request<ExportListItem[]>(`/api/docs/${docId}/exports`);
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

// ---- Local library folder import ----

/** `LibraryBook.id` is a relative file path and MAY contain `/` (e.g.
 * "Sub/Folder/Book.epub") -- encoding the whole id as one path segment
 * would turn those into literal `%2F`, which the backend's `:path` route
 * does NOT decode back to a slash, so the request 404s. Encode each
 * segment individually instead and rejoin with `/`, which both URL
 * builders below share so this can't drift between them. */
export function encodeLibraryBookId(id: string): string {
  return id.split("/").map(encodeURIComponent).join("/");
}

/** `GET /api/library/books` -- `q` is an optional search string; `limit`/
 * `offset` page through results (defaults 100/0, same as the API). A 400
 * (library not configured/not resolvable) surfaces via the thrown
 * `ApiError`'s `.message` (the server's `detail`), same as every other
 * endpoint here -- `LibraryFolder.tsx` shows it with a link to Settings. */
export function getLibraryBooks(params: {
  q?: string;
  limit?: number;
  offset?: number;
}): Promise<LibraryBooksResponse> {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.limit != null) qs.set("limit", String(params.limit));
  if (params.offset != null) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return request<LibraryBooksResponse>(`/api/library/books${query ? `?${query}` : ""}`);
}

/** Just the URL -- point an `<img>` straight at it (same pattern as
 * `enginePreviewUrl`/`exportDownloadUrl`/`docCoverUrl`), don't
 * fetch-and-blob it. 404s (no cover) are handled by the `<img>`'s own
 * `onError` in `LibraryFolder.tsx`. */
export function libraryCoverUrl(bookId: string): string {
  return `/api/library/books/${encodeLibraryBookId(bookId)}/cover`;
}

/** `POST /api/library/books/{id}/import` -- returns the created `Document`
 * (identical shape to `uploadDocument`'s). A 409 ("already imported") and
 * a 400 both surface via the thrown `ApiError`, same convention as every
 * other mutating call here -- `LibraryFolder.tsx` treats a 409
 * specifically as success-ish (the doc already exists) by checking
 * `err.status === 409`. */
export function importLibraryBook(bookId: string): Promise<Document> {
  return request<Document>(`/api/library/books/${encodeLibraryBookId(bookId)}/import`, {
    method: "POST",
  });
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
