/** Reader state: library, current doc, its text/chunks, settings/position,
 * and extraction progress. SSE wiring lives in components (see
 * `components/Upload.tsx`/`Reader.tsx`); the store just exposes plain
 * actions those subscriptions call into, which keeps the store trivially
 * testable without a real EventSource.
 */

import { create } from "zustand";
import * as api from "../api/client";
import type {
  Chunk,
  ChunkAudioStatus,
  Document,
  DocumentSettingsUpdate,
  DocumentText,
  Engine,
  EngineStatusEvent,
  PositionUpdate,
} from "../api/types";

export interface ExtractionProgress {
  stage: string;
  pct: number | null;
}

export interface ReaderState {
  documents: Document[];
  currentDocId: string | null;
  currentDoc: Document | null;
  text: DocumentText | null;
  chunks: Chunk[];
  readiness: Record<string, ChunkAudioStatus>;
  currentChapterId: string | null;
  extraction: ExtractionProgress | null;
  engines: Engine[];
  libraryLoading: boolean;
  docLoading: boolean;
  error: string | null;

  loadLibrary: () => Promise<void>;
  uploadAndTrack: (file: File) => Promise<Document>;
  openDocument: (id: string) => Promise<void>;
  closeDocument: () => void;
  removeDocument: (id: string) => Promise<void>;
  setCurrentChapter: (chapterId: string) => void;
  updateSettings: (update: DocumentSettingsUpdate) => Promise<void>;
  updatePosition: (update: PositionUpdate) => Promise<void>;

  onExtractProgress: (docId: string, stage: string, pct: number | null) => void;
  onExtractDone: (docId: string) => Promise<void>;
  onExtractFailed: (docId: string, error: string | null) => void;
  loadEngines: () => Promise<void>;
  applyEngineStatus: (evt: EngineStatusEvent) => void;
}

export const useReaderStore = create<ReaderState>((set, get) => ({
  documents: [],
  currentDocId: null,
  currentDoc: null,
  text: null,
  chunks: [],
  readiness: {},
  currentChapterId: null,
  extraction: null,
  engines: [],
  libraryLoading: false,
  docLoading: false,
  error: null,

  loadLibrary: async () => {
    set({ libraryLoading: true, error: null });
    try {
      const documents = await api.listDocuments();
      set({ documents, libraryLoading: false });
    } catch (err) {
      set({ error: String(err), libraryLoading: false });
    }
  },

  uploadAndTrack: async (file: File) => {
    const doc = await api.uploadDocument(file);
    set((s) => ({ documents: [doc, ...s.documents] }));
    return doc;
  },

  openDocument: async (id: string) => {
    set({ docLoading: true, error: null, currentDocId: id, currentDoc: null, text: null, chunks: [] });
    try {
      const doc = await api.getDocument(id);
      set({ currentDoc: doc });
      if (doc.status === "ready") {
        const [text, chunksResp] = await Promise.all([
          api.getDocumentText(id),
          api.getDocumentChunks(id),
        ]);
        set({
          text,
          chunks: chunksResp.chunks,
          readiness: chunksResp.readiness,
          currentChapterId: text.chapters[0]?.id ?? null,
          docLoading: false,
        });
      } else {
        set({ docLoading: false });
      }
    } catch (err) {
      set({ error: String(err), docLoading: false });
    }
  },

  closeDocument: () => {
    set({
      currentDocId: null,
      currentDoc: null,
      text: null,
      chunks: [],
      readiness: {},
      currentChapterId: null,
      extraction: null,
    });
  },

  removeDocument: async (id: string) => {
    await api.deleteDocument(id);
    set((s) => ({
      documents: s.documents.filter((d) => d.id !== id),
      ...(s.currentDocId === id
        ? {
            currentDocId: null,
            currentDoc: null,
            text: null,
            chunks: [],
            readiness: {},
            currentChapterId: null,
            extraction: null,
          }
        : {}),
    }));
  },

  setCurrentChapter: (chapterId: string) => set({ currentChapterId: chapterId }),

  updateSettings: async (update: DocumentSettingsUpdate) => {
    const id = get().currentDocId;
    if (!id) return;
    const doc = await api.updateDocumentSettings(id, update);
    set((s) => ({
      currentDoc: doc,
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
    }));
  },

  updatePosition: async (update: PositionUpdate) => {
    const id = get().currentDocId;
    if (!id) return;
    const doc = await api.updateDocumentPosition(id, update);
    set((s) => ({
      currentDoc: doc,
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
    }));
  },

  onExtractProgress: (docId: string, stage: string, pct: number | null) => {
    if (get().currentDocId !== docId) return;
    set({ extraction: { stage, pct } });
  },

  onExtractDone: async (docId: string) => {
    set((s) => ({
      documents: s.documents.map((d) => (d.id === docId ? { ...d, status: "ready" } : d)),
    }));
    if (get().currentDocId === docId) {
      set({ extraction: null });
      await get().openDocument(docId);
    }
  },

  onExtractFailed: (docId: string, error: string | null) => {
    set((s) => ({
      documents: s.documents.map((d) =>
        d.id === docId ? { ...d, status: "failed", error } : d,
      ),
      ...(s.currentDocId === docId
        ? { extraction: null, currentDoc: s.currentDoc ? { ...s.currentDoc, status: "failed", error } : s.currentDoc }
        : {}),
    }));
  },

  loadEngines: async () => {
    try {
      const engines = await api.listEngines();
      set({ engines });
    } catch (err) {
      set({ error: String(err) });
    }
  },

  /** Merges a single-engine SSE `engine.status` update into the engine
   * list fetched via `GET /api/engines` (by `engine_id`); if it arrives
   * before that fetch completes, inserts a minimal stub so the UI still
   * has something to show. */
  applyEngineStatus: (evt: EngineStatusEvent) =>
    set((s) => {
      const idx = s.engines.findIndex((e) => e.id === evt.engine_id);
      if (idx === -1) {
        const stub: Engine = {
          id: evt.engine_id,
          display_name: evt.engine_id,
          coresident: false,
          default_voice: "",
          availability: evt.availability,
          loaded: evt.loaded,
          warm: evt.warm,
          device: "",
          progress: evt.progress,
          error: evt.error,
          max_chars: 0,
          supports_speed: true,
          timing_source: "none",
          voice_kind: "preset",
          voices: [],
        };
        return { engines: [...s.engines, stub] };
      }
      const next = s.engines.slice();
      next[idx] = {
        ...next[idx],
        availability: evt.availability,
        loaded: evt.loaded,
        warm: evt.warm,
        progress: evt.progress,
        error: evt.error,
      };
      return { engines: next };
    }),
}));
