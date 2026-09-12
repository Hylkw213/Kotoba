/** Typed fetch wrappers for the M2 `/api/docs` endpoints. */

import type {
  Document,
  DocumentSettingsUpdate,
  DocumentText,
  ChunksResponse,
  PositionUpdate,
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
  return (await res.json()) as T;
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
