/** How fast a book is read to someone learning its language (#325): from word
 * by word to faster than normal. Short pauses help a beginner more than a
 * slower voice does, so the slow paces stop between words, and slow the voice
 * only a little. Pure: `useLearnerListening` does the stopping. */

import type { TimingSource, WordTiming } from "../api/types";

export type Pace = "word" | "slow" | "relaxed" | "normal" | "fast";
/** Where to stop inside a sentence. */
export type Stops = "words" | "groups" | null;

export interface PaceSettings {
  label: string;
  hint: string;
  /** The book's speed; it stays adjustable. */
  speed: number;
  stops: Stops;
  /** How much slower than that the words are said between stops. */
  rate: number;
  /** Seconds after a sentence, when the user didn't set a pause. */
  after: number | null;
}

export const PACES: Record<Pace, PaceSettings> = {
  word: { label: "Words", hint: "Stops after every word, then says the whole sentence. For your first steps.", speed: 1, stops: "words", rate: 0.8, after: 1.5 },
  slow: { label: "Slow", hint: "A little slower, with a short stop after every few words. Around A1–A2.", speed: 0.8, stops: "groups", rate: 1, after: 1 },
  relaxed: { label: "Relaxed", hint: "A little slower, with a breath after every sentence. Around A2–B1.", speed: 0.9, stops: null, rate: 1, after: 0.7 },
  normal: { label: "Normal", hint: "As the voice reads it. Around B1–B2.", speed: 1, stops: null, rate: 1, after: null },
  fast: { label: "Fast", hint: "Faster than normal, to train your ear. From B2.", speed: 1.25, stops: null, rate: 1, after: null },
};
export const PACE_ORDER: readonly Pace[] = ["word", "slow", "relaxed", "normal", "fast"];

/** The turtle button: one sentence again, first slowly, then word by word,
 * then slowly again... */
export const TURTLE = {
  slow: { stops: "groups", speed: 0.7 },
  words: { stops: "words", speed: 0.75 },
} as const satisfies Record<string, { stops: Stops; speed: number }>;
export type Turtle = keyof typeof TURTLE;

/** The speed instead of stops when nobody knows when each word is said. */
export const NO_STOPS_SPEED = 0.6;

/** Whether the words' times come from the sound itself. */
export const exactTimes = (source: TimingSource | undefined): boolean => source === "native" || source === "aligned";

// Never on their own: they belong to the word before them (私 + は, 我 + 的).
const LEANS_BACK: Record<string, ReadonlySet<string>> = {
  ja: new Set("は が を に で と も の へ や か ね よ な ん から まで より だけ など って では には とは でも だ です でし でした ます まし ました ません た て い いる".split(" ")),
  zh: new Set("的 了 着 过 吗 呢 吧 啊 们 地 得 之 也 者 矣 乎 焉".split(" ")),
};
const HAS_WORD = /[\p{L}\p{N}]/u;
const CLAUSE_END = /[,;:.!?…،،、，；：。！？—–][^\p{L}\p{N}]*$/u;
/** Shorter than this and a word on its own is only a click ("y", "a"). */
const SHORTEST_S = 0.14;
const MOST_WORDS = 4;
const LONGEST_S = 1.7;

interface Unit {
  text: string;
  s: number;
  e: number;
  /** Where the api says to stop after it, and how long it is silent there. */
  stop?: number;
  quiet?: number;
}

/** The words with what is written up to the next one (a comma, mostly), and
 * joined where the reader has one word: a voice can time すかせた in two. */
function whole(words: WordTiming[], text: string, ends: ReadonlySet<number> | null): WordTiming[] {
  const out: WordTiming[] = [];
  words.forEach((w, i) => {
    const next = words[i + 1];
    const written = { ...w, w: text.slice(w.char_start, next ? next.char_start : undefined).trim() || w.w };
    const last = out[out.length - 1];
    if (last && ends && !ends.has(last.char_end) && last.char_end === w.char_start) {
      out[out.length - 1] = { ...last, w: last.w + written.w, e: w.e, char_end: w.char_end, stop: w.stop, quiet: w.quiet };
    } else out.push(written);
  });
  return out;
}

function units(words: WordTiming[], language: string): Unit[] {
  const out: Unit[] = [];
  let carry: Unit | null = null;
  for (const w of words) {
    const last = out[out.length - 1];
    if (last && !carry && (!HAS_WORD.test(w.w) || LEANS_BACK[language]?.has(w.w.replace(/[^\p{L}\p{N}]/gu, "")))) {
      last.text += w.w;
      last.e = Math.max(last.e, w.e);
      last.stop = w.stop;
      last.quiet = w.quiet;
      continue;
    }
    const unit: Unit = carry ? { text: `${carry.text} ${w.w}`, s: carry.s, e: w.e, stop: w.stop, quiet: w.quiet } : { text: w.w, s: w.s, e: w.e, stop: w.stop, quiet: w.quiet };
    if (!HAS_WORD.test(unit.text) || (unit.e - unit.s < SHORTEST_S && !CLAUSE_END.test(unit.text))) carry = unit;
    else {
      out.push(unit);
      carry = null;
    }
  }
  if (carry) out.push(carry);
  return out;
}

/** Between two words: where the api heard the quietest spot, else in the middle of the silence, or right before the next. */
function between(a: Unit, b: Unit): number {
  if (a.stop !== undefined) return a.stop;
  const gap = b.s - a.e;
  return gap > 0.04 ? a.e + gap / 2 : Math.max(a.s, b.s - 0.005);
}

/** Where few-word groups end: at a comma, else where the voice itself leaves
 * the most room, not after a short word (it belongs to the next: "in the |
 * garden"), and not too far from the middle. */
function groupEnds(all: Unit[], from: number, to: number, spaced: boolean): number[] {
  if (to - from < 1 || (to - from + 1 <= MOST_WORDS && all[to].e - all[from].s <= LONGEST_S)) return [];
  let best = -1;
  let bestScore = -Infinity;
  for (let i = from; i < to; i++) {
    const comma = CLAUSE_END.test(all[i].text) ? 3 : 0;
    const room = Math.min(0.3, Math.max(0, all[i + 1].s - all[i].e)) * 5;
    const short = spaced && !comma && all[i].text.length <= 3 ? 0.8 : 0;
    const aside = Math.abs((i - from + 1) / (to - from + 1) - 0.5) * 2;
    const score = comma + room - short - aside;
    if (score > bestScore) [best, bestScore] = [i, score];
  }
  return [...groupEnds(all, from, best, spaced), best, ...groupEnds(all, best + 1, to, spaced)];
}

/** One stop: at `at` in the chunk's audio, where the voice itself is silent
 * for `quiet` seconds already. */
export interface Stop {
  at: number;
  quiet: number;
}

/** How long it is silent at a stop, as it is heard: the same at every one, or
 * it sounds as if something hangs. */
export const SILENCE_S = { words: 0.5, groups: 0.4 } as const;

/** What is left to wait at a stop when the voice speaks at `rate`; 0 when its
 * own pause, at a comma say, is long enough. */
export function waitAt(stop: Stop, how: "words" | "groups", rate: number): number {
  const wait = SILENCE_S[how] - stop.quiet / rate;
  return wait < 0.05 ? 0 : wait;
}

/** The stops inside a sentence. `words`: only the sentence's own, `text`: the
 * chunk they are in, `ends`: where the reader's words end in it (Chinese and
 * Japanese, else null). */
export function stopsIn(words: WordTiming[], how: Stops, language: string, text = "", ends: ReadonlySet<number> | null = null): Stop[] {
  if (!how) return [];
  const code = language.split("-")[0].toLowerCase();
  const all = units(whole(words, text, ends), code);
  const after = how === "words" ? all.slice(0, -1).map((_, i) => i) : groupEnds(all, 0, all.length - 1, !(code in LEANS_BACK));
  return after.map((i) => ({
    at: between(all[i], all[i + 1]),
    quiet: all[i].quiet ?? Math.max(0, all[i + 1].s - all[i].e),
  }));
}
