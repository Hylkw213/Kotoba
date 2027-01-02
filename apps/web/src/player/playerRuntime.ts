/** The mutable, non-reactive state shared by the player hooks
 * (`hooks/*`) and the imperative actions (`playerActions.ts`): the live
 * `MediaElementEngine`/`Prefetcher`/`Highlighter` instances plus a few
 * bookkeeping fields. One instance per `PlayerProvider`, held in a ref, so
 * long-lived callbacks always see current values without closing over
 * render-time state.
 *
 * Document data (doc, text, chunks, engines) is deliberately NOT mirrored
 * here -- it is read from `useReaderStore.getState()` at call time, and the
 * derived lookup maps are memoised by the identity of the array/object they
 * were built from. */

import type { Block, Chunk, Document, DocumentText, Sentence } from "../api/types";
import { RECORDING } from "../lib/recording";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import type { PlaybackState } from "../store/audio";
import type { MediaElementEngine } from "./MediaElementEngine";
import type { Prefetcher } from "./Prefetcher";
import type { Highlighter } from "./Highlighter";
import type { StallWatchdog } from "./stallWatchdog";
import type { MediaSessionController } from "./mediaSession";
import type { TabLock } from "../lib/tabLock";
import {
  buildBlockMap,
  buildChunkInfoMap,
  buildSentenceMap,
  chunkForSentence,
  isPartSkipped,
  playableChunks,
  unreadParts,
  type SkipPrefs,
} from "./textIndex";
import type { HighlightChunkInfo } from "./Highlighter";
import type { ResumeState } from "./autoRewind";

export interface PlayerRuntime {
  engine: MediaElementEngine | null;
  prefetcher: Prefetcher | null;
  highlighter: Highlighter | null;
  tabLock: TabLock | null;
  /** Self-heals a wedged `buffering` state -- see `stallWatchdog.ts`. */
  stallWatchdog: StallWatchdog | null;
  mediaSession: MediaSessionController | null;
  /** The document the current engine was built for. */
  docId: string | null;
  lastSettingsKey: string | null;
  lastPlayheadChunk: string | null;
  /** True while the user is browsing a chapter (via the sidebar) other
   * than the one actually playing -- see `chapterBrowsing.ts`. A plain
   * field: nothing renders differently off it, it only gates whether
   * natural playback may call `setCurrentChapter`. */
  browsingChapter: boolean;
  /** Seconds of audio the current voice model makes per second on this
   * computer, as last reported by the api; null = not known yet. */
  synthSpeedX: number | null;
  /** Pause/seek bookkeeping for auto-rewind on resume -- see `autoRewind.ts`. */
  resume: ResumeState;
  /** A pause between two sentences made by a listening mode
   * (`useLearnerListening`): the engine is paused, the app shows "playing". */
  gap: { cancel: () => void } | null;
  /** The place moved along with someone reading without the voice (`readTo`):
   * play then has the text follow the voice again. */
  readWithoutVoice: boolean;
  /** The place is the end of a book that was read to its end: the next play
   * goes to this sentence instead of saying only the last one. "start": the
   * book was opened like that. Null: play goes on from the place. */
  playFrom: string | null;
  /** Goes up with every seek, by hand or by a listening mode. */
  moves: number;
  /** The chunk the last of those went to: when playback is there, it didn't
   * get there by itself. */
  jumpedTo: string | null;
  /** When the last of those was, if the voice was off and still is. */
  movedAt: number | null;
  /** The place the api already has: the one the book was opened at, followed
   * from another device, or saved last. Closing the book there says nothing
   * new, so it isn't saved again (see `isSettled`). */
  settled: SavedPlace | null;
  /** A place that couldn't be saved, and since when (`Date.now()`): sent
   * later it must not beat what was read on the phone after it. */
  unsaved: (SavedPlace & { at: number }) | null;
  /** The settled place while the api hasn't answered yet. */
  sending: SavedPlace | null;
}

export interface SavedPlace {
  docId: string;
  chunkId: string;
  offsetS: number;
  moves: number;
  /** How it was saved, and since when they were there. The highlight comes a
   * moment after the voice, so the sentence can still change; and this can
   * say less than where the player is. */
  saved?: { sentenceId: string; offsetS: number; at: number };
}

export function createPlayerRuntime(): PlayerRuntime {
  return {
    engine: null,
    prefetcher: null,
    highlighter: null,
    tabLock: null,
    stallWatchdog: null,
    mediaSession: null,
    docId: null,
    lastSettingsKey: null,
    lastPlayheadChunk: null,
    browsingChapter: false,
    synthSpeedX: null,
    resume: { kind: "new" },
    gap: null,
    readWithoutVoice: false,
    playFrom: null,
    moves: 0,
    jumpedTo: null,
    movedAt: null,
    sending: null,
    settled: null,
    unsaved: null,
  };
}

// --- Derived lookups, memoised by source identity. ---

const EMPTY_SENTENCES = new Map<string, Sentence>();
const EMPTY_BLOCKS = new Map<string, Block>();

const sentenceMaps = new WeakMap<DocumentText, Map<string, Sentence>>();
const blockMaps = new WeakMap<DocumentText, Map<string, Block>>();
const chunkInfoMaps = new WeakMap<Chunk[], Map<string, HighlightChunkInfo>>();

export function sentenceMapFor(text: DocumentText | null): Map<string, Sentence> {
  if (!text) return EMPTY_SENTENCES;
  let m = sentenceMaps.get(text);
  if (!m) sentenceMaps.set(text, (m = buildSentenceMap(text)));
  return m;
}

export function blockMapFor(text: DocumentText | null): Map<string, Block> {
  if (!text) return EMPTY_BLOCKS;
  let m = blockMaps.get(text);
  if (!m) blockMaps.set(text, (m = buildBlockMap(text)));
  return m;
}

export function chunkInfoMapFor(chunks: Chunk[]): Map<string, HighlightChunkInfo> {
  let m = chunkInfoMaps.get(chunks);
  if (!m) chunkInfoMaps.set(chunks, (m = buildChunkInfoMap(chunks)));
  return m;
}

// --- Live reads from the reader store. ---

export const getDoc = (): Document | null => useReaderStore.getState().currentDoc;
export const getText = (): DocumentText | null => useReaderStore.getState().text;
export const getChunks = (): Chunk[] => useReaderStore.getState().chunks;
export const getSentenceMap = () => sentenceMapFor(getText());
export const getBlockMap = () => blockMapFor(getText());

let prefsCache: { doc: Document; credits: boolean; chunks: Chunk[] | null; prefs: SkipPrefs } | null = null;

/** The current doc's skip toggles plus the global `skip_credits` setting
 * (identity-stable while neither changes), and for a recording the parts its
 * narrator left out. Null with no open document. */
export function getSkipPrefs(): SkipPrefs | null {
  const d = getDoc();
  if (!d) return null;
  const credits = useReaderStore.getState().settings?.skip_credits ?? true;
  const chunks = d.engine_id === RECORDING ? getChunks() : null;
  if (!prefsCache || prefsCache.doc !== d || prefsCache.credits !== credits || prefsCache.chunks !== chunks) {
    prefsCache = {
      doc: d,
      credits,
      chunks,
      prefs: { ...d, skip_credits: credits, ...(chunks && { unread: unreadParts(chunks) }) },
    };
  }
  return prefsCache.prefs;
}

export interface SkipState {
  prefs: SkipPrefs;
  blocks: Map<string, Block>;
}

let lastSkipState: (SkipState & { docId: string }) | null = null;

/** What playback skips: the open doc's skip prefs plus its block map.
 *
 * While the SAME document is briefly reloading (its `currentDoc` or `text`
 * momentarily null during a re-open or refresh), this keeps answering with
 * the last complete state instead of "nothing is skipped". Without that,
 * every skip decision silently flipped for the length of the reload: a
 * skipped chunk counted as playable, `hasMoreAfter` could answer "no more"
 * mid-book, and the Prefetcher's in-order delivery once wedged on it.
 * Null only when no document is open at all. */
export function getSkipState(): SkipState | null {
  const docId = useReaderStore.getState().currentDocId;
  if (!docId) return null;
  const prefs = getSkipPrefs();
  const text = getText();
  if (prefs && text && getDoc()?.id === docId) {
    const blocks = blockMapFor(text);
    if (lastSkipState?.docId !== docId || lastSkipState.prefs !== prefs || lastSkipState.blocks !== blocks) {
      lastSkipState = { docId, prefs, blocks };
    }
    return lastSkipState;
  }
  if (lastSkipState?.docId === docId) return lastSkipState;
  // First load of this doc, not complete yet: best effort.
  return prefs ? { prefs, blocks: blockMapFor(text) } : null;
}

export function isChunkSkipped(chunk: Chunk): boolean {
  const skip = getSkipState();
  if (!skip) return false;
  if (isPartSkipped(chunk, skip.blocks.get(chunk.block_id), skip.prefs)) return true;
  // "Listen anyway" on a book the Queue page lists under "Couldn't finish":
  // its failed parts are left out instead of stalling playback on them.
  const queued = useReaderStore.getState().generation?.items.find((i) => i.doc_id === getDoc()?.id);
  return queued?.state === "failed" && useAudioStore.getState().readiness[chunk.id] === "failed";
}

/** The first PLAYABLE chunk in document order, or the literal first chunk
 * if every single one happens to be skipped (better to start somewhere than
 * play nothing at all). Used to pick where a freshly opened document with
 * no saved reading position starts: `chunks[0]` alone isn't skip-aware, so
 * a document whose very first chunk is skippable-and-skipped (front matter,
 * by default) would still have that chunk primed and played on the first
 * Play click, defeating the toggle's whole purpose. */
export function firstPlayableChunk(
  chunks: Chunk[],
  blockMap: Map<string, Block>,
  doc: SkipPrefs,
): Chunk | undefined {
  const ordered = [...chunks].sort((a, b) => a.index - b.index);
  return playableChunks(ordered, blockMap, doc)[0] ?? ordered[0];
}

/** Where a document with no saved position starts: the api's effective
 * `start_sentence_id` (first real chapter, after cover/copyright/contents)
 * when set and resolvable, else `firstPlayableChunk`. */
export function defaultStartChunk(
  chunks: Chunk[],
  blockMap: Map<string, Block>,
  doc: SkipPrefs & { start_sentence_id?: string | null },
): Chunk | undefined {
  if (doc.start_sentence_id) {
    const c = chunkForSentence(chunks, doc.start_sentence_id);
    if (c) return c;
  }
  return firstPlayableChunk(chunks, blockMap, doc);
}

/** The next non-skipped chunk after `chunkId` in document order, or
 * `undefined` at (or past) the end. Used by `onNeedChunk` to walk forward
 * re-delivering a contiguous run of still-cached chunks after a seek. */
export function nextPlayableChunkId(chunkId: string): string | undefined {
  const ordered = [...getChunks()].sort((a, b) => a.index - b.index);
  const idx = ordered.findIndex((c) => c.id === chunkId);
  if (idx === -1) return undefined;
  for (let i = idx + 1; i < ordered.length; i++) {
    if (!isChunkSkipped(ordered[i])) return ordered[i].id;
  }
  return undefined;
}

/** The place is in a part the narrator of this recording doesn't read, and
 * nothing they do read follows: there is nothing to play from here. */
export function nothingReadFrom(chunkId: string | null | undefined): boolean {
  if (!chunkId || getDoc()?.engine_id !== RECORDING) return false;
  const chunk = getChunks().find((c) => c.id === chunkId);
  return !!chunk?.skipped && !useReaderStore.getState().textPartial && nextPlayableChunkId(chunkId) === undefined;
}

/** More of the book than this after the last part that is read: it is not the
 * end of the book, but of a recording of only its first part. Less is an
 * afterword, a licence. In step with `reading_progress.py`. */
const MUCH_UNREAD = 0.1;

/** The voice can go no further from here, while the book isn't over. */
export function recordingStopsAt(chunkId: string | null | undefined): boolean {
  if (nothingReadFrom(chunkId)) return true;
  if (!chunkId || getDoc()?.engine_id !== RECORDING || useReaderStore.getState().textPartial) return false;
  const chunks = getChunks();
  const chunk = chunks.find((c) => c.id === chunkId);
  if (!chunk || nextPlayableChunkId(chunkId) !== undefined) return false;
  const end = chunks.reduce((n, c) => Math.max(n, c.char_end), 0);
  return end > 0 && (end - chunk.char_end) / end > MUCH_UNREAD;
}

/** The voice has come to the end of the book. */
export function bookEnded(): boolean {
  const { playbackState, currentChunkId } = useAudioStore.getState();
  return playbackState === "ended" && !recordingStopsAt(currentChunkId);
}

export const NOTHING_READ = "The recording goes no further than this. Choose an earlier place, or another voice for the rest.";

/** "Actively playing" per the plan's `toggle()` semantics -- used both to
 * decide whether `toggle()` should pause vs. play, and whether
 * `seekToSentence` needs to explicitly start playback afterward. */
export function isActivePlaybackState(s: PlaybackState): boolean {
  return s === "playing" || s === "buffering" || s === "seeking" || s === "loading";
}
