import type { WordTiming } from "../api/types";

/** Maps a click position inside a chunk to one of the chunk's word timings.
 *
 * Strategy (in order):
 *  1. OFFSET MATCH. Timings carry `char_start`/`char_end` relative to the
 *     chunk's `text`, so the word whose range contains `offset` wins. It is
 *     accepted only if its spoken text `w` loosely agrees with the clicked
 *     text slice (equal after stripping non-alphanumerics, or one contains
 *     the other). When several timings overlap the offset (a number such as
 *     "1956" spoken as several words), the earliest one is used, i.e. we
 *     seek to where the number starts being read.
 *  2. INDEX FALLBACK, only when the timings carry no usable offsets (every
 *     range empty): the clicked word's index among the chunk text's
 *     whitespace-separated tokens must equal its index in `words`, and that
 *     is trusted only when the token count equals `words.length` and the
 *     tokens agree with the timings' `w` -- otherwise null.
 *
 * Returns null whenever there is no confident match (click on whitespace,
 * punctuation-only gap, text rewritten by normalisation so counts or text
 * differ, e.g. "1956" -> "nineteen fifty-six" without offsets); callers then
 * fall back to the sentence start. */
export interface WordMatch {
  index: number;
  word: WordTiming;
}

const norm = (s: string) => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");

function agrees(clicked: string, spoken: string): boolean {
  const a = norm(clicked);
  const b = norm(spoken);
  if (!a || !b) return false;
  return a === b || a.includes(b) || b.includes(a);
}

/** A caret placed in the right half of a word's last letter reports the
 * offset just past the word, so when `offset` hits no word but the previous
 * character does, that word is used. */
export function matchWordAtOffset(chunkText: string, offset: number, words: WordTiming[]): WordMatch | null {
  return matchExact(chunkText, offset, words) ?? matchExact(chunkText, offset - 1, words);
}

function matchExact(chunkText: string, offset: number, words: WordTiming[]): WordMatch | null {
  if (words.length === 0 || offset < 0 || offset >= chunkText.length) return null;
  const hasOffsets = words.some((w) => w.char_end > w.char_start);

  if (hasOffsets) {
    const idx = words.findIndex((w) => offset >= w.char_start && offset < w.char_end);
    if (idx === -1) return null;
    const first = words[idx];
    // Earliest of any timings sharing this exact range (multi-word rewrite).
    let best = idx;
    for (let i = idx; i >= 0; i--) {
      if (words[i].char_start === first.char_start && words[i].char_end === first.char_end) best = i;
      else break;
    }
    const w = words[best];
    const clicked = chunkText.slice(w.char_start, w.char_end);
    // A single-token digit run read as several words has no 1:1 text.
    const rewritten = best !== idx || /\d/.test(clicked);
    if (!rewritten && !agrees(clicked, w.w)) return null;
    return { index: best, word: w };
  }

  const tokens = [...chunkText.matchAll(/\S+/g)].filter((m) => /[\p{L}\p{N}]/u.test(m[0]));
  if (tokens.length !== words.length) return null;
  const ti = tokens.findIndex((m) => offset >= m.index! && offset < m.index! + m[0].length);
  if (ti === -1 || !agrees(tokens[ti][0], words[ti].w)) return null;
  return { index: ti, word: words[ti] };
}
