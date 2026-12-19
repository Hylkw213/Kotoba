/** Pure in-book text search for the reader's search overlay (issue #63).
 *
 * Matches a query case- and accent-insensitively across the document's
 * sentences (`DocumentText.blocks[].sentences[]`) — the same text the
 * reader already loads for playback — and reports one hit per matching
 * sentence, with chapter/page context and the matched span in original
 * coordinates, so the UI can jump to a hit with the same mechanism
 * bookmarks use (`seekToSentence`).
 */

import type { DocumentText } from "../api/types";

export interface BookSearchHit {
  sentenceId: string;
  blockId: string;
  chapterId: string;
  chapterTitle: string;
  page: number;
  /** The full sentence text, original casing and accenting. */
  sentenceText: string;
  /** Offsets of the first match within `sentenceText` (original text). */
  matchStart: number;
  matchEnd: number;
}

export interface BookSearchResult {
  /** Matches in document order, capped at `limit`. */
  hits: BookSearchHit[];
  /** Total matching sentences, even when `hits` is capped. */
  total: number;
}

/** Case-folds and strips accents so "RÉSUMÉ" and "resume" match each
 * other. NFD decomposes `é` to `e` + combining acute; the combining
 * range U+0300–U+036F is then dropped. */
export function normalizeForSearch(s: string): string {
  return s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

interface CorpusEntry {
  sentenceId: string;
  blockId: string;
  chapterId: string;
  page: number;
  /** Original sentence text. */
  text: string;
  /** `normalizeForSearch(text)`. */
  norm: string;
}

/** The one expensive part of a search is normalizing the whole book, so
 * it's done once per `DocumentText` object and cached. The reader store
 * hands out a fresh object per open, so the cache dies with the document
 * (weakly held). */
const corpusCache = new WeakMap<DocumentText, CorpusEntry[]>();

function corpusFor(text: DocumentText): CorpusEntry[] {
  const cached = corpusCache.get(text);
  if (cached) return cached;
  const corpus: CorpusEntry[] = [];
  for (const block of text.blocks) {
    if (block.sentences.length === 0) continue;
    for (const sentence of block.sentences) {
      const t = block.text.slice(sentence.char_start, sentence.char_end);
      corpus.push({
        sentenceId: sentence.id,
        blockId: block.id,
        chapterId: block.chapter_id,
        page: block.page,
        text: t,
        norm: normalizeForSearch(t),
      });
    }
  }
  corpusCache.set(text, corpus);
  return corpus;
}

/** Maps a match found in the *normalized* sentence back to offsets in the
 * original text. Walks the original one code unit at a time, normalizing
 * each the same way, so normalized position i lands back on the original
 * character it came from. If the walk desyncs from the cached normalized
 * string (exotic code points where per-unit and whole-string
 * normalization disagree), the hit is kept but the span degrades to the
 * sentence start — only the highlight offset suffers. */
function originalRange(entry: CorpusEntry, normStart: number, normLen: number): [number, number] {
  const map: number[] = [];
  for (let i = 0; i < entry.text.length; i++) {
    const piece = normalizeForSearch(entry.text[i]);
    for (let j = 0; j < piece.length; j++) map.push(i);
  }
  if (normStart + normLen <= map.length) {
    return [map[normStart], map[normStart + normLen - 1] + 1];
  }
  return [0, Math.min(normLen, entry.text.length)];
}

/** Searches `text` for `query`. Returns matches in document order, one
 * per matching sentence (a sentence matching twice still yields one hit,
 * at its first match), capped at `limit` rows with `total` reporting the
 * full count. An empty/whitespace query matches nothing. */
export function searchBook(text: DocumentText, rawQuery: string, limit = 200): BookSearchResult {
  const q = normalizeForSearch(rawQuery.trim());
  if (q.length === 0) return { hits: [], total: 0 };

  const titles = new Map(text.chapters.map((c) => [c.id, c.title]));
  const hits: BookSearchHit[] = [];
  let total = 0;
  for (const entry of corpusFor(text)) {
    const idx = entry.norm.indexOf(q);
    if (idx === -1) continue;
    total++;
    if (hits.length >= limit) continue;
    const [start, end] = originalRange(entry, idx, q.length);
    hits.push({
      sentenceId: entry.sentenceId,
      blockId: entry.blockId,
      chapterId: entry.chapterId,
      chapterTitle: titles.get(entry.chapterId) ?? "",
      page: entry.page,
      sentenceText: entry.text,
      matchStart: start,
      matchEnd: end,
    });
  }
  return { hits, total };
}

export interface SearchQuote {
  /** Original text before the match, trimmed to word boundary. */
  before: string;
  /** The matched original substring. */
  match: string;
  /** Original text after the match, trimmed to word boundary. */
  after: string;
  truncatedBefore: boolean;
  truncatedAfter: boolean;
}

/** How much context a hit row shows around the match. */
const QUOTE_BEFORE = 40;
const QUOTE_AFTER = 60;

/** A short excerpt around a match for the hit list row: up to
 * `QUOTE_BEFORE`/`QUOTE_AFTER` original characters of context, each
 * trimmed back/forward to a word boundary so quotes don't cut words in
 * half. */
export function buildQuote(text: string, start: number, end: number): SearchQuote {
  let before = "";
  let truncatedBefore = false;
  if (start > QUOTE_BEFORE) {
    truncatedBefore = true;
    let s = QUOTE_BEFORE;
    while (s > 0 && !/\s/.test(text[s - 1])) s--;
    before = text.slice(0, s);
  } else {
    before = text.slice(0, start);
  }

  let after = "";
  let truncatedAfter = false;
  if (text.length - end > QUOTE_AFTER) {
    truncatedAfter = true;
    let e = end + QUOTE_AFTER;
    while (e < text.length && !/\s/.test(text[e])) e++;
    after = text.slice(end, e);
  } else {
    after = text.slice(end);
  }

  return { before, match: text.slice(start, end), after, truncatedBefore, truncatedAfter };
}
