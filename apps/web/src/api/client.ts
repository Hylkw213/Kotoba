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
  GenerationState,
  GpuStatus,
  Job,
  LibrarySyncResult,
  PositionUpdate,
  Settings,
  SettingsUpdate,
  SynthesisPriorityResponse,
  SynthesisProgress,
  LibraryBackgroundSynthesisResult,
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

export function listTrash(): Promise<Document[]> {
  return request<Document[]>("/api/docs/trash");
}

export function restoreDocument(id: string): Promise<Document> {
  return request<Document>(`/api/docs/${id}/restore`, { method: "POST" });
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
    body: JSON.stringify(update),
    keepalive: opts?.keepalive,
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
 * `enginePreviewUrl`/`exportDownloadUrl`), don't fetch-and-blob it. 404s
 * (no cover) are handled by the `<img>`'s own `onError` in `Library.tsx`. */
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

/** The speed every audio/timing fetch requests, regardless of what a
 * document is actually configured to play at (M8). Client-side
 * time-stretch (`player/timeStretch.ts`, applied in `Prefetcher`'s decode
 * step) produces every other speed from this one cached copy, which is
 * what collapses the `(engine, voice, speed)` cache key down to just
 * `(engine, voice)` for every consumer -- `Prefetcher` here, and
 * `mobile/offline/download.ts`'s `tripleFromDocument`/`chunkAudioPaths`,
 * which read this constant directly (via `chunkAudioPaths` calling
 * `audioUrl` below) so a download's cache key can never drift from what
 * `audioUrl` itself requests. */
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
 * kept for `services/export.py`'s desktop-download path and
 * `mobile/offline/download.ts` (still caching `.opus` until M10.4 moves the
 * download manager to `.webm` too -- see that file's `tripleFromDocument`). */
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

/** Flips `background_synthesis` for every ready library-imported document
 * ("Generate all" / "Stop all" in the Library tab); per-book use
 * `updateDocumentSettings(id, { background_synthesis })`. */
export function postLibraryBackgroundSynthesis(
  enabled: boolean,
): Promise<LibraryBackgroundSynthesisResult> {
  return request<LibraryBackgroundSynthesisResult>("/api/library/background-synthesis", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ enabled }),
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

// ---- Library folder auto-import ("sync") ----

/** `POST /api/library/sync` -- scans the configured library folder and
 * imports every not-yet-imported PDF/EPUB it finds (see `LibraryTab.tsx`'s
 * "Rescan folder" button and `SettingsDialog.tsx`'s post-save sync). A 400
 * (library not configured/not resolvable) surfaces via the thrown
 * `ApiError`'s `.message` (the server's `detail`), same as every other
 * endpoint here. */
export function syncLibrary(): Promise<LibrarySyncResult> {
  return request<LibrarySyncResult>("/api/library/sync", { method: "POST" });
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
export function enqueueGeneration(docId: string, position?: number | null): Promise<GenerationState> {
  const body: { doc_id: string; position?: number | null } = { doc_id: docId };
  if (position !== undefined) body.position = position;
  return request<GenerationState>("/api/generation/queue", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function dequeueGeneration(docId: string): Promise<GenerationState> {
  return request<GenerationState>(`/api/generation/queue/${encodeURIComponent(docId)}`, {
    method: "DELETE",
  });
}

/** Full reorder (the panel's ↑/↓ controls) -- ids not currently queued are
 * ignored server-side, and currently-queued ids left out of `docIds` keep
 * their relative order at the end (see `services/generation.py::reorder`). */
export function reorderGeneration(docIds: string[]): Promise<GenerationState> {
  return request<GenerationState>("/api/generation/order", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ doc_ids: docIds }),
  });
}
