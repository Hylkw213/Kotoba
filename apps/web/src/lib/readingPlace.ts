/** Tells reading without the voice from looking around, by how the top of the
 * screen moves through the text: reading goes on slowly, a screen at most at
 * a time; searching, skimming and jumping don't. No React, no DOM. */

/** Faster than anyone reads (about 20 characters a second), but not faster
 * than someone who skips a paragraph here and there. */
const READING_CHARS_PER_S = 60;
/** About a screen or two: how far one move can go however long the screen
 * stood still before it, and how near counts as "at the saved place". */
const SCREEN_CHARS = 3000;
/** A nudge of the wheel right after another move. */
const NUDGE_CHARS = 300;
/** Going on from the saved place, this long is reading. */
const HERE_MS = 15_000;
/** Anywhere else (an earlier chapter, the notes at the back) it may be a look
 * something up: the saved place only goes there after this long and this far. */
const ELSEWHERE_MS = 180_000;
/** The top must stand still this long before it is a place. */
const SETTLED_MS = 2000;
/** Longer between two looks and the window or the computer was away. */
const LONGEST_LOOK_MS = 3000;

export interface ReadingPlace {
  /** What is at the top of the screen now, and what the saved place is, both
   * as a character offset in the book; `end` is where the last sentence starts,
   * when that is on screen. Returns where the reader is now, or null: no news. */
  look(top: number, saved: number, now: number, end?: number | null): number | null;
  /** The voice reads, or another book is open: start over. */
  reset(): void;
}

export function createReadingPlace(): ReadingPlace {
  let last: { top: number; at: number } | null = null;
  let start = 0;
  let near = false;
  let readMs = 0;
  let settledMs = 0;
  let allowance = 0;
  /** The saved place at the last look, and the one said then: it only goes
   * there when the caller takes it (not in a part that is skipped). */
  let was = NaN;
  let said = NaN;

  function begin(top: number, saved: number): void {
    start = top;
    near = Math.abs(top - saved) <= SCREEN_CHARS;
    readMs = 0;
    settledMs = 0;
    allowance = 0;
  }

  return {
    look(top, saved, now, end = null) {
      // Moved from elsewhere (the phone, a click): what was read here before
      // that says nothing about it, and must not take it back.
      const moved = saved !== was && saved !== said;
      if (saved === said && saved !== was) near = true; // this is where they read now
      was = saved;
      if (!last || moved) {
        last = { top, at: now };
        begin(top, saved);
        return null;
      }
      const ms = Math.min(LONGEST_LOOK_MS, now - last.at);
      const step = top - last.top;
      last = { top, at: now };
      allowance = Math.min(SCREEN_CHARS, allowance + (ms / 1000) * READING_CHARS_PER_S);
      if (step > allowance + NUDGE_CHARS || step < -SCREEN_CHARS) {
        begin(top, saved);
        return null;
      }
      allowance = Math.max(0, allowance - Math.max(0, step));
      readMs += ms;
      settledMs = step === 0 ? settledMs + ms : 0;
      // The last screen can't scroll on: it is read after as long as that takes.
      if (near && end !== null && saved < end && settledMs >= Math.max(HERE_MS, ((end - top) / READING_CHARS_PER_S) * 1000)) return (said = end);
      if (settledMs < SETTLED_MS || top <= start || top === saved) return null;
      if (near) return readMs >= HERE_MS && top > saved ? (said = top) : null;
      if (readMs < ELSEWHERE_MS || top - start < SCREEN_CHARS) return null;
      return (said = top);
    },
    reset() {
      last = null;
    },
  };
}
