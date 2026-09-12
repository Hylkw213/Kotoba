/** Typed fetch wrappers for the M2 `/api/docs` endpoints, plus the M3
 * audio/engine/synthesis endpoints (see the pinned M3 API contract). */

import type {
  Document,
  DocumentSettingsUpdate,
  DocumentText,
  ChunksResponse,
  Engine,
  ExportRequest,
  Job,
  PositionUpdate,
  SynthesisPriorityResponse,
} from "./types";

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

export function enginePreviewUrl(engineId: string, voiceId: string): string {
  return `/api/engines/${engineId}/voices/${encodeURIComponent(voiceId)}/preview.opus`;
}

// ---- M4: export ----

export function createExport(docId: string, body: ExportRequest): Promise<{ job_id: string }> {
  return request<{ job_id: string }>(`/api/docs/${docId}/exports`, {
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
