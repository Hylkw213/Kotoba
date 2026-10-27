/** rAF loop: `ctx.currentTime` (via the engine) -> current chunk -> binary
 * search in that chunk's `words[]` -> `{sentenceId, wordIndex}`. Framework
 * free; the pure mapping functions (`binarySearchWord`,
 * `findSentenceForGlobalOffset`, `computeHighlight`) are exported and unit
 * tested directly, the `Highlighter` class is a thin rAF wrapper around
 * `computeHighlight` that throttles updates to when the pair changes.
 *
 * Coordinate mapping (see `packages/textpipe/textpipe/types.py` and the
 * pinned M3 contract):
 *  - `Chunk.char_start`/`char_end`, `Sentence.char_start`/`char_end`, and
 *    `Block.char_start`/`char_end` are ALL offsets into one shared "global
 *    document text" coordinate space (the concatenation of every block's
 *    text, joined by "\n\n") — chunks and sentences can be compared
 *    directly.
 *  - A word's `char_start`/`char_end` (from `GET .../audio/{chunk}.json`)
 *    are offsets into the CHUNK's own source `text`, i.e. chunk-relative,
 *    NOT global. So: `globalOffset = chunk.char_start + word.char_start`.
 *  - To find the active sentence for a word: binary-search the sentences
 *    that belong to this chunk (`chunk.sentence_ids`, looked up in
 *    `text.json`) by that global offset.
 */

import type { TimingSource, WordTiming } from "../api/types";

export interface HighlightChunkInfo {
  id: string;
  /** Global-text offset of this chunk's own text (see module docstring). */
  charStart: number;
}

export interface SentenceRange {
  id: string;
  /** Global-text offsets (same space as `HighlightChunkInfo.charStart`). */
  charStart: number;
  charEnd: number;
}

export interface HighlightResult {
  sentenceId: string | null;
  wordIndex: number | null;
}

/** Index of the last word whose start time is `<= t` (i.e. the word
 * currently being spoken at time `t`), or -1 if `t` is before the first
 * word (or there are no words). `words` must be sorted by `s` ascending,
 * which is guaranteed by construction (they're emitted in reading order). */
export function binarySearchWord(words: WordTiming[], t: number): number {
  if (words.length === 0) return -1;
  let lo = 0;
  let hi = words.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (words[mid].s <= t) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

/** Binary search for the sentence whose `[charStart, charEnd)` contains
 * `globalOffset`. `sentences` must be sorted by `charStart` ascending. */
export function findSentenceForGlobalOffset(
  sentences: SentenceRange[],
  globalOffset: number,
): string | null {
  let lo = 0;
  let hi = sentences.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const s = sentences[mid];
    if (globalOffset < s.charStart) hi = mid - 1;
    else if (globalOffset >= s.charEnd) lo = mid + 1;
    else return s.id;
  }
  return null;
}

export interface ComputeHighlightParams {
  chunk: HighlightChunkInfo;
  offsetS: number;
  words: WordTiming[] | undefined;
  timingSource: TimingSource | undefined;
  /** Only the sentences belonging to this chunk (via `chunk.sentence_ids`),
   * sorted by `charStart` ascending. */
  sentenceRanges: SentenceRange[];
  /** Chunk audio duration, for the sentence-level interpolation fallback. */
  chunkDurationS: number;
}

/** Word-level highlight when timings exist; otherwise interpolates
 * sentence-by-char-length across the chunk's duration (per the plan:
 * `timing_source === "none"` or no words -> sentence-level only). */
export function computeHighlight(params: ComputeHighlightParams): HighlightResult {
  const { chunk, offsetS, words, timingSource, sentenceRanges, chunkDurationS } = params;

  if (words && words.length > 0 && timingSource && timingSource !== "none") {
    const idx = binarySearchWord(words, offsetS);
    if (idx === -1) {
      return { sentenceId: sentenceRanges[0]?.id ?? null, wordIndex: null };
    }
    const w = words[idx];
    const globalStart = chunk.charStart + w.char_start;
    const globalEnd = chunk.charStart + Math.max(w.char_start, w.char_end - 1);
    const sentenceId =
      findSentenceForGlobalOffset(sentenceRanges, globalStart) ??
      findSentenceForGlobalOffset(sentenceRanges, globalEnd);
    return { sentenceId, wordIndex: idx };
  }

  // Sentence-level interpolation fallback.
  if (sentenceRanges.length === 0) {
    return { sentenceId: null, wordIndex: null };
  }
  if (chunkDurationS <= 0) {
    // No real information yet (nothing scheduled/playing for this chunk) —
    // report "nothing known" rather than guessing the chunk's first
    // sentence, which is wrong whenever the real position is a later
    // sentence within the same chunk (e.g. a freshly primed, not-yet-played
    // saved position). See `Highlighter.tick()`, which skips `onUpdate`
    // entirely for this result so it can't clobber a previously-set,
    // correct highlight.
    return { sentenceId: null, wordIndex: null };
  }
  const totalChars = sentenceRanges.reduce(
    (sum, s) => sum + Math.max(1, s.charEnd - s.charStart),
    0,
  );
  const fraction = Math.min(1, Math.max(0, offsetS / chunkDurationS));
  const targetChars = fraction * totalChars;
  let acc = 0;
  for (const s of sentenceRanges) {
    const len = Math.max(1, s.charEnd - s.charStart);
    if (targetChars < acc + len) return { sentenceId: s.id, wordIndex: null };
    acc += len;
  }
  return { sentenceId: sentenceRanges[sentenceRanges.length - 1].id, wordIndex: null };
}

/** Interval of the timer that keeps `tick` running when rAF is suspended. */
const FALLBACK_TICK_MS = 500;

export interface HighlighterEngine {
  currentPosition(): { chunkId: string; offsetS: number } | null;
  getChunkTiming(chunkId: string): { ctxStart: number; duration: number } | undefined;
}

export interface HighlighterDeps {
  engine: HighlighterEngine;
  getChunkInfo: (chunkId: string) => HighlightChunkInfo | undefined;
  getWordTimings: (chunkId: string) => WordTiming[] | undefined;
  getTimingSource: (chunkId: string) => TimingSource | undefined;
  getSentenceRanges: (chunkInfo: HighlightChunkInfo) => SentenceRange[];
  onUpdate: (chunkId: string, result: HighlightResult, offsetS: number) => void;
  raf?: (cb: FrameRequestCallback) => number;
  caf?: (handle: number) => void;
}

export class Highlighter {
  private rafId: number | null = null;
  private fallbackTimer: ReturnType<typeof setInterval> | null = null;
  private lastEmitted: HighlightResult = { sentenceId: null, wordIndex: null };
  private lastChunkId: string | null = null;
  private lastPositionUpdateMs: number = 0;

  constructor(private deps: HighlighterDeps) {}

  start(): void {
    const raf = this.deps.raf ?? requestAnimationFrame;
    const loop = () => {
      this.tick();
      this.rafId = raf(loop);
    };
    this.rafId = raf(loop);
    // Chromium never calls rAF for a hidden or occluded window (minimized,
    // another workspace, a background tab) while audio keeps playing. Every
    // playhead-driven side effect rides on `tick` -- the Prefetcher's window
    // and priority requests, the saved reading position -- so with rAF alone
    // they all freeze mid-book: gpu_mode="balanced" (which only synthesizes
    // a buffer ahead of the reported position) never refills, and playback
    // dies at the end of the buffer with nothing asking for more. A timer
    // keeps running (throttled to ~1 Hz, but not suspended, for a tab that
    // is playing audio); `tick` is idempotent, so running both is harmless.
    this.fallbackTimer = setInterval(() => this.tick(), FALLBACK_TICK_MS);
  }

  stop(): void {
    if (this.rafId != null) {
      (this.deps.caf ?? cancelAnimationFrame)(this.rafId);
    }
    this.rafId = null;
    if (this.fallbackTimer != null) clearInterval(this.fallbackTimer);
    this.fallbackTimer = null;
  }

  /** One highlight computation + (throttled) store update. Public so tests
   * can drive it directly without a real rAF loop. */
  tick(): void {
    const pos = this.deps.engine.currentPosition();
    if (!pos) return;
    const info = this.deps.getChunkInfo(pos.chunkId);
    if (!info) return;
    const timing = this.deps.engine.getChunkTiming(pos.chunkId);
    const words = this.deps.getWordTimings(pos.chunkId);
    const timingSource = this.deps.getTimingSource(pos.chunkId);
    const sentenceRanges = this.deps.getSentenceRanges(info);
    const result = computeHighlight({
      chunk: info,
      offsetS: pos.offsetS,
      words,
      timingSource,
      sentenceRanges,
      chunkDurationS: timing?.duration ?? 0,
    });
    // No real information yet (see `computeHighlight`'s `chunkDurationS <=
    // 0` fallback) — don't let a "nothing known" result overwrite a
    // previously-set, correct highlight (e.g. the initial saved-position
    // seed `PlayerContext` writes directly to the store before playback
    // actually starts).
    if (result.sentenceId === null && result.wordIndex === null) return;
    const changed =
      pos.chunkId !== this.lastChunkId ||
      result.sentenceId !== this.lastEmitted.sentenceId ||
      result.wordIndex !== this.lastEmitted.wordIndex;

    // Call onUpdate if highlight changed, OR at least every 250ms for position updates
    // (so clock advances smoothly even during long words/pauses with no highlight change)
    const now = Date.now();
    const positionUpdateNeeded = now - this.lastPositionUpdateMs >= 250;

    if (changed) {
      this.lastEmitted = result;
      this.lastChunkId = pos.chunkId;
      this.lastPositionUpdateMs = now;
      this.deps.onUpdate(pos.chunkId, result, pos.offsetS);
    } else if (positionUpdateNeeded) {
      this.lastPositionUpdateMs = now;
      this.deps.onUpdate(pos.chunkId, result, pos.offsetS);
    }
  }
}
