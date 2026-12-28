/** Auto-rewind on resume: when playback resumes after a pause, jump back a
 * little so the listener regains the thread. Pure logic only (no stores, no
 * DOM) -- `playerActions.ts` does the wiring. Spec:
 * docs/archive/listening-features-plan.md section 1. */

import type { Chunk, Sentence, WordTiming } from "../api/types";
import { walkSeekOffset } from "./playbackMath";
import { offsetForSentenceInChunk, sentenceRangesForChunk } from "./textIndex";

/** Rewind tiers, in ms: [paused for at least, rewind by]. */
const TIERS: ReadonlyArray<readonly [number, number]> = [
  [60 * 60_000, 20_000],
  [5 * 60_000, 10_000],
  [10_000, 3_000],
];
/** Resuming a book from its saved position in a new session. */
export const NEW_SESSION_REWIND_MS = 20_000;

/** How far to jump back (wall-clock ms) for a pause of `pausedMs`. A new
 * session (the book was just opened) always rewinds the longest. */
export function rewindFor(pausedMs: number, opts: { newSession?: boolean } = {}): number {
  if (opts.newSession) return NEW_SESSION_REWIND_MS;
  for (const [atLeast, rewind] of TIERS) if (pausedMs >= atLeast) return rewind;
  return 0;
}

/** Where the player stands relative to a resume. `new`: the book was just
 * opened (nothing played yet this session); `playing`: audio is running;
 * `paused`: paused by the user at `at` (epoch ms); `moved`: the user
 * picked a spot (seek/skip) while paused, so no rewind. */
export type ResumeState =
  | { kind: "new" }
  | { kind: "playing" }
  | { kind: "paused"; at: number }
  | { kind: "moved" };

/** The rewind (wall-clock ms) owed at a resume at `now`, 0 for none. */
export function rewindForResume(state: ResumeState, now: number): number {
  switch (state.kind) {
    case "new":
      return rewindFor(0, { newSession: true });
    case "paused":
      return rewindFor(Math.max(0, now - state.at));
    default:
      return 0;
  }
}

export interface ResumeSpot {
  chunkId: string;
  offsetS: number;
}

export interface SnapResult extends ResumeSpot {
  /** The sentence the snap landed in, when its word timings were known. */
  sentenceId: string | null;
}

/** Snaps `offsetS` back to the start of the sentence containing it, using
 * the chunk's word timings. Without timings (not decoded yet) the offset is
 * left as is. Never moves forward. */
export function snapToSentenceStart(
  chunk: Chunk,
  words: WordTiming[] | undefined,
  offsetS: number,
  sentenceMap: Map<string, Sentence>,
): { offsetS: number; sentenceId: string | null } {
  if (!words || words.length === 0) return { offsetS, sentenceId: null };
  let word: WordTiming | undefined;
  for (const w of words) {
    if (w.s <= offsetS + 1e-6) word = w;
    else break;
  }
  if (!word) return { offsetS, sentenceId: null };
  const g = chunk.char_start + word.char_start;
  const range = sentenceRangesForChunk(chunk, sentenceMap).find((r) => g >= r.charStart && g < r.charEnd);
  if (!range) return { offsetS, sentenceId: null };
  return { offsetS: Math.min(offsetS, offsetForSentenceInChunk(chunk, range, words)), sentenceId: range.id };
}

export interface RewindDeps {
  /** Playable chunk ids in document order. */
  orderedChunkIds: readonly string[];
  /** Known audio duration of a chunk (media seconds), if any. */
  durationS: (chunkId: string) => number | undefined;
  /** First playable chunk of the chapter containing the current spot, or
   * null if unknown. The rewind never goes before it. */
  chapterStartChunkId: string | null;
  /** Optional: adjust the landing spot (desktop: snap to sentence start). */
  snap?: (spot: ResumeSpot) => SnapResult;
}

/** The spot to resume from, `rewindS` MEDIA seconds before `from`, clamped
 * to the start of the current chapter and snapped via `deps.snap`. Null when
 * there is nothing to do (no rewind, or the clamp leaves the spot as is). */
export function applyRewind(from: ResumeSpot, rewindS: number, deps: RewindDeps): SnapResult | null {
  if (rewindS <= 0) return null;
  const walked = walkSeekOffset(deps.orderedChunkIds, deps.durationS, from.chunkId, from.offsetS, -rewindS);
  if (!walked) return null;
  let target: ResumeSpot = walked;
  if (deps.chapterStartChunkId) {
    const startIdx = deps.orderedChunkIds.indexOf(deps.chapterStartChunkId);
    const targetIdx = deps.orderedChunkIds.indexOf(target.chunkId);
    if (startIdx !== -1 && targetIdx !== -1 && targetIdx < startIdx) {
      target = { chunkId: deps.chapterStartChunkId, offsetS: 0 };
    }
  }
  const snapped: SnapResult = deps.snap ? deps.snap(target) : { ...target, sentenceId: null };
  if (snapped.chunkId === from.chunkId && snapped.offsetS >= from.offsetS - 1e-6) return null;
  return snapped;
}
