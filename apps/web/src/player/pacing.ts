/** How fast a book is read to someone learning its language (#325). The voice
 * only gets slower: silences between words were tried, and with the soft
 * noise under a voice each of them sounds as if it drops out. */

export type Pace = "slowest" | "slow" | "relaxed" | "normal" | "fast";

export interface PaceSettings {
  label: string;
  hint: string;
  /** The book's speed; it stays adjustable. */
  speed: number;
}

export const PACES: Record<Pace, PaceSettings> = {
  slowest: { label: "Very slow", hint: "Much slower. For your first steps.", speed: 0.6 },
  slow: { label: "Slow", hint: "Slower, so you can follow each word. Around A1–A2.", speed: 0.75 },
  relaxed: { label: "Relaxed", hint: "A little slower. Around A2–B1.", speed: 0.9 },
  normal: { label: "Normal", hint: "As the voice reads it. Around B1–B2.", speed: 1 },
  fast: { label: "Fast", hint: "Faster than normal, to train your ear. From B2.", speed: 1.25 },
};
export const PACE_ORDER: readonly Pace[] = ["slowest", "slow", "relaxed", "normal", "fast"];

/** The turtle button: one sentence again, first slowly, then slower still,
 * then slowly again... Times the book's own speed, when that is slow itself. */
export const TURTLE = { slow: 0.7, slower: 0.5 } as const;
export type Turtle = keyof typeof TURTLE;
/** Slower than this a voice is no longer understood. */
const SLOWEST = 0.4;

export const turtleSpeed = (how: Turtle, book: number): number => Math.max(SLOWEST, Math.round(Math.min(1, book) * TURTLE[how] * 100) / 100);
