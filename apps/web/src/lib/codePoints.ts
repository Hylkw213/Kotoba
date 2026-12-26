/** The api counts text in Unicode code points, a JavaScript string in UTF-16
 * units. They differ after a character outside the basic plane (most emoji,
 * some rare Chinese characters): two units, one code point. So every offset
 * the api sends (blocks, sentences, italics, chunks, word timings) is turned
 * into units here once, where it is loaded; everything after that can index
 * strings with it. The phone does the same (`code_points.dart`, #272).
 *
 * No offset goes back to the api: positions and bookmarks are sentence ids. */
import type { ChapterWords, WordMatches } from "../api/learning";
import type { Chunk, DocumentText, WordTiming } from "../api/types";

/** `text`'s offsets from code points to units; null when they are the same. */
function unitsOf(text: string): ((point: number) => number) | null {
  if (!/[\ud800-\udfff]/.test(text)) return null;
  const units = [0];
  for (const c of text) units.push(units[units.length - 1] + c.length);
  // Past either end the distance stays what it was.
  const last = units.length - 1;
  return (point) => (point < 0 ? point : point > last ? units[last] + point - last : units[point]);
}

/** A book's text as the api sends it, with its offsets in UTF-16 units. */
export function textInUnits(text: DocumentText): DocumentText {
  let extra = 0; // units more than code points, in the blocks so far
  let changed = false;
  const blocks = text.blocks.map((block) => {
    const units = unitsOf(block.text);
    if (!units && !extra) return block;
    changed = true;
    const local = units ?? ((point: number) => point);
    const start = block.char_start + extra;
    const at = (point: number) => start + local(point - block.char_start);
    const moved = {
      ...block,
      char_start: start,
      char_end: at(block.char_end),
      sentences: block.sentences.map((s) => ({ ...s, char_start: at(s.char_start), char_end: at(s.char_end) })),
      ...(block.emphasis && {
        emphasis: block.emphasis.map((e) => ({ ...e, start: local(e.start), end: local(e.end) })),
      }),
    };
    extra = moved.char_end - block.char_end;
    return moved;
  });
  return changed ? { ...text, blocks } : text;
}

/** The api's chunks with their offsets in units. `text` is the book's, from
 * `textInUnits`. */
export function chunksInUnits(chunks: Chunk[], text: DocumentText): Chunk[] {
  let extra = 0;
  const moves = new Map<string, (point: number) => number>();
  for (const block of text.blocks) {
    const units = unitsOf(block.text);
    if (!units && !extra) continue;
    const start = block.char_start;
    const startPoint = start - extra;
    const local = units ?? ((point: number) => point);
    moves.set(block.id, (point) => start + local(point - startPoint));
    if (units) extra += block.text.length - [...block.text].length;
  }
  if (!moves.size) return chunks;
  return chunks.map((c) => {
    const at = moves.get(c.block_id);
    return at ? { ...c, char_start: at(c.char_start), char_end: at(c.char_end) } : c;
  });
}

/** Word timings with their offsets, which count from the start of
 * `chunkText`, in units. */
export function wordsInUnits(words: WordTiming[], chunkText: string | undefined): WordTiming[] {
  const units = chunkText ? unitsOf(chunkText) : null;
  return units ? words.map((w) => ({ ...w, char_start: units(w.char_start), char_end: units(w.char_end) })) : words;
}

/** A chapter's words, which count from the start of their sentence, in units.
 * `text` is the book's, from `textInUnits`. */
export function chapterWordsInUnits(words: ChapterWords, text: DocumentText | null): ChapterWords {
  const sentences = { ...words.sentences };
  let changed = false;
  for (const block of text?.blocks ?? []) {
    if (!/[\ud800-\udfff]/.test(block.text)) continue;
    for (const s of block.sentences) {
      const tokens = Object.hasOwn(sentences, s.id) ? sentences[s.id] : null;
      const units = tokens && unitsOf(block.text.slice(s.char_start - block.char_start, s.char_end - block.char_start));
      if (!units) continue;
      changed = true;
      sentences[s.id] = tokens.map(([start, end, ...rest]) => [units(start), units(end), ...rest]);
    }
  }
  return changed ? { ...words, sentences } : words;
}

/** Which words of `sentences` are which of `translation`, in units. */
export function matchesInUnits(found: WordMatches, sentences: string[], translation: string): WordMatches {
  const there = unitsOf(translation);
  return found.map((pairs, i) => {
    const here = unitsOf(sentences[i] ?? "");
    if (!here && !there) return pairs;
    return pairs.map(([start, from, to, sure]) => [here?.(start) ?? start, there?.(from) ?? from, there?.(to) ?? to, sure]);
  });
}
