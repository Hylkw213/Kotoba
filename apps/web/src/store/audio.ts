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

/** Master player volume (0-1), persisted across sessions/documents. A
 * global user preference, not per-document/per-playback-session state —
 * deliberately NOT part of `initialSlice` below, so `initForDoc`/`reset`
 * (which spread `...initialSlice` into `set()`, a shallow merge) never
 * reset it when switching documents. */
const VOLUME_STORAGE_KEY = "player.volume";
const DEFAULT_VOLUME = 1;

function clampVolume(v: number): number {
  if (!Number.isFinite(v)) return DEFAULT_VOLUME;
  return Math.min(1, Math.max(0, v));
}

function loadStoredVolume(): number {
  try {
    const raw = window.localStorage.getItem(VOLUME_STORAGE_KEY);
    if (raw === null) return DEFAULT_VOLUME;
    return clampVolume(Number(raw));
  } catch {
    // localStorage unavailable (private browsing, disabled storage, SSR-ish
    // test environment) -- fall back to the default rather than throwing.
    return DEFAULT_VOLUME;
  }
}

function persistVolume(v: number): void {
  try {
    window.localStorage.setItem(VOLUME_STORAGE_KEY, String(v));
  } catch {
    // Ignore -- persistence is a nice-to-have, not required for playback.
  }
}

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

/** Get the real wall-clock duration of a decoded chunk at the current speed.
 * Returns undefined if the chunk is not decoded yet. */
export function getChunkDurationS(chunkId: string): number | undefined {
  return decodedChunks.get(chunkId)?.durationS;
}

/** Record the real duration of a chunk when it starts playing.
 * Called from PlayerContext when currentChunkId changes, to track the
 * previous chunk's actual duration for use in monotonic time calculation. */
export function recordPlayedChunkDuration(chunkId: string, durationS: number): void {
  playedDurationsS.set(chunkId, durationS);
}

/** A 48kHz mono float32 `AudioBuffer` costs 48000 * 4 = 192,000 bytes per
 * second of audio (~188 KiB/s). Budgeting by *duration* rather than a flat
 * entry count keeps memory bounded in a way that's actually meaningful
 * (chunks range from a couple seconds to maybe 30s each, so a fixed count
 * swings wildly in memory footprint) while giving the LRU something closer
 * to "keep the last N minutes of audio decoded" than "keep the last 30
 * chunks, whatever those add up to". 600s (10 minutes) of cached audio is
 * ~110 MiB peak, which comfortably covers a seek back across several
 * chapters without unbounded growth. */
const DEFAULT_MAX_DECODED_S = 600;
/** Backstop against pathologically many tiny chunks (e.g. a document
 * chunked into many very short chunks) inflating the `Map`'s entry count
 * — and therefore per-entry bookkeeping overhead elsewhere (e.g.
 * `Prefetcher`'s own id sets) — even though the duration budget above
 * already bounds the audio-buffer memory itself in the normal case. */
const DEFAULT_MAX_ENTRIES = 200;

/** Decoded-buffer LRU, budgeted by total duration (see `DEFAULT_MAX_DECODED_S`
 * above), keyed by chunk id. Shared singleton — cleared on doc switch /
 * settings (engine, voice, speed) switch since the cache key space is
 * implicitly scoped to "whatever's currently playing".
 *
 * Eviction fires `onEvict` (wired up by `PlayerContext` to the active
 * `Prefetcher`) so a chunk evicted here stops being considered "decoded" by
 * whoever fetched it — without that, a chunk playback seeks back to after
 * it fell out of this cache would be considered already-decoded forever,
 * never refetched, and playback would stall in `seeking` (see the
 * `Prefetcher` docstring / `onEvicted`). `clear()` does NOT fire `onEvict`
 * for its entries: it's used for a wholesale doc/settings switch, where the
 * old `Prefetcher` is already being destroyed and a fresh one (with its own
 * empty bookkeeping) takes over immediately — notifying the old instance
 * would be pointless. */
export class DecodedChunkCache {
  private map = new Map<string, DecodedChunk>();
  private totalDurationS = 0;
  private onEvict: ((id: string) => void) | undefined;

  constructor(
    private maxDurationS: number = DEFAULT_MAX_DECODED_S,
    private maxEntries: number = DEFAULT_MAX_ENTRIES,
  ) {}

  /** Registers the callback invoked (with the evicted chunk id) whenever
   * `set()` pushes the cache over budget. Only one listener at a time —
   * `PlayerContext` re-registers it whenever the active `Prefetcher`
   * changes (settings switch, doc switch) so eviction always reaches
   * whichever instance is actually live. */
  setOnEvict(cb: ((id: string) => void) | undefined): void {
    this.onEvict = cb;
  }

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
    const existing = this.map.get(id);
    if (existing) this.totalDurationS -= existing.durationS;
    this.map.delete(id);
    this.map.set(id, value);
    this.totalDurationS += value.durationS;
    // Keep at least one entry no matter how long it is (a single
    // longer-than-budget chunk must not evict itself into an unfetchable
    // hole), and never evict the entry we just inserted.
    while (
      this.map.size > 1 &&
      (this.totalDurationS > this.maxDurationS || this.map.size > this.maxEntries)
    ) {
      const oldestKey = this.map.keys().next().value;
      if (oldestKey === undefined || oldestKey === id) break;
      const oldest = this.map.get(oldestKey);
      this.map.delete(oldestKey);
      if (oldest) this.totalDurationS -= oldest.durationS;
      this.onEvict?.(oldestKey);
    }
  }

  delete(id: string): void {
    const existing = this.map.get(id);
    if (existing) this.totalDurationS -= existing.durationS;
    this.map.delete(id);
  }

  clear(): void {
    this.map.clear();
    this.totalDurationS = 0;
  }

  get size(): number {
    return this.map.size;
  }
}

/** Decoded-buffer LRU, keyed by chunk id — see the class docstring above
 * for the eviction budget. Shared singleton — cleared on doc switch /
 * settings (engine, voice, speed) switch since the cache key space is
 * implicitly scoped to "whatever's currently playing". */
export const decodedChunks = new DecodedChunkCache();

/** Map of chunk id -> real duration (seconds) when that chunk started playing.
 * Used by estimateClock to replace estimated durations with measured ones,
 * reducing jitter at chunk boundaries. Cleared on doc switch / settings switch. */
export const playedDurationsS = new Map<string, number>();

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
  chunkDurationsS: (number | null)[] | null;

  playbackState: PlaybackState;
  currentChunkId: string | null;
  currentSentenceId: string | null;
  currentWordIndex: number | null;
  currentTimeS: number;
  positionOffsetS: number;

  error: string | null;

  /** Master volume, 0-1 -- see the module-level doc comment above. */
  volume: number;
  setVolume: (v: number) => void;

  initForDoc: (docId: string, settingsKey: AudioSettingsKey) => void;
  setSettingsKey: (settingsKey: AudioSettingsKey) => void;
  setReadiness: (map: Record<string, ChunkAudioStatus>) => void;
  markChunkStatus: (chunkId: string, status: ChunkAudioStatus, error?: string) => void;
  setChunkDurations: (durations: (number | null)[] | null) => void;
  setPlaybackState: (s: PlaybackState) => void;
  setPosition: (
    chunkId: string | null,
    sentenceId: string | null,
    wordIndex: number | null,
    timeS: number,
  ) => void;
  setPositionOffset: (offsetS: number) => void;
  /** Atomically update chunk ID and position offset to prevent clock jitter at
   * chunk boundaries. When the chunk ID changes, this should be called
   * immediately (no throttle) to keep the position in sync. */
  setPlayhead: (chunkId: string, offsetS: number) => void;
  setError: (error: string | null) => void;
  reset: () => void;
}

const initialSlice = {
  docId: null as string | null,
  settingsKey: null as AudioSettingsKey | null,
  readiness: {} as Record<string, ChunkAudioStatus>,
  failedReason: {} as Record<string, string | undefined>,
  chunkDurationsS: null as (number | null)[] | null,
  playbackState: "idle" as PlaybackState,
  currentChunkId: null as string | null,
  currentSentenceId: null as string | null,
  currentWordIndex: null as number | null,
  currentTimeS: 0,
  positionOffsetS: 0,
  error: null as string | null,
};

export const useAudioStore = create<AudioStoreState>((set) => ({
  ...initialSlice,
  volume: loadStoredVolume(),

  setVolume: (v) => {
    const volume = clampVolume(v);
    persistVolume(volume);
    set({ volume });
  },

  initForDoc: (docId, settingsKey) => {
    decodedChunks.clear();
    playedDurationsS.clear();
    set({ ...initialSlice, docId, settingsKey });
  },

  setSettingsKey: (settingsKey) => {
    decodedChunks.clear();
    playedDurationsS.clear();
    set({
      settingsKey,
      readiness: {},
      failedReason: {},
      chunkDurationsS: null,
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

  setChunkDurations: (durations) => set({ chunkDurationsS: durations }),

  setPlaybackState: (playbackState) => set({ playbackState }),

  setPosition: (currentChunkId, currentSentenceId, currentWordIndex, currentTimeS) =>
    set({ currentChunkId, currentSentenceId, currentWordIndex, currentTimeS }),

  setPositionOffset: (positionOffsetS) => set({ positionOffsetS }),

  setPlayhead: (chunkId, offsetS) => set({ currentChunkId: chunkId, positionOffsetS: offsetS }),

  setError: (error) => set({ error }),

  reset: () => {
    decodedChunks.clear();
    playedDurationsS.clear();
    set({ ...initialSlice });
  },
}));
