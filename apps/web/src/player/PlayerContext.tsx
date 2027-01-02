/** React glue that wires the framework-free `MediaElementEngine`/
 * `Prefetcher`/`Highlighter` classes to the reader/audio zustand stores and
 * exposes a small imperative API (`usePlayer()`) to `PlayerBar`/`TextView`.
 * This file is allowed to touch React — the player classes themselves
 * never do (see their module docstrings).
 *
 * The provider is deliberately thin: it composes the hooks under `hooks/`,
 * which share one mutable `PlayerRuntime` (`playerRuntime.ts`). The context
 * value is referentially stable (it only changes when `isReady` or `volume`
 * change), so `usePlayer()` consumers don't re-render on unrelated store
 * updates.
 */

import { createContext, useContext, useRef, type ReactNode } from "react";
import type { TimingSource, WordTiming } from "../api/types";
import { createPlayerRuntime, type PlayerRuntime } from "./playerRuntime";
import { usePlaybackEngine, usePlayerTeardown } from "./hooks/usePlaybackEngine";
import { usePrefetch } from "./hooks/usePrefetch";
import { usePositionPersistence } from "./hooks/usePositionPersistence";
import { useTabLock } from "./hooks/useTabLock";
import { useMediaSessionSync } from "./hooks/useMediaSessionSync";
import { useScreenOverlay } from "./hooks/useScreenOverlay";
import { useLearnerListening } from "./hooks/useLearnerListening";
import { useListeningSessions } from "./hooks/useListeningSessions";
import { usePlayerApi } from "./hooks/usePlayerApi";
import { useConnectSync } from "../connect/useConnectSync";
import { useDocRemovedSync } from "./hooks/useDocRemovedSync";
import { useDesktopReporter } from "../connect/useDesktopReporter";
import type { TransferResult } from "../connect/transfer";

export interface PlayerApi {
  isReady: boolean;
  play: () => void;
  pause: () => void;
  toggle: () => void;
  seekToSentence: (sentenceId: string, charOffset?: number) => void;
  /** Steps one sentence back (-1) or forward (+1) from the currently
   * highlighted sentence (ArrowLeft/ArrowRight shortcuts) — a no-op past
   * either end of the document. */
  seekRelativeSentence: (dir: 1 | -1) => void;
  /** Says the current sentence again slowly; pressed again, word by word; and so on. */
  saySlowly: () => void;
  /** Skip back (-1) / forward (+1) by the `skip_back_s` / `skip_forward_s`
   * setting (the player bar's skip buttons, J / L). */
  skip: (dir: 1 | -1) => void;
  /** Bookmark the sentence being played, or remove its bookmark when it has
   * one (the `B` key, player bar button). */
  toggleBookmarkHere: () => void;
  nextChapter: () => void;
  prevChapter: () => void;
  /** Sidebar chapter click (`Reader.tsx`) — browses to `chapterId` without
   * seeking; see `chapterBrowsing.ts`. `follow`: a pick in the chapter
   * list, which also decides whether the reader follows the voice (see
   * `chapterSync.ts`). */
  browseChapter: (chapterId: string, opts?: { follow?: boolean }) => void;
  /** "Take me back to what's being read" (the player bar's re-centre
   * button): opens the chapter the highlighted sentence is in (ending any
   * browsing) and asks `TextView` to scroll it back to the middle. Never
   * seeks or changes playback. */
  recenter: () => void;
  /** The reader has read up to this sentence without the voice: saves it as
   * their place, and play starts there. Makes no sound. */
  readTo: (sentenceId: string, end?: boolean) => void;
  setSpeed: (speed: number) => Promise<void>;
  /** `fromChunkId`: where the new voice starts (default: here). */
  setEngineVoice: (engineId: string, voiceId: string, fromChunkId?: string) => Promise<void>;
  /** The same voice, but its audio changed on the server (#161): fetches it
   * again and continues at the same sentence. */
  reloadAudio: () => void;
  /** Clears every chunk the Prefetcher has given up on (410) and
   * re-requests audio for everything around the playhead — a 410 is not
   * permanent (the API re-queues transient failures once the engine is
   * reachable again). Called automatically when the doc's engine reports
   * `ready`/reachable again or a `chunk.ready` SSE event arrives, and from
   * `PlayerBar`'s "Retry" button. A no-op if nothing has failed. */
  retryFailed: () => Promise<void>;
  isBlockSkipped: (blockId: string) => boolean;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
  timingSourceForChunk: (chunkId: string) => TimingSource | undefined;
  /** Master volume, 0-1 — applied to `MediaElementEngine`'s `<audio>`
   * element directly (`element.volume` IS the master gain here, no
   * separate gain node needed). Lives in `store/audio.ts` (persisted there)
   * and applied to every engine (re)created
   * thereafter (a doc switch tears down and recreates it). */
  volume: number;
  setVolume: (v: number) => void;
  /** Temporary volume multiplier 0-1 on top of `volume` (the sleep timer's
   * fade). Applied to the engine only: never stored or persisted, so
   * `setFadeGain(1)` puts the user's volume back exactly. */
  setFadeGain: (multiplier: number) => void;
  /** Whether the last seek went to this chunk, so playback didn't get there by
   * itself (the stop timer's "End of chapter"). */
  jumpedTo: (chunkId: string) => boolean;
  /** Ids of the chunks currently appended to the media element (playable
   * right now, no fetch needed). A cheap snapshot -- not reactive; callers
   * poll it (the player bar does, at 2 Hz). */
  getBufferedChunkIds: () => string[];
  /** Opens a book and plays it from its own place; false when it didn't load. */
  openAndPlay: (docId: string) => Promise<boolean>;
  /** Kotoba Connect: "Play here" -- pause the phone, then continue its book
   * on this computer at its spot. False when the phone has nothing loaded. */
  transferHere: () => Promise<boolean>;
  /** Kotoba Connect: pause here and hand the book to the phone at this spot. */
  transferToPhone: () => Promise<TransferResult>;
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
  const rtRef = useRef<PlayerRuntime | null>(null);
  if (!rtRef.current) rtRef.current = createPlayerRuntime();
  const rt = rtRef.current;

  // Hook order is load-bearing: effects (and their cleanups) run in
  // declaration order. The engine must exist before the prefetch feeds
  // start, and persistence's final save must run before teardown destroys
  // the engine.
  usePlaybackEngine(rt);
  usePrefetch(rt);
  usePositionPersistence(rt);
  usePlayerTeardown(rt);
  useTabLock(rt);
  useMediaSessionSync(rt);
  useScreenOverlay();
  useListeningSessions();
  useLearnerListening(rt);
  useConnectSync(rt);
  useDocRemovedSync(rt);
  useDesktopReporter(rt);

  const value = usePlayerApi(rt);
  return <PlayerCtx.Provider value={value}>{children}</PlayerCtx.Provider>;
}
