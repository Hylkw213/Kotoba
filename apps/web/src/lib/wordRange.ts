const CORE = /[\p{L}\p{N}\p{M}]/u;
const JOINER = /['’‐‑-]/;

/** [start, end) of the word around `offset` in `text`: Unicode letters,
 * digits and combining marks, plus apostrophes/hyphens that sit BETWEEN
 * them ("el-Sisi", "Nasser’s", "Erdoğan"). A caret at a word's
 * right edge counts as that word. Null on whitespace/punctuation. */
export function wordRangeAt(text: string, offset: number): [number, number] | null {
  const isWordAt = (i: number): boolean => {
    const c = text[i];
    if (c === undefined) return false;
    if (CORE.test(c)) return true;
    return JOINER.test(c) && i > 0 && CORE.test(text[i - 1] ?? "") && CORE.test(text[i + 1] ?? "");
  };
  let at = offset;
  if (!isWordAt(at)) {
    if (at > 0 && isWordAt(at - 1)) at -= 1;
    else return null;
  }
  let s = at;
  let e = at + 1;
  while (s > 0 && isWordAt(s - 1)) s--;
  while (e < text.length && isWordAt(e)) e++;
  return [s, e];
}
