/** Voice models (ADR 0038): which are downloaded, downloading, running and
 * how fast they are here. Seeded from `GET /api/models`, kept live by the
 * `models.changed` SSE event (App.tsx), whose payload is the whole list. */
import { create } from "zustand";
import * as api from "../api/client";
import type { Engine, VoiceModel } from "../api/types";

interface ModelsState {
  models: VoiceModel[];
  loaded: boolean;
  error: string | null;
  load: () => Promise<void>;
  apply: (models: VoiceModel[]) => void;
  /** Downloads a model (its engine starts and fetches it). */
  download: (id: string) => Promise<void>;
  cancelDownload: (id: string) => Promise<void>;
  removeDownload: (id: string) => Promise<void>;
}

export const useModelsStore = create<ModelsState>((set) => ({
  models: [],
  loaded: false,
  error: null,
  load: async () => {
    try {
      set({ models: await api.listModels(), loaded: true, error: null });
    } catch (err) {
      set({ error: String(err), loaded: true });
    }
  },
  apply: (models) => set({ models, loaded: true }),
  download: async (id) => {
    set({ models: await api.setModelEnabled(id, true), error: null });
  },
  cancelDownload: async (id) => {
    set({ models: await api.setModelEnabled(id, false), error: null });
  },
  removeDownload: async (id) => {
    set({ models: await api.removeModelDownload(id), error: null });
  },
}));

/** Engines to offer in voice pickers: Kokoro, plus the voice models that
 * are downloaded (or downloading; `enabled`). Before the models list has
 * loaded, every engine (as before). */
export function visibleEngines(engines: Engine[], models: VoiceModel[]): Engine[] {
  if (models.length === 0) return engines;
  const off = new Set(models.filter((m) => !m.enabled).map((m) => m.id));
  return engines.filter((e) => !off.has(e.id));
}
