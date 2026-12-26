/** Listening modes for language learners (#325): a pause after each sentence,
 * each sentence more than once, its translation read out after it, and a part
 * of the book over and over (A-B). The stops inside a sentence are in
 * `pacing.ts`.
 *
 * It watches the playhead and steps in just before a sentence ends. A short
 * pause of its own is a "gap": the engine is paused, but the app still shows
 * "playing" (see `PlayerRuntime.gap`), so Pause during one stops for real and
 * the server goes on preparing audio. */

import type { WordTiming } from "../api/types";
import type { SentenceRange } from "./Highlighter";

/** How long before a sentence's end to step in, media seconds. */
export const STEP_IN_S = 0.03;
/** The same at the end of the book: the browser stops there on its own, a bit
 * before the playhead says so. The last word is over by then. */
export const LAST_STEP_IN_S = 0.3;

/** Where `sentence` ends in its chunk's audio (seconds), or null when it goes
 * on in the next chunk. With word timings: where the next sentence's first
 * word starts; without: by the share of the text, as the highlight does. */
export function sentenceEndS(
  sentence: SentenceRange,
  ranges: SentenceRange[],
  chunk: { charStart: number; charEnd: number },
  words: WordTiming[] | undefined,
  durationS: number,
): number | null {
  if (sentence.charEnd > chunk.charEnd) return null;
  const i = ranges.findIndex((r) => r.id === sentence.id);
  if (i === -1) return null;
  if (i === ranges.length - 1) return durationS;
  if (words && words.length > 0) {
    const next = words.find((w) => chunk.charStart + w.char_start >= ranges[i + 1].charStart);
    return next ? next.s : durationS;
  }
  const length = (r: SentenceRange) => Math.max(1, r.charEnd - r.charStart);
  const total = ranges.reduce((n, r) => n + length(r), 0);
  return (durationS * ranges.slice(0, i + 1).reduce((n, r) => n + length(r), 0)) / total;
}

export interface ListeningPrefs {
  /** Seconds, a pause as long as the sentence, or until Play is pressed. */
  pauseAfter: number | "length" | "wait" | null;
  repeat: number;
  bilingual: boolean;
}

/** The silence after a sentence of `lengthS`, seconds. */
export function pauseSeconds(pauseAfter: ListeningPrefs["pauseAfter"], lengthS: number): number {
  // As long as the sentence took, and a breath: time to say it yourself.
  if (pauseAfter === "length") return lengthS + 0.5;
  return typeof pauseAfter === "number" ? pauseAfter : 0;
}

export type Step =
  | { kind: "say"; sentenceId: string }
  | { kind: "pause"; seconds: number }
  | { kind: "wait" }
  | { kind: "seek"; sentenceId: string };

/** What happens at the end of a sentence that was heard `times` times now. */
export function stepsAfter(
  sentenceId: string,
  times: number,
  lengthS: number,
  prefs: ListeningPrefs,
  opts: { hasTranslation: boolean; loop: { start: string; end: string } | null },
): Step[] {
  const steps: Step[] = [];
  const again = times < prefs.repeat;
  const back = again ? sentenceId : opts.loop?.end === sentenceId ? opts.loop.start : null;
  // Where to go on is set before the silence: Pause or a skip during it then
  // neither loses the repeat nor is undone by it.
  if (back) steps.push({ kind: "seek", sentenceId: back });
  if (prefs.bilingual && times === 1 && opts.hasTranslation) steps.push({ kind: "say", sentenceId });
  if (prefs.pauseAfter === "wait") {
    steps.push({ kind: "wait" });
    return steps;
  }
  if (prefs.pauseAfter !== null) {
    steps.push({ kind: "pause", seconds: pauseSeconds(prefs.pauseAfter, lengthS) });
  }
  return steps;
}
