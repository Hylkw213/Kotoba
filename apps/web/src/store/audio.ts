/** Player state: per-chunk readiness, decoded-buffer LRU, word timings,
 * and the current playback position. Populated by `player/Prefetcher.ts`
 * (decode results, readiness) and `player/Highlighter.ts` (current
 * sentence/word) — this store never talks to the network or Web Audio
 * itself, it's just the reactive surface React components read from.
 *
 * The decoded `AudioBuffer` cache (`decodedChunks`) is deliberately NOT
 * part of the reactive zustand state: buffers are large, never rendered,
 * and read only by the imperative `AudioEngine`/`Highlighter`/`Prefetcher`
 * classes — routing every decode through `set()` would cause needless
 * re-renders. It's still exported from this file per the plan ("store/
 * audio.ts ... decoded-buffer LRU"), just as a plain class instance.
 */

import { create } from "zustand";
import type { ChunkAudioStatus, TimingSource, WordTiming } from "../api/types";

export type PlaybackState =
  | "idle"
  | "loading"
  | "ready"
  | "playing"
  | "paused"
  | "buffering"
  | "seeking"
  | "ended";

export interface DecodedChunk {
  buffer: AudioBuffer;
  words: WordTiming[];
  timingSource: TimingSource;
  durationS: number;
}

const DEFAULT_MAX_DECODED = 30;

export class DecodedChunkCache {
  private map = new Map<string, DecodedChunk>();
  constructor(private max: number = DEFAULT_MAX_DECODED) {}

  get(id: string): DecodedChunk | undefined {
    const v = this.map.get(id);
    if (v) {
      // refresh recency
      this.map.delete(id);
      this.map.set(id, v);
    }
    return v;
  }

  has(id: string): boolean {
    return this.map.has(id);
  }

  set(id: string, value: DecodedChunk): void {
    this.map.delete(id);
    this.map.set(id, value);
    while (this.map.size > this.max) {
      const oldestKey = this.map.keys().next().value;
      if (oldestKey === undefined) break;
      this.map.delete(oldestKey);
    }
  }

  delete(id: string): void {
    this.map.delete(id);
  }

  clear(): void {
    this.map.clear();
  }

  get size(): number {
    return this.map.size;
  }
}

/** Decoded-buffer LRU, ~30 entries, keyed by chunk id. Shared singleton —
 * cleared on doc switch / settings (engine, voice, speed) switch since the
 * cache key space is implicitly scoped to "whatever's currently playing". */
export const decodedChunks = new DecodedChunkCache();

export interface AudioSettingsKey {
  e: string;
  v: string;
  s: string;
}

export interface AudioStoreState {
  docId: string | null;
  settingsKey: AudioSettingsKey | null;

  readiness: Record<string, ChunkAudioStatus>;
  failedReason: Record<string, string | undefined>;

  playbackState: PlaybackState;
  currentChunkId: string | null;
  currentSentenceId: string | null;
  currentWordIndex: number | null;
  currentTimeS: number;

  error: string | null;

  initForDoc: (docId: string, settingsKey: AudioSettingsKey) => void;
  setSettingsKey: (settingsKey: AudioSettingsKey) => void;
  setReadiness: (map: Record<string, ChunkAudioStatus>) => void;
  markChunkStatus: (chunkId: string, status: ChunkAudioStatus, error?: string) => void;
  setPlaybackState: (s: PlaybackState) => void;
  setPosition: (
    chunkId: string | null,
    sentenceId: string | null,
    wordIndex: number | null,
    timeS: number,
  ) => void;
  setError: (error: string | null) => void;
  reset: () => void;
}

const initialSlice = {
  docId: null as string | null,
  settingsKey: null as AudioSettingsKey | null,
  readiness: {} as Record<string, ChunkAudioStatus>,
  failedReason: {} as Record<string, string | undefined>,
  playbackState: "idle" as PlaybackState,
  currentChunkId: null as string | null,
  currentSentenceId: null as string | null,
  currentWordIndex: null as number | null,
  currentTimeS: 0,
  error: null as string | null,
};

export const useAudioStore = create<AudioStoreState>((set) => ({
  ...initialSlice,

  initForDoc: (docId, settingsKey) => {
    decodedChunks.clear();
    set({ ...initialSlice, docId, settingsKey });
  },

  setSettingsKey: (settingsKey) => {
    decodedChunks.clear();
    set({
      settingsKey,
      readiness: {},
      failedReason: {},
      playbackState: "buffering",
      currentTimeS: 0,
    });
  },

  setReadiness: (map) => set({ readiness: map }),

  markChunkStatus: (chunkId, status, error) =>
    set((s) => ({
      readiness: { ...s.readiness, [chunkId]: status },
      failedReason:
        error !== undefined ? { ...s.failedReason, [chunkId]: error } : s.failedReason,
    })),

  setPlaybackState: (playbackState) => set({ playbackState }),

  setPosition: (currentChunkId, currentSentenceId, currentWordIndex, currentTimeS) =>
    set({ currentChunkId, currentSentenceId, currentWordIndex, currentTimeS }),

  setError: (error) => set({ error }),

  reset: () => {
    decodedChunks.clear();
    set({ ...initialSlice });
  },
}));
