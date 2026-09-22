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
  useState,
  type ReactNode,
} from "react";
import { useReaderStore } from "../store/reader";
import { useAudioStore, decodedChunks, type PlaybackState } from "../store/audio";
import * as api from "../api/client";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import type {
  Block,
  Chunk,
  ChunkFailedEvent,
  ChunkReadyEvent,
  Document,
  TimingSource,
  WordTiming,
} from "../api/types";
import { AudioEngine } from "./AudioEngine";
import { Prefetcher } from "./Prefetcher";
import { stretch as timeStretch } from "./timeStretch";
import { Highlighter } from "./Highlighter";
import { MediaSessionController, needsMediaStreamRoute, toMediaSessionPlaybackState } from "./mediaSession";
import { nextBrowsingState, nextChapterIdForNav, shouldSyncChapterOnPlayback } from "./chapterBrowsing";
import {
  buildBlockMap,
  buildChunkInfoMap,
  buildSentenceMap,
  chapterIdForChunk,
  chunkForSentence,
  hasPlayableAfter,
  isBlockSkipped,
  offsetForSentenceInChunk,
  orderedSentenceIds,
  playableChunks,
  sentenceRangesForChunk,
} from "./textIndex";
import { walkOnNeedChunk, type NeedChunkDeps } from "./needChunk";
import { mediaPositionStateFor, rescaleSeekOffsetS, walkSeekOffset, wholeDocumentPositionState } from "./playbackMath";
import { TabLock } from "../lib/tabLock";

const POSITION_SAVE_INTERVAL_MS = 5000;

/** Same key `store/audio.ts`'s volume slice persists to — both read it
 * independently on their own mount (this module owns applying the value to
 * the `AudioEngine`'s `GainNode`; `store/audio.ts` owns the UI slider/mute
 * state and is the one that actually writes it back on change), so a
 * fresh load always converges on the same number either way. */
const VOLUME_STORAGE_KEY = "player.volume";

function loadStoredVolume(): number {
  try {
    const raw = window.localStorage.getItem(VOLUME_STORAGE_KEY);
    if (raw === null) return 1;
    const v = Number(raw);
    return Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 1;
  } catch {
    // localStorage unavailable (private browsing, disabled storage) --
    // fall back to the default rather than throwing.
    return 1;
  }
}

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

/** `Prefetcher`'s `stretchBuffer` dependency (M8.2): the DOM-touching thin
 * shell around `timeStretch.ts`'s pure `stretch()` core. Pulls each
 * channel out of the just-decoded `AudioBuffer` via `getChannelData()`,
 * runs them through the pure WSOLA stretch, and rebuilds a fresh
 * `AudioBuffer` at the tempo-ideal length via the browser's own
 * `AudioBuffer` constructor (no `AudioContext` required for that --
 * unlike `decodeAudioData`, construction doesn't need one). Never called
 * for `rate === 1` (`Prefetcher` shortcuts around it), so this doesn't
 * need its own passthrough, but keeps one anyway for safety if ever called
 * directly. */
function stretchAudioBuffer(buffer: AudioBuffer, rate: number): AudioBuffer {
  if (rate === 1) return buffer;
  const channels: Float32Array[] = [];
  for (let i = 0; i < buffer.numberOfChannels; i++) {
    channels.push(buffer.getChannelData(i));
  }
  const stretched = timeStretch(channels, buffer.sampleRate, rate);
  const out = new AudioBuffer({
    numberOfChannels: stretched.length,
    length: stretched[0]?.length ?? 0,
    sampleRate: buffer.sampleRate,
  });
  for (let i = 0; i < stretched.length; i++) {
    // `stretched[i]` is always a freshly `new Float32Array(...)`-allocated,
    // plain-`ArrayBuffer`-backed array (see `timeStretch.ts`'s `stretch`) --
    // never a `SharedArrayBuffer` view -- so this narrows a type-checker
    // technicality (`Float32Array[]`'s bare generic vs. `copyToChannel`'s
    // `Float32Array<ArrayBuffer>` parameter), not a real runtime concern.
    out.copyToChannel(stretched[i] as Float32Array<ArrayBuffer>, i);
  }
  return out;
}

export interface PlayerApi {
  isReady: boolean;
  play: () => void;
  pause: () => void;
  toggle: () => void;
  seekToSentence: (sentenceId: string) => void;
  /** Steps one sentence back (-1) or forward (+1) from the currently
   * highlighted sentence (ArrowLeft/ArrowRight shortcuts) — a no-op past
   * either end of the document. */
  seekRelativeSentence: (dir: 1 | -1) => void;
  nextChapter: () => void;
  prevChapter: () => void;
  /** Sidebar chapter click (`Reader.tsx`) — browses to `chapterId` without
   * seeking; see `chapterBrowsing.ts`. */
  browseChapter: (chapterId: string) => void;
  /** "Take me back to what's being read" (the player bar's re-centre
   * button): opens the chapter the highlighted sentence is in (ending any
   * browsing) and asks `TextView` to scroll it back to the middle. Never
   * seeks or changes playback. */
  recenter: () => void;
  setSpeed: (speed: number) => Promise<void>;
  setEngineVoice: (engineId: string, voiceId: string) => Promise<void>;
  /** Clears every chunk the Prefetcher has given up on (410) and
   * re-requests audio for everything around the playhead — a 410 is not
   * permanent (the API re-queues transient failures once the engine is
   * reachable again). Called automatically when the doc's engine reports
   * `ready`/reachable again or a `chunk.ready` SSE event arrives, and from
   * `PlayerBar`'s "Retry" button. A no-op if nothing has failed. */
  retryFailed: () => void;
  isBlockSkipped: (blockId: string) => boolean;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
  timingSourceForChunk: (chunkId: string) => TimingSource | undefined;
  /** Master volume, 0-1 — applied to the `AudioEngine`'s master `GainNode`.
   * Read from `localStorage["player.volume"]` on mount (default 1) and
   * applied to every context the engine (re)creates thereafter (a doc
   * switch tears down and recreates the `AudioEngine`). */
  volume: number;
  setVolume: (v: number) => void;
}

const PlayerCtx = createContext<PlayerApi | null>(null);

export function usePlayer(): PlayerApi {
  const ctx = useContext(PlayerCtx);
  if (!ctx) throw new Error("usePlayer must be used within a PlayerProvider");
  return ctx;
}

/** Like `usePlayer()`, but returns `null` instead of throwing when there's
 * no `PlayerProvider` ancestor — `PlayerProvider` only wraps `Reader.tsx`
 * (it needs an open document), but some components render in both
 * contexts: `EngineVoicePicker` is also embedded in `SettingsDialog`
 * (mounted from `App.tsx`, outside the reader) in a plain "choose a
 * default engine/voice" mode that never touches the live player at all.
 * Use this wherever a component's player usage is genuinely conditional;
 * `usePlayer()` remains correct (and preferred) wherever the component
 * only ever renders inside the reader. */
export function usePlayerOptional(): PlayerApi | null {
  return useContext(PlayerCtx);
}

export function PlayerProvider({ children }: { children: ReactNode }) {
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const readerReadiness = useReaderStore((s) => s.readiness);
  const engines = useReaderStore((s) => s.engines);
  const updateSettings = useReaderStore((s) => s.updateSettings);
  const updateDocumentPositionById = useReaderStore((s) => s.updateDocumentPositionById);
  const setCurrentChapter = useReaderStore((s) => s.setCurrentChapter);
  const requestRecenter = useReaderStore((s) => s.requestRecenter);
  // Reactive (not a ref/`.getState()` read) -- drives the Media Session
  // metadata effect below, which needs to re-run whenever the playing
  // chunk (and therefore possibly the playing chapter) changes.
  const currentChunkId = useAudioStore((s) => s.currentChunkId);

  const engineRef = useRef<AudioEngine | null>(null);
  const prefetcherRef = useRef<Prefetcher | null>(null);
  const highlighterRef = useRef<Highlighter | null>(null);
  const tabLockRef = useRef<TabLock | null>(null);
  const mediaSessionRef = useRef<MediaSessionController | null>(null);
  const docIdRef = useRef<string | null>(null);
  const lastSettingsKeyRef = useRef<string | null>(null);
  const lastPlayheadChunkRef = useRef<string | null>(null);
  const [volume, setVolumeState] = useState<number>(() => loadStoredVolume());
  // "Latest value" ref (see the block below) -- the engine-(re)creation
  // effect only depends on `[doc?.id, doc?.status, text, chunks.length]`,
  // so it needs a live read of `volume` rather than whatever was closed
  // over when that effect was last defined.
  const volumeRef = useRef(volume);
  volumeRef.current = volume;
  /** True while the user is browsing a chapter (via the sidebar) other
   * than the one actually playing — see `chapterBrowsing.ts` and
   * `syncChapterForChunk` below. A plain ref: nothing renders differently
   * off this value directly, it only gates whether natural playback is
   * allowed to call `setCurrentChapter`. */
  const browsingChapterRef = useRef(false);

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

  /** The first PLAYABLE chunk in document order, or the literal first
   * chunk if every single one happens to be skipped (e.g. skip toggles
   * somehow cover the entire document) — better to start somewhere than
   * play nothing at all. Used to pick where a freshly opened document
   * with no saved reading position starts: `chunks[0]` alone isn't
   * skip-aware, so without this, a document whose very first chunk is
   * skippable-and-skipped (front matter, by default — see
   * `skip_front_matter`) would still have that chunk primed and played on
   * the first Play click, defeating the toggle's whole purpose for
   * exactly the case it exists for. */
  function firstPlayableChunk(chunks: Chunk[], blockMap: Map<string, Block>, doc: Document): Chunk | undefined {
    const ordered = [...chunks].sort((a, b) => a.index - b.index);
    return playableChunks(ordered, blockMap, doc)[0] ?? ordered[0];
  }

  /** The next non-skipped chunk after `chunkId` in document order, or
   * `undefined` at (or past) the end. Used by `onNeedChunk` below to walk
   * forward re-delivering a contiguous run of still-cached chunks after a
   * seek — see that callback's docstring. */
  function nextPlayableChunkId(chunkId: string): string | undefined {
    const ordered = [...chunksRef.current].sort((a, b) => a.index - b.index);
    const idx = ordered.findIndex((c) => c.id === chunkId);
    if (idx === -1) return undefined;
    for (let i = idx + 1; i < ordered.length; i++) {
      if (!isChunkSkippedFn(ordered[i])) return ordered[i].id;
    }
    return undefined;
  }

  /** Keeps `currentChapterId` (and therefore which chapter `TextView`
   * renders) in sync with whatever chunk is actually playing. Without
   * this, playback crossing a chapter boundary — either by an explicit
   * seek (click/ArrowLeft-Right/chapterNav) OR by plain uninterrupted
   * forward playback running past the last sentence of a chapter — leaves
   * `TextView` showing the OLD chapter's blocks: the newly-active
   * sentence has no `[data-sentence-id]` element there for `.current-
   * sentence`/`.current-word` to attach to, so the highlight silently
   * disappears (and stays gone) until the user manually clicks the right
   * chapter in the sidebar. `chapterNav` (Shift+Arrow) already switched
   * chapters explicitly; this makes every OTHER path (natural playback
   * via the Highlighter, and any seek) do the same. */
  function syncChapterForChunk(chunkId: string): void {
    if (!shouldSyncChapterOnPlayback(browsingChapterRef.current)) return;
    const chunk = chunksRef.current.find((c) => c.id === chunkId);
    const chapterId = chapterIdForChunk(chunk, blockMapRef.current);
    if (chapterId && chapterId !== useReaderStore.getState().currentChapterId) {
      setCurrentChapter(chapterId);
    }
  }

  /** The sidebar (`Reader.tsx`) calls this instead of `setCurrentChapter`
   * directly — it additionally starts/stops "browsing" (see
   * `chapterBrowsing.ts`) depending on whether the clicked chapter differs
   * from whatever chapter is actually playing right now. */
  function browseChapter(chapterId: string): void {
    const playingChunkId = useAudioStore.getState().currentChunkId;
    const playingChunk = playingChunkId
      ? chunksRef.current.find((c) => c.id === playingChunkId)
      : undefined;
    const playingChapterId = chapterIdForChunk(playingChunk, blockMapRef.current);
    browsingChapterRef.current = nextBrowsingState(browsingChapterRef.current, {
      type: "sidebarClick",
      clickedChapterId: chapterId,
      playingChapterId,
    });
    setCurrentChapter(chapterId);
  }

  /** The chapter the *voice* is in right now: the highlighted sentence's
   * chapter, falling back to the playing chunk's (the sentence map is the
   * finer signal -- it's also set while idle at a restored position, where
   * a chunk is primed but nothing is playing). */
  function playingChapterId(): string | null {
    const sentenceId = useAudioStore.getState().currentSentenceId;
    const sentence = sentenceId ? sentenceMapRef.current.get(sentenceId) : undefined;
    const fromSentence = sentence ? blockMapRef.current.get(sentence.block_id)?.chapter_id : undefined;
    if (fromSentence) return fromSentence;
    const chunkId = useAudioStore.getState().currentChunkId;
    const chunk = chunkId ? chunksRef.current.find((c) => c.id === chunkId) : undefined;
    return chapterIdForChunk(chunk, blockMapRef.current);
  }

  /** Re-centres the reader on the sentence being read (player bar button).
   * Two halves, because the user can be away from the live sentence in two
   * different ways: browsing another chapter entirely (fixed by ending
   * browsing and switching `currentChapterId` back -- `TextView` only
   * renders one chapter's blocks), and simply having scrolled within the
   * right chapter (fixed by the nonce, which `TextView`'s scroll effect
   * watches). Deliberately NOT a seek: nothing about playback changes. */
  function recenter(): void {
    browsingChapterRef.current = nextBrowsingState(browsingChapterRef.current, { type: "explicitNav" });
    const chapterId = playingChapterId();
    if (chapterId && chapterId !== useReaderStore.getState().currentChapterId) {
      setCurrentChapter(chapterId);
    }
    requestRecenter();
  }

  /** Saves the engine's position to the document that position is IN —
   * `docId` (the id the calling effect captured) or, for the live callers
   * (`pause()`), whatever document is open now.
   *
   * Addressing the write by id is the whole point: this also runs from an
   * effect cleanup and from unmount, both of which fire *after*
   * `openDocument` has already switched the store to the next document, so
   * the old `updatePosition` (which routed to `currentDocId`) stamped the
   * document being *left* onto the document being *opened* — see
   * `store/reader.ts`'s `updateDocumentPositionById` docstring for what
   * that did to real books.
   *
   * The `audio.docId` check is the same guard from the other side: the
   * sentence id comes from the audio store, which is re-initialised per
   * document (`initForDoc`), so a mismatch means the engine and the
   * sentence describe different books and there is nothing truthful to
   * save. */
  function persistPositionNow(docId?: string, opts?: { keepalive?: boolean }): void {
    const d = docRef.current;
    const targetId = docId ?? d?.id;
    if (!targetId || !engineRef.current) return;
    const audio = useAudioStore.getState();
    if (audio.docId !== targetId) return;
    const pos = engineRef.current.currentPosition();
    const sentenceId = audio.currentSentenceId;
    if (!pos || !sentenceId) return;
    // `position_offset_s` is an offset INTO THE SAVED SENTENCE'S CHUNK --
    // that's how it's read back (`resyncPositionFromServer`/the initial
    // prime both apply it to `chunkForSentence(position_sentence_id)`). The
    // engine's offset is into whatever chunk the engine is on, and at a
    // chunk boundary the (2 Hz) sentence and the (live) engine chunk can be
    // one chunk apart -- pairing those two numbers would restore a spot
    // that never existed. Save the offset only while they agree.
    const sentenceChunk = chunkForSentence(chunksRef.current, sentenceId);
    const offsetS = sentenceChunk && sentenceChunk.id === pos.chunkId ? pos.offsetS : 0;
    void updateDocumentPositionById(
      targetId,
      { position_sentence_id: sentenceId, position_offset_s: offsetS },
      opts,
    );
  }

  /** (Re)creates the Prefetcher for `doc`'s current (engine, voice, speed)
   * settings. Idempotent — a no-op if that key hasn't actually changed.
   *
   * On an actual engine/voice switch mid-doc, resumes at the same chunk
   * (chunking is engine-independent) from its start — the exact
   * same-sentence offset isn't knowable until the new engine's word
   * timings are decoded, so this is a coarse (chunk-granularity, usually
   * 1-3 sentences) approximation of "resume at the same sentence".
   *
   * A PURE speed change is different (M8.3): it's the same underlying
   * audio, just re-stretched, so the exact offset IS knowable — scale it
   * by `oldRate / newRate` (both settings' stretched-time offsets refer to
   * the same point in the original 1.0x audio) instead of restarting the
   * chunk from 0. */
  function ensurePrefetcherForSettings(d: Document): void {
    if (!d.engine_id || !d.voice_id) return;
    const key = `${d.engine_id}|${d.voice_id}|${api.formatSpeed(d.speed)}`;
    if (key === lastSettingsKeyRef.current) return;
    const isFirstForDoc = lastSettingsKeyRef.current === null;
    const previousKey = lastSettingsKeyRef.current;
    lastSettingsKeyRef.current = key;

    const previousPosition = engineRef.current?.currentPosition() ?? null;
    // Same engine+voice, only the speed part of the key differs -- see the
    // docstring above. `previousKey`'s shape is guaranteed to be
    // `${engine_id}|${voice_id}|${formatSpeed}` (built the same way `key`
    // just was), so splitting it back apart is safe.
    const previousKeyParts = previousKey ? previousKey.split("|") : null;
    const isSpeedOnlyChange =
      previousKeyParts !== null &&
      previousKeyParts[0] === d.engine_id &&
      previousKeyParts[1] === d.voice_id;

    prefetcherRef.current?.destroy();
    const settingsKey = { e: d.engine_id, v: d.voice_id, s: api.formatSpeed(d.speed) };
    useAudioStore.getState().setSettingsKey(settingsKey);
    // `setSettingsKey` always forces `playbackState` to "buffering" — correct
    // for a *live* engine/voice/speed switch (the plan's M5 "shows buffering
    // + StatusBanner" behavior), but wrong for the very first settings
    // assignment on a freshly opened document: that's just priming, nothing
    // is playing or buffering yet, and a stray "buffering" here makes
    // `toggle()` treat the very first Play click as a *pause* (since
    // "buffering" is one of its "already active" states) — the user's first
    // click would silently no-op instead of starting playback. Only a real
    // switch (isFirstForDoc === false) should show buffering.
    if (isFirstForDoc) {
      useAudioStore.getState().setPlaybackState("idle");
    }

    let startChunkId = firstPlayableChunk(chunksRef.current, blockMapRef.current, d)?.id;
    if (isFirstForDoc && d.position_sentence_id) {
      const savedChunk = chunkForSentence(chunksRef.current, d.position_sentence_id);
      if (savedChunk) startChunkId = savedChunk.id;
    }
    if (!isFirstForDoc && previousPosition) {
      startChunkId = previousPosition.chunkId;
      lastPlayheadChunkRef.current = null;
      // Rescaled seek-in-place for a pure speed change (M8.3, via
      // `rescaleSeekOffsetS`); coarse chunk-start restart (offset 0) for a
      // genuine engine/voice switch, as before.
      const resumeOffsetS = isSpeedOnlyChange
        ? rescaleSeekOffsetS(previousPosition.offsetS, Number(previousKeyParts![2]), d.speed)
        : 0;
      engineRef.current?.seekToChunk(startChunkId, resumeOffsetS);
    }

    if (!startChunkId) return;

    const prefetcher = new Prefetcher({
      docId: d.id,
      settings: settingsKey,
      chunks: chunksRef.current,
      isChunkSkipped: isChunkSkippedFn,
      audioUrl: api.audioUrl,
      decodeAudioData,
      stretchBuffer: stretchAudioBuffer,
      startChunkId,
      onDecoded: (chunkId, payload) => {
        decodedChunks.set(chunkId, {
          buffer: payload.buffer,
          words: payload.words,
          timingSource: payload.timingSource,
          durationS: payload.durationS,
        });
        useAudioStore.getState().markChunkStatus(chunkId, payload.degraded ? "degraded" : "ready");
        // Content is cached above regardless -- still useful on a future
        // seek back onto this chunk under whatever generation is current
        // then. Only the *scheduling* is generation-gated: `schedule()`
        // itself drops it if stale and it isn't what's currently wanted
        // (see `AudioEngine`'s "Seek generations" docstring).
        const chunk = chunksRef.current.find((c) => c.id === chunkId);
        engineRef.current?.schedule({ id: chunkId }, payload.buffer, chunk?.gap_before_ms ?? 0, payload.generation);
      },
      onFailed: (chunkId, error) => {
        useAudioStore.getState().markChunkStatus(chunkId, "failed", error);
      },
      postPriority: api.postSynthesisPriority,
      getGeneration: () => engineRef.current?.getGeneration() ?? 0,
      // Only fetch/request synthesis while playback is active -- opening a
      // document (or switching its voice while paused) must not start the
      // GPU. The playbackState effect below arms/disarms from here on.
      armed: isActivePlaybackState(useAudioStore.getState().playbackState),
    });
    prefetcherRef.current = prefetcher;
    // Re-point the shared cache's eviction callback at the Prefetcher that's
    // actually live now — see `DecodedChunkCache`/`Prefetcher.onEvicted`
    // docstrings for why this is required to un-stall a seek back onto an
    // evicted chunk.
    decodedChunks.setOnEvict((chunkId) => prefetcherRef.current?.onEvicted(chunkId));
    prefetcher.setPlayhead(startChunkId);
  }

  // --- Synthesis follows playback, not "document open". ---
  // Active playback: arm the prefetcher (fetch + priority requests) and
  // tell the scheduler this doc is playing so it forward-fills ahead of the
  // playhead. Paused/idle/ended: disarm and tell the scheduler to stop --
  // unless the user opted the doc into background generation, which the
  // server keeps going regardless (see scheduler.py `pause()`).
  const playbackState = useAudioStore((s) => s.playbackState);
  useEffect(() => {
    const d = docRef.current;
    if (!d || d.status !== "ready") return;
    if (isActivePlaybackState(playbackState)) {
      prefetcherRef.current?.arm();
      void api.postSynthesisResume(d.id).catch(() => {});
    } else {
      prefetcherRef.current?.disarm();
      void api.postSynthesisPause(d.id).catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playbackState, doc?.id]);

  // Leaving a document (navigating to another one / closing it) counts as
  // stopping: the scheduler's playing mark would otherwise linger for the
  // TTL (~15 min) after the reader is gone.
  useEffect(() => {
    const id = doc?.id;
    if (!id) return;
    return () => {
      void api.postSynthesisPause(id).catch(() => {});
    };
  }, [doc?.id]);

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
      // M9: which of the two output routes to use for the running
      // browser -- see `mediaSession.ts`'s `needsMediaStreamRoute()` and
      // `AudioEngine.ts`'s `routeThroughMediaStream` docstrings for the
      // full cross-browser reasoning. Read from the global `navigator`
      // directly (not `mediaSessionRef.current`) so this doesn't depend on
      // effect-ordering between this doc-dependent effect and the
      // mount-once Media Session effect below -- both would normally have
      // already run by the time a doc loads (it's fetched async), but this
      // is pure and cheap enough not to lean on that.
      routeThroughMediaStream: needsMediaStreamRoute(typeof navigator !== "undefined" ? navigator : undefined),
      hasMoreAfter: (chunkId) => {
        const d = docRef.current;
        if (!d) return false;
        return hasPlayableAfter(chunksRef.current, blockMapRef.current, d, chunkId);
      },
      onNeedChunk: (chunkId) => {
        // Extract the walk logic into `walkOnNeedChunk` for testability.
        // See `needChunk.ts` for the full docstring on the walk algorithm.
        const deps: NeedChunkDeps<ReturnType<typeof decodedChunks.get>> = {
          getCached: (id) => decodedChunks.get(id),
          resetDeliveryAnchor: (id) => {
            prefetcherRef.current?.resetDeliveryAnchor(id);
          },
          schedule: (id, cached) => {
            if (cached) {
              const chunk = chunksRef.current.find((c) => c.id === id);
              // Synchronous within the `seekToChunk()` call that triggered
              // this walk, so "current generation" here always matches
              // what `AudioEngine` just set -- tagged explicitly anyway for
              // clarity/symmetry with the async `onDecoded` path above.
              engineRef.current?.schedule(
                { id },
                cached.buffer,
                chunk?.gap_before_ms ?? 0,
                engineRef.current?.getGeneration(),
              );
            }
          },
          nextPlayableChunkId,
          requestChunk: (id) => {
            prefetcherRef.current?.requestChunk(id);
          },
        };
        walkOnNeedChunk(chunkId, deps);
      },
    });
    engine.setListener((s) => {
      useAudioStore.getState().setPlaybackState(s);
      // Tell other tabs to pause the instant playback actually starts (not
      // "loading"/"buffering"/"seeking") -- see `lib/tabLock.ts`.
      if (s === "playing") tabLockRef.current?.announcePlay(doc.id);
      // M9: on the MediaStream route this points the anchor element at the
      // engine's REAL output (a no-op on the inaudible-anchor route -- see
      // `MediaSessionController.setStream()`); must run before
      // `setPlaybackState()` below so the element has something real to
      // play by the time that calls `play()` on it.
      mediaSessionRef.current?.setStream(engine.getMediaStream());
      // Drives both `navigator.mediaSession.playbackState` and the anchor
      // <audio> element that earns this tab an OS media session in the
      // first place -- see `mediaSession.ts`'s module docstring.
      mediaSessionRef.current?.setPlaybackState(toMediaSessionPlaybackState(s));
    });
    engineRef.current = engine;
    engine.setGain(volumeRef.current);

    // Prevent clock jitter at chunk boundaries by making playhead updates atomic:
    // - When chunkId changes (chunk boundary): call setPlayhead() IMMEDIATELY with
    //   chunk-change work (sentence/highlight/chapter sync, playback duration record)
    //   to ensure currentChunkId and positionOffsetS never get out of sync
    // - Otherwise (same chunk): throttle positionOffsetS updates to ~4 Hz (250ms)
    //   for smooth clock animation without excessive re-renders
    // - Sentence/word highlight updates kept at existing 2 Hz cadence (500ms)
    let lastPositionOffsetMs = 0;
    let lastSentenceId: string | null = null;
    let lastWordIndex: number | null = null;
    // Feeds the Media Session's `setPositionState` -- WHOLE-DOCUMENT
    // duration/position, not "duration/position within the currently-
    // playing chunk" (M9 fix; see `wholeDocumentPositionState`'s docstring
    // in `playbackMath.ts` for the full reasoning, including why this
    // isn't a call into `PlayerBar`'s `computeClock` despite that being
    // "the" whole-document estimate elsewhere in the app -- short version:
    // that would be a real circular import AND the same component ->
    // player-internals layering inversion the comment this replaces
    // already called out, and `PlayerBar.tsx` is off limits to refactor
    // under this change). Reporting a single ~10s chunk's duration here
    // was the M9 bug: the OS believed it was playing a ~10s track that
    // restarted every chunk, making the lock-screen scrubber meaningless.
    // `chunkDurationsS` (`useAudioStore`) is the server-synthesized
    // per-chunk duration array fetched/refreshed elsewhere in this file
    // (`getChunkDurations`) -- real numbers for the WHOLE document, not
    // just chunks this session has happened to decode, and the same array
    // `PlayerBar`'s visible clock reads, so the two agree whenever both
    // have the same data. Returns `null` (cleared, not a guessed number)
    // when nothing real is known yet -- see that function's docstring.
    // Duration/position/playbackRate math extracted to `mediaPositionStateFor`
    // (`playbackMath.ts`) -- including the M8 fix that `playbackRate` is
    // ALWAYS 1 (the audio reaching the OS is already time-stretched to the
    // configured speed, client-side since M8 / ffmpeg-derived before it, so
    // position genuinely advances 1:1 with the wall clock; reporting the
    // document's speed here made the OS lock screen extrapolate position
    // faster than it actually moves -- a pre-existing bug, fixed while
    // touching this).
    const updateMediaPositionState = (chunkId: string, offsetS: number) => {
      const chunkIndex = chunksRef.current.findIndex((c) => c.id === chunkId);
      const whole = wholeDocumentPositionState(
        useAudioStore.getState().chunkDurationsS,
        chunkIndex,
        offsetS,
        docRef.current?.speed ?? 1,
      );
      mediaSessionRef.current?.setPositionState(mediaPositionStateFor(whole?.durationS, whole?.positionS ?? 0));
    };
    const throttledOnUpdate = (chunkId: string, result: any, offsetS: number) => {
      const now = Date.now();
      const chunkIdChanged = chunkId !== lastPlayheadChunkRef.current;

      if (chunkIdChanged) {
        // Chunk boundary: update playhead IMMEDIATELY (atomic), then handle chunk-change work
        useAudioStore.getState().setPlayhead(chunkId, offsetS);
        lastPositionOffsetMs = now;

        lastPlayheadChunkRef.current = chunkId;
        syncChapterForChunk(chunkId);
        prefetcherRef.current?.setPlayhead(chunkId);
        updateMediaPositionState(chunkId, offsetS);
      } else {
        // Same chunk: throttle positionOffsetS updates to ~4 Hz (250ms)
        if (now - lastPositionOffsetMs >= 250) {
          lastPositionOffsetMs = now;
          useAudioStore.getState().setPlayhead(chunkId, offsetS);
          updateMediaPositionState(chunkId, offsetS);
        }
      }

      // The highlight is NOT throttled: it must land on every word, and
      // words are short. At the speeds this is actually used at, plenty of
      // words ("and", "the", "to") last 50-100ms, so any time-based gate
      // here skips several words and then lands on whichever one happened
      // to be current when the gate reopened -- which reads as the
      // highlight jumping to random words rather than following the voice.
      // `Highlighter` already calls `onUpdate` only when the
      // (sentence, word) pair changes (plus a 4 Hz clock tick), so this is
      // at most one store write per spoken word; `TextView` memoizes per
      // block so only the block holding the active sentence re-renders.
      if (result.sentenceId !== lastSentenceId || result.wordIndex !== lastWordIndex) {
        lastSentenceId = result.sentenceId;
        lastWordIndex = result.wordIndex;
        useAudioStore.getState().setPosition(chunkId, result.sentenceId, result.wordIndex, offsetS);
      }
    };

    const highlighter = new Highlighter({
      engine,
      getChunkInfo: (id) => chunkInfoMapRef.current.get(id),
      getWordTimings: (id) => decodedChunks.get(id)?.words,
      getTimingSource: (id) => decodedChunks.get(id)?.timingSource,
      getSentenceRanges: (info) => {
        const chunk = chunksRef.current.find((c) => c.id === info.id);
        return chunk ? sentenceRangesForChunk(chunk, sentenceMapRef.current) : [];
      },
      onUpdate: throttledOnUpdate,
    });
    highlighter.start();
    highlighterRef.current = highlighter;

    // Prime at the saved position (deliverable 7) — no autoplay. With no
    // saved position, prime at the first PLAYABLE chunk rather than the
    // literal first chunk — see `firstPlayableChunk`'s docstring.
    const startChunk =
      (doc.position_sentence_id && chunkForSentence(chunks, doc.position_sentence_id)) ||
      firstPlayableChunk(chunks, blockMap, doc);
    if (startChunk) {
      engine.primeAt(startChunk.id, doc.position_sentence_id ? doc.position_offset_s : 0);
      // Seed the store's highlight directly: the Highlighter's rAF loop is
      // already running (started below) but nothing has been `schedule()`d
      // yet, so `AudioEngine.getChunkTiming()` would return undefined and
      // `computeHighlight`'s no-information fallback correctly reports
      // `null` now (see Highlighter.ts) rather than guessing the chunk's
      // first sentence — which used to visibly show the wrong sentence
      // highlighted whenever the saved position was a later sentence within
      // the same chunk. Without this seed there'd be no highlight at all
      // (and nothing for TextView to scroll to) until real playback starts.
      const initialSentenceId =
        (doc.position_sentence_id && chunkForSentence(chunks, doc.position_sentence_id) && doc.position_sentence_id) ||
        sentenceRangesForChunk(startChunk, sentenceMapRef.current)[0]?.id ||
        null;
      useAudioStore
        .getState()
        .setPosition(startChunk.id, initialSentenceId, null, doc.position_sentence_id ? doc.position_offset_s : 0);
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

  // --- Fetch chunk durations when engine/voice changes ---
  useEffect(() => {
    if (!doc || !doc.engine_id || !doc.voice_id) return;
    void api.getChunkDurations(doc.id, doc.engine_id, doc.voice_id).then((res) => {
      useAudioStore.getState().setChunkDurations(res.durations);
    }).catch(() => {
      // Silently ignore errors on fetching durations
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id, doc?.engine_id, doc?.voice_id]);

  // --- Retry chunks the Prefetcher gave up on (410) once the doc's active
  // engine is reachable again -- a 410 is not permanent (see Prefetcher's
  // docstring and the API's Scheduler.reset_failed_for_engine, which
  // re-queues such chunks the moment EngineManager reports the engine
  // reachable). `engines` is kept live by the app's global `engine.status`
  // SSE subscription (see App.tsx / store/reader.ts), so this reacts
  // within one poll/event of the engine actually coming back -- no page
  // reload needed. ---
  const activeEngineAvailability = engines.find((e) => e.id === doc?.engine_id)?.availability ?? null;
  useEffect(() => {
    if (!activeEngineAvailability) return;
    if (activeEngineAvailability !== "unreachable" && activeEngineAvailability !== "error") {
      prefetcherRef.current?.retryFailed();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeEngineAvailability]);

  // --- Position persistence: every 5s while playing, and on unload. ---
  // Every save here names `id` explicitly (the document this effect was set
  // up for), never "the open document": the cleanup and a late interval tick
  // both run after the store has moved on to the next document. `save` also
  // has to be its own wrapper rather than `persistPositionNow` itself --
  // `beforeunload` would otherwise hand it the Event as its `docId`.
  useEffect(() => {
    const id = doc?.id;
    if (!id) return;
    const save = () => persistPositionNow(id);
    // A plain `fetch()` started from `beforeunload` is routinely cancelled
    // as the page goes away -- which is precisely the save that matters
    // most (closing the tab mid-chapter). `keepalive` is what makes the
    // browser promise to finish it after the document is gone.
    const saveOnUnload = () => persistPositionNow(id, { keepalive: true });
    const interval = setInterval(() => {
      if (useAudioStore.getState().playbackState === "playing") save();
    }, POSITION_SAVE_INTERVAL_MS);
    window.addEventListener("beforeunload", saveOnUnload);
    return () => {
      clearInterval(interval);
      window.removeEventListener("beforeunload", saveOnUnload);
      save();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id]);

  // --- Per-doc SSE: chunk.ready / chunk.failed (see the pinned M3
  // contract — one event per chunk, not a batch). Also refresh durations
  // on chunk.ready, debounced to avoid hammering the API. ---
  const durationsRefreshTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (!doc) return;
    const sub = subscribeToEvents(docEventsUrl(doc.id), {
      "chunk.ready": (evt: ChunkReadyEvent) => {
        useAudioStore.getState().markChunkStatus(evt.chunk_id, evt.degraded ? "degraded" : "ready");
        prefetcherRef.current?.onChunkReadyEvent(evt.chunk_id);
        // A chunk landing ready is a sign the engine is producing audio
        // again in general (not just for this one chunk) -- revive
        // anything else the Prefetcher had given up on too, rather than
        // waiting out each one's own backoff timer.
        prefetcherRef.current?.retryFailed();
        // Debounce duration refresh by at least 2 seconds
        if (durationsRefreshTimeoutRef.current) clearTimeout(durationsRefreshTimeoutRef.current);
        durationsRefreshTimeoutRef.current = setTimeout(() => {
          if (doc?.engine_id && doc?.voice_id) {
            void api.getChunkDurations(doc.id, doc.engine_id, doc.voice_id).then((res) => {
              useAudioStore.getState().setChunkDurations(res.durations);
            }).catch(() => {
              // Silently ignore errors on refreshing durations
            });
          }
        }, 2000);
      },
      "chunk.failed": (evt: ChunkFailedEvent) => {
        useAudioStore.getState().markChunkStatus(evt.chunk_id, "failed", evt.error);
      },
    });
    return () => {
      sub.close();
      if (durationsRefreshTimeoutRef.current) clearTimeout(durationsRefreshTimeoutRef.current);
    };
  }, [doc?.id, doc?.engine_id, doc?.voice_id]);

  // Full teardown on unmount.
  useEffect(() => {
    return () => {
      highlighterRef.current?.stop();
      prefetcherRef.current?.destroy();
      engineRef.current?.destroy();
      decodedChunks.setOnEvict(undefined);
    };
  }, []);

  // --- Cross-tab lock: pause THIS tab the instant another tab starts
  // playing (see `lib/tabLock.ts`) -- without it, opening the reader in a
  // second tab and pressing play lets two `AudioEngine`s run at once, each
  // wired straight to the speakers. Mount-once and doc-independent: a
  // single tab-wide lock covers every doc this tab opens, not just the one
  // open when the lock was created (`pause()` below is a hoisted function
  // declaration, so it's safe to reference here even though it's defined
  // later in this component). ---
  useEffect(() => {
    const lock = new TabLock({
      onForcePause: (docId) => {
        if (docRef.current?.id === docId) pause();
      },
    });
    tabLockRef.current = lock;
    return () => {
      lock.destroy();
      tabLockRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // --- Media Session (OS/hardware media-key, Bluetooth-headset, MPRIS
  // integration) -- see `player/mediaSession.ts`'s module docstring for why
  // this is needed at all for a Web-Audio-only player. Mount-once and
  // doc-independent, like the TabLock effect above: one controller for the
  // tab's lifetime, wired to hoisted function declarations (`play`,
  // `pause`, `chapterNav`, `seekByOffset`) so it always calls whatever doc
  // is current via their own ref reads, not a stale closure. ---
  useEffect(() => {
    const controller = new MediaSessionController({
      onPlay: () => void play(),
      onPause: () => pause(),
      // No distinct "stop" behavior in this app's model (nothing to
      // unload/close mid-session) -- treat it the same as pause.
      onStop: () => pause(),
      onPreviousTrack: () => chapterNav(-1),
      onNextTrack: () => chapterNav(1),
      onSeekBackward: (offsetS) => seekByOffset(-offsetS),
      onSeekForward: (offsetS) => seekByOffset(offsetS),
    });
    controller.attach();
    mediaSessionRef.current = controller;
    return () => {
      controller.detach();
      mediaSessionRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // --- Media Session metadata: title = the chapter actually playing (or
  // about to resume), artist = the document title, album = "<engine
  // display name> · <voice name>". Recomputed whenever any of those
  // inputs change -- including `currentChunkId`, so metadata tracks
  // playback crossing a chapter boundary the same way `syncChapterForChunk`
  // keeps `TextView` in sync (see that function's docstring). ---
  useEffect(() => {
    const controller = mediaSessionRef.current;
    if (!controller) return;
    if (!doc) {
      controller.setMetadata(null);
      return;
    }
    const chunk = currentChunkId ? chunks.find((c) => c.id === currentChunkId) : undefined;
    const chapterId = chapterIdForChunk(chunk, blockMap);
    const chapterTitle = (chapterId && text?.chapters.find((c) => c.id === chapterId)?.title) || doc.title;
    const engine = engines.find((e) => e.id === doc.engine_id);
    const voiceName = engine?.voices.find((v) => v.id === doc.voice_id)?.name;
    const album = engine ? [engine.display_name, voiceName].filter(Boolean).join(" · ") : "";
    controller.setMetadata({ title: chapterTitle, artist: doc.title, album });
  }, [doc, currentChunkId, chunks, blockMap, text, engines]);

  /** Re-fetches this doc's saved position from the server and, if it
   * differs from wherever the engine currently is, re-primes the seek
   * target — WITHOUT starting playback. Paired with the cross-tab lock
   * above: when another tab plays (and, per that lock, pauses THIS tab),
   * that other tab's own periodic/pause-time position saves
   * (`PUT /api/docs/{id}/position`) are the only record of how far it
   * got — this is what lets a paused tab regaining focus pick that up
   * without a page reload. A no-op while this tab is itself actively
   * playing (never disturb live playback) — re-checked after the await in
   * case playback started while the fetch was in flight. */
  async function resyncPositionFromServer(): Promise<void> {
    const d = docRef.current;
    if (!d || !engineRef.current) return;
    if (isActivePlaybackState(useAudioStore.getState().playbackState)) return;
    let fresh: Document;
    try {
      fresh = await api.getDocument(d.id);
    } catch {
      return; // network hiccup -- the next visibilitychange retries
    }
    if (docRef.current?.id !== d.id) return; // doc switched while awaiting
    if (isActivePlaybackState(useAudioStore.getState().playbackState)) return;
    if (!fresh.position_sentence_id || !engineRef.current) return;
    const chunk = chunkForSentence(chunksRef.current, fresh.position_sentence_id);
    if (!chunk) return;
    const sentence = sentenceMapRef.current.get(fresh.position_sentence_id);
    const words = decodedChunks.get(chunk.id)?.words;
    const offset = sentence
      ? offsetForSentenceInChunk(
          chunk,
          { id: fresh.position_sentence_id, charStart: sentence.char_start, charEnd: sentence.char_end },
          words,
        )
      : fresh.position_offset_s;
    const cur = engineRef.current.currentPosition();
    if (cur && cur.chunkId === chunk.id && Math.abs(cur.offsetS - offset) < 0.5) return; // already there
    prefetcherRef.current?.resetDeliveryAnchor(chunk.id);
    lastPlayheadChunkRef.current = chunk.id;
    engineRef.current.seekToChunk(chunk.id, offset);
    prefetcherRef.current?.setPlayhead(chunk.id);
    syncChapterForChunk(chunk.id);
  }

  // --- Cross-tab position resync: a paused tab regaining focus picks up
  // wherever the doc's position was last saved (e.g. by another tab that
  // played and paused it since) -- see `resyncPositionFromServer`. ---
  useEffect(() => {
    if (!doc) return;
    function onVisibilityChange(): void {
      if (document.visibilityState === "visible") void resyncPositionFromServer();
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id]);

  /** "Actively playing" per the plan's `toggle()` semantics — used both to
   * decide whether `toggle()` should pause vs. play, and to decide whether
   * `seekToSentence` needs to explicitly start playback afterward. */
  function isActivePlaybackState(s: PlaybackState): boolean {
    return s === "playing" || s === "buffering" || s === "seeking" || s === "loading";
  }

  function seekToSentence(sentenceId: string): void {
    const chunk = chunkForSentence(chunksRef.current, sentenceId);
    if (!chunk || !engineRef.current) return;
    browsingChapterRef.current = nextBrowsingState(browsingChapterRef.current, { type: "explicitNav" });
    syncChapterForChunk(chunk.id);
    const wasActive = isActivePlaybackState(engineRef.current.getState());
    const sentence = sentenceMapRef.current.get(sentenceId);
    const words = decodedChunks.get(chunk.id)?.words;
    const offset = sentence
      ? offsetForSentenceInChunk(
          chunk,
          { id: sentenceId, charStart: sentence.char_start, charEnd: sentence.char_end },
          words,
        )
      : 0;
    // Seed the store at the seek target, exactly as the initial prime does
    // (see the `primeAt` block above). The Highlighter can't name a sentence
    // until this chunk's audio is decoded -- which may never happen, if the
    // seek lands on a chunk that still has to be synthesized -- so until
    // then `currentSentenceId` would still be the sentence the user just
    // LEFT, and any save in that window (leaving the reader, closing the
    // tab, the 5s tick) would write that stale sentence as the reading
    // position instead of the one they clicked.
    useAudioStore.getState().setPosition(chunk.id, sentenceId, null, offset);
    useAudioStore.getState().setPositionOffset(offset);
    prefetcherRef.current?.resetDeliveryAnchor(chunk.id);
    lastPlayheadChunkRef.current = chunk.id;
    engineRef.current.seekToChunk(chunk.id, offset);
    prefetcherRef.current?.setPlayhead(chunk.id);
    // Speechify behavior: clicking a sentence seeks AND starts playback if
    // the player wasn't already active — but only when it wasn't, since if
    // it WAS playing, `seekToChunk`'s synchronous `onNeedChunk` may have
    // already redelivered a cached buffer and restarted playback (consuming
    // `pendingStart`); calling `play()` again afterward would then fall
    // into AudioEngine's "no pendingStart -> restart from entries[0]"
    // branch and rewind playback.
    if (!wasActive) engineRef.current.play();
  }

  function seekRelativeSentence(dir: 1 | -1): void {
    const ids = orderedSentenceIds(chunksRef.current);
    if (ids.length === 0) return;
    const curId = useAudioStore.getState().currentSentenceId;
    const curIdx = curId ? ids.indexOf(curId) : -1;
    const nextIdx = Math.min(Math.max(curIdx + dir, 0), ids.length - 1);
    const targetId = ids[nextIdx];
    if (targetId && targetId !== curId) {
      seekToSentence(targetId);
    }
  }

  /** Media Session `seekbackward`/`seekforward` (double-tap-and-hold on a
   * headset, a hardware "skip 10s" key, etc.) -- moves `deltaS` seconds
   * (negative = backward) from wherever the engine currently is, walking
   * across chunk boundaries as needed. Only walks through chunks whose
   * real decoded duration is already known (`decodedChunks`); hitting an
   * undecoded chunk stops the walk there rather than guessing at a WPM
   * estimate the way `PlayerBar`'s clock display does, since landing a few
   * seconds off within a chunk is harmless but landing in the wrong chunk
   * entirely (from a bad estimate) isn't. A no-op if nothing is primed yet
   * or the current chunk isn't in `chunks` (shouldn't happen in practice). */
  function seekByOffset(deltaS: number): void {
    const engine = engineRef.current;
    if (!engine) return;
    const pos = engine.currentPosition();
    if (!pos) return;
    // Walk math extracted to `walkSeekOffset` (`playbackMath.ts`) -- it
    // just adds up whatever `durationS`s it's handed, which as of M8 are
    // already in stretched (post-speed) seconds (`Prefetcher` scales them
    // by `1/rate` at decode time), matching `pos.offsetS`'s own units
    // (derived from the same pre-stretched buffers), so this needs no
    // speed-awareness of its own.
    const orderedIds = [...chunksRef.current]
      .sort((a, b) => a.index - b.index)
      .filter((c) => !isChunkSkippedFn(c))
      .map((c) => c.id);
    const result = walkSeekOffset(orderedIds, (id) => decodedChunks.get(id)?.durationS, pos.chunkId, pos.offsetS, deltaS);
    if (!result) return;
    const targetChunk = chunksRef.current.find((c) => c.id === result.chunkId);
    if (!targetChunk) return;
    browsingChapterRef.current = nextBrowsingState(browsingChapterRef.current, { type: "explicitNav" });
    syncChapterForChunk(targetChunk.id);
    const wasActive = isActivePlaybackState(engine.getState());
    prefetcherRef.current?.resetDeliveryAnchor(targetChunk.id);
    lastPlayheadChunkRef.current = targetChunk.id;
    engine.seekToChunk(targetChunk.id, result.offsetS);
    prefetcherRef.current?.setPlayhead(targetChunk.id);
    if (!wasActive) engine.play();
  }

  /** Shift+ArrowLeft/Right (also the sidebar's implicit prev/next, via
   * `PlayerApi.prevChapter`/`nextChapter`). Relative to the chapter that's
   * actually PLAYING (or about to resume, if idle at a restored position)
   * -- never to `currentChapterId`, which is the *browsed* chapter while
   * the user is mid-browse (see `chapterBrowsing.ts`'s `nextChapterIdForNav`
   * docstring for why: using the browsed chapter let a browse-to-the-last-
   * chapter followed by Shift+ArrowRight run off the end and silently
   * leave playback paused with no current sentence). A no-op past either
   * end of the document -- nothing here runs if `nextChapterIdForNav`
   * returns `null`, so playback is untouched and browsing (if any) stays
   * in effect. */
  function chapterNav(dir: 1 | -1): void {
    if (!text) return;
    const playingChunkId = useAudioStore.getState().currentChunkId;
    const playingChunk = playingChunkId
      ? chunksRef.current.find((c) => c.id === playingChunkId)
      : undefined;
    const playingChapterId = chapterIdForChunk(playingChunk, blockMapRef.current);
    const nextId = nextChapterIdForNav(text.chapters, playingChapterId, dir);
    if (!nextId) return;
    browsingChapterRef.current = nextBrowsingState(browsingChapterRef.current, { type: "explicitNav" });
    setCurrentChapter(nextId);
    const firstBlock = text.blocks.find((b) => b.chapter_id === nextId);
    const firstSentence = firstBlock?.sentences[0];
    if (firstSentence) {
      seekToSentence(firstSentence.id);
    }
  }

  async function play(): Promise<void> {
    const d = docRef.current;
    if (!d) return;
    browsingChapterRef.current = nextBrowsingState(browsingChapterRef.current, { type: "playFromStopped" });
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
    useAudioStore.getState().setPositionOffset(0);
    engineRef.current?.pause();
    persistPositionNow();
  }

  function toggle(): void {
    const state = useAudioStore.getState().playbackState;
    if (isActivePlaybackState(state)) {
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

  function retryFailed(): void {
    prefetcherRef.current?.retryFailed();
  }

  const value: PlayerApi = {
    isReady: !!doc && doc.status === "ready" && !!text && chunks.length > 0,
    play: () => void play(),
    pause,
    toggle,
    seekToSentence,
    seekRelativeSentence,
    nextChapter: () => chapterNav(1),
    prevChapter: () => chapterNav(-1),
    browseChapter,
    recenter,
    setSpeed,
    retryFailed,
    setEngineVoice,
    isBlockSkipped: (blockId: string) => {
      const d = docRef.current;
      return d ? isBlockSkipped(blockMapRef.current.get(blockId), d) : false;
    },
    wordsForChunk: (chunkId: string) => decodedChunks.get(chunkId)?.words,
    timingSourceForChunk: (chunkId: string) => decodedChunks.get(chunkId)?.timingSource,
    volume,
    setVolume: (v: number) => {
      const clamped = Math.min(1, Math.max(0, v));
      setVolumeState(clamped);
      engineRef.current?.setGain(clamped);
    },
  };

  return <PlayerCtx.Provider value={value}>{children}</PlayerCtx.Provider>;
}
