/** React glue that wires the framework-free `AudioEngine`/`Prefetcher`/
 * `Highlighter` classes to the reader/audio zustand stores and exposes a
 * small imperative API (`usePlayer()`) to `PlayerBar`/`TextView`. This
 * file is allowed to touch React — the player classes themselves never
 * do (see their module docstrings).
 */

import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  type ReactNode,
} from "react";
import { useReaderStore } from "../store/reader";
import { useAudioStore, decodedChunks } from "../store/audio";
import * as api from "../api/client";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import type {
  Chunk,
  ChunkFailedEvent,
  ChunkReadyEvent,
  Document,
  TimingSource,
  WordTiming,
} from "../api/types";
import { AudioEngine } from "./AudioEngine";
import { Prefetcher } from "./Prefetcher";
import { Highlighter } from "./Highlighter";
import {
  buildBlockMap,
  buildChunkInfoMap,
  buildSentenceMap,
  chunkForSentence,
  isBlockSkipped,
  offsetForSentenceInChunk,
  playableChunks,
  sentenceRangesForChunk,
} from "./textIndex";

const POSITION_SAVE_INTERVAL_MS = 5000;

function getAudioContextCtor(): typeof AudioContext {
  const w = window as unknown as {
    AudioContext?: typeof AudioContext;
    webkitAudioContext?: typeof AudioContext;
  };
  const ctor = w.AudioContext ?? w.webkitAudioContext;
  if (!ctor) throw new Error("Web Audio API is not supported in this browser");
  return ctor;
}

// A separate, dedicated context for decoding (Prefetcher can decode ahead
// long before the user presses play, which is what creates the playback
// AudioEngine's context — decoding doesn't require a running context).
let sharedDecodeCtx: AudioContext | null = null;
function decodeAudioData(buf: ArrayBuffer): Promise<AudioBuffer> {
  if (!sharedDecodeCtx) sharedDecodeCtx = new (getAudioContextCtor())();
  return sharedDecodeCtx.decodeAudioData(buf);
}

export interface PlayerApi {
  isReady: boolean;
  play: () => void;
  pause: () => void;
  toggle: () => void;
  seekToSentence: (sentenceId: string) => void;
  nextChapter: () => void;
  prevChapter: () => void;
  setSpeed: (speed: number) => Promise<void>;
  setEngineVoice: (engineId: string, voiceId: string) => Promise<void>;
  isBlockSkipped: (blockId: string) => boolean;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
  timingSourceForChunk: (chunkId: string) => TimingSource | undefined;
}

const PlayerCtx = createContext<PlayerApi | null>(null);

export function usePlayer(): PlayerApi {
  const ctx = useContext(PlayerCtx);
  if (!ctx) throw new Error("usePlayer must be used within a PlayerProvider");
  return ctx;
}

export function PlayerProvider({ children }: { children: ReactNode }) {
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const readerReadiness = useReaderStore((s) => s.readiness);
  const engines = useReaderStore((s) => s.engines);
  const updateSettings = useReaderStore((s) => s.updateSettings);
  const updatePosition = useReaderStore((s) => s.updatePosition);
  const setCurrentChapter = useReaderStore((s) => s.setCurrentChapter);

  const engineRef = useRef<AudioEngine | null>(null);
  const prefetcherRef = useRef<Prefetcher | null>(null);
  const highlighterRef = useRef<Highlighter | null>(null);
  const docIdRef = useRef<string | null>(null);
  const lastSettingsKeyRef = useRef<string | null>(null);
  const lastPlayheadChunkRef = useRef<string | null>(null);

  // "Latest value" refs so the long-lived engine/prefetcher/highlighter
  // callbacks (created once per doc) never see stale closures.
  const docRef = useRef<Document | null>(doc);
  const chunksRef = useRef<Chunk[]>(chunks);
  const sentenceMap = useMemo(() => (text ? buildSentenceMap(text) : new Map()), [text]);
  const blockMap = useMemo(() => (text ? buildBlockMap(text) : new Map()), [text]);
  const chunkInfoMap = useMemo(() => buildChunkInfoMap(chunks), [chunks]);
  const sentenceMapRef = useRef(sentenceMap);
  const blockMapRef = useRef(blockMap);
  const chunkInfoMapRef = useRef(chunkInfoMap);
  docRef.current = doc;
  chunksRef.current = chunks;
  sentenceMapRef.current = sentenceMap;
  blockMapRef.current = blockMap;
  chunkInfoMapRef.current = chunkInfoMap;

  const isChunkSkippedFn = (chunk: Chunk): boolean => {
    const d = docRef.current;
    if (!d) return false;
    return isBlockSkipped(blockMapRef.current.get(chunk.block_id), d);
  };

  function persistPositionNow(): void {
    const d = docRef.current;
    if (!d || !engineRef.current) return;
    const pos = engineRef.current.currentPosition();
    const sentenceId = useAudioStore.getState().currentSentenceId;
    if (pos && sentenceId) {
      void updatePosition({ position_sentence_id: sentenceId, position_offset_s: pos.offsetS });
    }
  }

  /** (Re)creates the Prefetcher for `doc`'s current (engine, voice, speed)
   * settings. Idempotent — a no-op if that key hasn't actually changed.
   * On an actual engine/voice/speed switch mid-doc, resumes at the same
   * chunk (chunking is engine-independent) from its start — the exact
   * same-sentence offset isn't knowable until the new engine's word
   * timings are decoded, so this is a coarse (chunk-granularity, usually
   * 1-3 sentences) approximation of "resume at the same sentence". */
  function ensurePrefetcherForSettings(d: Document): void {
    if (!d.engine_id || !d.voice_id) return;
    const key = `${d.engine_id}|${d.voice_id}|${api.formatSpeed(d.speed)}`;
    if (key === lastSettingsKeyRef.current) return;
    const isFirstForDoc = lastSettingsKeyRef.current === null;
    lastSettingsKeyRef.current = key;

    const previousPosition = engineRef.current?.currentPosition() ?? null;

    prefetcherRef.current?.destroy();
    const settingsKey = { e: d.engine_id, v: d.voice_id, s: api.formatSpeed(d.speed) };
    useAudioStore.getState().setSettingsKey(settingsKey);

    let startChunkId = chunksRef.current[0]?.id;
    if (!isFirstForDoc && previousPosition) {
      startChunkId = previousPosition.chunkId;
      lastPlayheadChunkRef.current = null;
      engineRef.current?.seekToChunk(startChunkId, 0);
    }

    if (!startChunkId) return;

    const prefetcher = new Prefetcher({
      docId: d.id,
      settings: settingsKey,
      chunks: chunksRef.current,
      isChunkSkipped: isChunkSkippedFn,
      audioUrl: api.audioUrl,
      decodeAudioData,
      startChunkId,
      onDecoded: (chunkId, payload) => {
        decodedChunks.set(chunkId, {
          buffer: payload.buffer,
          words: payload.words,
          timingSource: payload.timingSource,
          durationS: payload.durationS,
        });
        useAudioStore.getState().markChunkStatus(chunkId, payload.degraded ? "degraded" : "ready");
        const chunk = chunksRef.current.find((c) => c.id === chunkId);
        engineRef.current?.schedule({ id: chunkId }, payload.buffer, chunk?.gap_before_ms ?? 0);
      },
      onFailed: (chunkId, error) => {
        useAudioStore.getState().markChunkStatus(chunkId, "failed", error);
      },
      postPriority: api.postSynthesisPriority,
    });
    prefetcherRef.current = prefetcher;
    prefetcher.setPlayhead(startChunkId);
  }

  // --- Set up engine/highlighter once per opened, ready document. ---
  useEffect(() => {
    if (!doc || doc.status !== "ready" || !text || chunks.length === 0) return;
    if (docIdRef.current === doc.id && engineRef.current) return;
    docIdRef.current = doc.id;
    lastSettingsKeyRef.current = null;
    lastPlayheadChunkRef.current = null;

    highlighterRef.current?.stop();
    prefetcherRef.current?.destroy();
    engineRef.current?.destroy();

    useAudioStore.getState().initForDoc(doc.id, {
      e: doc.engine_id ?? "",
      v: doc.voice_id ?? "",
      s: api.formatSpeed(doc.speed),
    });
    useAudioStore.getState().setReadiness(readerReadiness);

    const engine = new AudioEngine({
      ctxFactory: () => new (getAudioContextCtor())(),
      hasMoreAfter: (chunkId) => {
        const d = docRef.current;
        if (!d) return false;
        const playable = playableChunks(chunksRef.current, blockMapRef.current, d);
        const idx = playable.findIndex((c) => c.id === chunkId);
        return idx !== -1 && idx < playable.length - 1;
      },
      onNeedChunk: (chunkId) => {
        prefetcherRef.current?.resetDeliveryAnchor(chunkId);
        prefetcherRef.current?.requestChunk(chunkId);
      },
    });
    engine.setListener((s) => useAudioStore.getState().setPlaybackState(s));
    engineRef.current = engine;

    const highlighter = new Highlighter({
      engine,
      getChunkInfo: (id) => chunkInfoMapRef.current.get(id),
      getWordTimings: (id) => decodedChunks.get(id)?.words,
      getTimingSource: (id) => decodedChunks.get(id)?.timingSource,
      getSentenceRanges: (info) => {
        const chunk = chunksRef.current.find((c) => c.id === info.id);
        return chunk ? sentenceRangesForChunk(chunk, sentenceMapRef.current) : [];
      },
      onUpdate: (chunkId, result, offsetS) => {
        useAudioStore.getState().setPosition(chunkId, result.sentenceId, result.wordIndex, offsetS);
        if (chunkId !== lastPlayheadChunkRef.current) {
          lastPlayheadChunkRef.current = chunkId;
          prefetcherRef.current?.setPlayhead(chunkId);
        }
      },
    });
    highlighter.start();
    highlighterRef.current = highlighter;

    // Prime at the saved position (deliverable 7) — no autoplay.
    const startChunk =
      (doc.position_sentence_id && chunkForSentence(chunks, doc.position_sentence_id)) || chunks[0];
    if (startChunk) {
      engine.primeAt(startChunk.id, doc.position_sentence_id ? doc.position_offset_s : 0);
    }

    if (doc.engine_id && doc.voice_id) {
      ensurePrefetcherForSettings(doc);
    }

    return () => {
      highlighter.stop();
    };
    // Re-run only when a *different* document becomes ready; everything
    // else is read through the refs above.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id, doc?.status, text, chunks.length]);

  // --- React to engine/voice/speed settings changes (cold-open with
  // settings already set, or a live switch via setSpeed/setEngineVoice). ---
  useEffect(() => {
    if (!doc || !engineRef.current) return;
    if (doc.engine_id && doc.voice_id) ensurePrefetcherForSettings(doc);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.engine_id, doc?.voice_id, doc?.speed]);

  // --- Position persistence: every 5s while playing, and on unload. ---
  useEffect(() => {
    if (!doc) return;
    const interval = setInterval(() => {
      if (useAudioStore.getState().playbackState === "playing") persistPositionNow();
    }, POSITION_SAVE_INTERVAL_MS);
    window.addEventListener("beforeunload", persistPositionNow);
    return () => {
      clearInterval(interval);
      window.removeEventListener("beforeunload", persistPositionNow);
      persistPositionNow();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id]);

  // --- Per-doc SSE: chunk.ready / chunk.failed (see the pinned M3
  // contract — one event per chunk, not a batch). ---
  useEffect(() => {
    if (!doc) return;
    const sub = subscribeToEvents(docEventsUrl(doc.id), {
      "chunk.ready": (evt: ChunkReadyEvent) => {
        useAudioStore.getState().markChunkStatus(evt.chunk_id, evt.degraded ? "degraded" : "ready");
        prefetcherRef.current?.onChunkReadyEvent(evt.chunk_id);
      },
      "chunk.failed": (evt: ChunkFailedEvent) => {
        useAudioStore.getState().markChunkStatus(evt.chunk_id, "failed", evt.error);
      },
    });
    return () => sub.close();
  }, [doc?.id]);

  // Full teardown on unmount.
  useEffect(() => {
    return () => {
      highlighterRef.current?.stop();
      prefetcherRef.current?.destroy();
      engineRef.current?.destroy();
    };
  }, []);

  function seekToSentence(sentenceId: string): void {
    const chunk = chunkForSentence(chunksRef.current, sentenceId);
    if (!chunk || !engineRef.current) return;
    const sentence = sentenceMapRef.current.get(sentenceId);
    const words = decodedChunks.get(chunk.id)?.words;
    const offset = sentence
      ? offsetForSentenceInChunk(
          chunk,
          { id: sentenceId, charStart: sentence.char_start, charEnd: sentence.char_end },
          words,
        )
      : 0;
    prefetcherRef.current?.resetDeliveryAnchor(chunk.id);
    lastPlayheadChunkRef.current = chunk.id;
    engineRef.current.seekToChunk(chunk.id, offset);
    prefetcherRef.current?.setPlayhead(chunk.id);
  }

  function chapterNav(dir: 1 | -1): void {
    if (!text) return;
    const curChId = useReaderStore.getState().currentChapterId ?? text.chapters[0]?.id;
    const idx = text.chapters.findIndex((c) => c.id === curChId);
    const next = text.chapters[idx + dir];
    if (!next) return;
    setCurrentChapter(next.id);
    const firstBlock = text.blocks.find((b) => b.chapter_id === next.id);
    const firstSentence = firstBlock?.sentences[0];
    if (firstSentence) seekToSentence(firstSentence.id);
  }

  async function play(): Promise<void> {
    const d = docRef.current;
    if (!d) return;
    if (!d.engine_id || !d.voice_id) {
      const kokoro = engines.find((e) => e.id === "kokoro");
      const voiceId = kokoro?.default_voice || "af_heart";
      await updateSettings({ engine_id: "kokoro", voice_id: voiceId, speed: d.speed || 1.0 });
      const fresh = useReaderStore.getState().currentDoc;
      if (fresh) ensurePrefetcherForSettings(fresh);
    }
    engineRef.current?.play();
  }

  function pause(): void {
    engineRef.current?.pause();
    persistPositionNow();
  }

  function toggle(): void {
    const state = useAudioStore.getState().playbackState;
    if (state === "playing" || state === "buffering" || state === "seeking" || state === "loading") {
      pause();
    } else {
      void play();
    }
  }

  async function setSpeed(speed: number): Promise<void> {
    await updateSettings({ speed });
  }

  async function setEngineVoice(engineId: string, voiceId: string): Promise<void> {
    await updateSettings({ engine_id: engineId, voice_id: voiceId });
  }

  const value: PlayerApi = {
    isReady: !!doc && doc.status === "ready" && !!text && chunks.length > 0,
    play: () => void play(),
    pause,
    toggle,
    seekToSentence,
    nextChapter: () => chapterNav(1),
    prevChapter: () => chapterNav(-1),
    setSpeed,
    setEngineVoice,
    isBlockSkipped: (blockId: string) => {
      const d = docRef.current;
      return d ? isBlockSkipped(blockMapRef.current.get(blockId), d) : false;
    },
    wordsForChunk: (chunkId: string) => decodedChunks.get(chunkId)?.words,
    timingSourceForChunk: (chunkId: string) => decodedChunks.get(chunkId)?.timingSource,
  };

  return <PlayerCtx.Provider value={value}>{children}</PlayerCtx.Provider>;
}
