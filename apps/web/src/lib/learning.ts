/** Pure helpers of the language learning reader (#325). */
import type { ChapterWords, Match, ReferenceText, WordLevel, WordStatus, WordToken } from "../api/learning";
import type { Block, DocumentText } from "../api/types";
import { primaryLanguage } from "./language";

/** Languages written without spaces between words. */
const UNSPACED = new Set(["zh", "ja", "th"]);
const RTL = new Set(["ar", "fa", "he", "ur", "yi", "ps", "sd", "ug", "dv"]);

export const isUnspaced = (language: string | null) => UNSPACED.has(primaryLanguage(language) ?? "");
/** Whether readings (pinyin, furigana) can stand above the text. */
export const hasReadings = (language: string | null) => ["zh", "ja"].includes(primaryLanguage(language) ?? "");
/** The levels of the words of a language, easiest first (JLPT). */
export const LEVELS: readonly WordLevel[] = ["N5", "N4", "N3", "N2", "N1"];
/** 1 for the easiest level: the colours go by it (`--level-1`, `LevelTag`). */
export const levelStep = (level: WordLevel) => (LEVELS.indexOf(level) + 1) as 1 | 2 | 3 | 4 | 5;
/** Whether its words have a level (`WordMark`). */
export const hasLevels = (language: string | null) => primaryLanguage(language) === "ja";
export const textDirection = (language: string | null): "rtl" | "ltr" =>
  RTL.has(primaryLanguage(language) ?? "") ? "rtl" : "ltr";

/** Each sentence's match. */
export function matchBySentence(reference: ReferenceText | null): Map<string, Match> {
  const out = new Map<string, Match>();
  for (const m of reference?.matches ?? []) for (const id of m[0]) out.set(id, m);
  return out;
}

export interface ParallelRow {
  /** The sentences on the left: `block.sentences.slice(from, to)`. */
  from: number;
  to: number;
  matches: Match[];
}

/** About a line of a column, in letters. */
const LINE = 50;
/** How wide a text is: a Chinese or Japanese character takes two letters. */
const textWidth = (text: string) => text.length + (text.match(/[\u2e80-\u9fff\uf900-\uffef]/g)?.length ?? 0);

/** A block cut into rows for two columns next to each other. The text flows
 * on until the columns are a line apart; then the next sentence starts a new
 * row in both. Within a long sentence only when they are further apart. */
export function parallelRows(block: Block, matches: ReadonlyMap<string, Match>): ParallelRow[] {
  const rows: ParallelRow[] = [{ from: 0, to: block.sentences.length, matches: [] }];
  let left = 0;
  let right = 0;
  for (const [i, s] of block.sentences.entries()) {
    const match = matches.get(s.id);
    const starts = match?.[0][0] === s.id;
    if (starts && i > 0 && Math.abs(left - right) > LINE * (s.continues ? 3 : 1)) {
      rows[rows.length - 1].to = i;
      rows.push({ from: i, to: block.sentences.length, matches: [] });
      left = right = 0;
    }
    left += textWidth(block.text.slice(s.char_start - block.char_start, s.char_end - block.char_start));
    if (match && starts) {
      rows[rows.length - 1].matches.push(match);
      right += textWidth(match[2]);
    }
  }
  return rows;
}

/** Whether a machine made this translation: the other book doesn't have it. */
export const byMachine = (m: Match): boolean => m[1].length === 0 && m[2] !== "";

/** From how many sentences on a gap is explained: one or two left out by a
 * translator speak for themselves. */
const GAP = 4;

/** The blocks where a passage starts that the other book doesn't have (a
 * preface, a poem left out). Per chapter, since a chapter is where one opens
 * the book. Also when a machine translated it. Empty as long as there are no matches at all. */
export function gapStarts(blocks: Block[], matches: ReadonlyMap<string, Match>): ReadonlySet<string> {
  const starts = new Set<string>();
  if (matches.size === 0) return starts;
  let first: Block | null = null;
  let missing = 0;
  const end = () => {
    if (first && missing >= GAP) starts.add(first.id);
    first = null;
    missing = 0;
  };
  let chapter: string | null = null;
  for (const block of blocks) {
    if (block.chapter_id !== chapter) end();
    chapter = block.chapter_id;
    if (block.kind === "code" || block.sentences.length === 0) continue; // nothing stands beside these
    if (block.sentences.some((s) => matches.has(s.id) && !byMachine(matches.get(s.id)!))) {
      end();
      continue;
    }
    first ??= block;
    missing += block.sentences.length;
  }
  end();
  return starts;
}

/** The languages the user reads: Settings', else the system's own. */
export function languagesRead(fromSettings: string[] | undefined): string[] {
  if (fromSettings?.length) return fromSettings;
  const own = primaryLanguage(typeof navigator === "undefined" ? "en" : navigator.language) ?? "en";
  return own === "en" ? ["en"] : [own, "en"];
}

/** The word at `offset` (into the sentence); one just before it counts too,
 * since a click on a word's last half letter lands behind it. */
export function tokenAt(tokens: WordToken[] | undefined, offset: number): WordToken | null {
  if (!tokens) return null;
  return tokens.find(([s, e]) => offset >= s && offset < e) ?? tokens.find(([, e]) => offset === e) ?? null;
}

export interface TextPiece {
  start: number;
  end: number;
  token: WordToken | null;
}

/** `[start, end)` of a sentence cut into words and what is between them. A
 * word that sticks out of the range is cut off at its edge. */
export function pieces(tokens: WordToken[] | undefined, start: number, end: number): TextPiece[] {
  const out: TextPiece[] = [];
  let at = start;
  for (const token of tokens ?? []) {
    const s = Math.max(at, token[0]);
    const e = Math.min(end, token[1]);
    if (s >= e) continue;
    if (s > at) out.push({ start: at, end: s, token: null });
    out.push({ start: s, end: e, token });
    at = e;
  }
  if (at < end) out.push({ start: at, end, token: null });
  return out;
}

export type StatusMap = Record<string, WordStatus>;

export function statusOf(words: ChapterWords, token: WordToken, statuses: StatusMap): "new" | WordStatus {
  const lemma = words.lemmas[token[2]];
  return Object.hasOwn(statuses, lemma) ? statuses[lemma] : "new";
}

/** A chapter's words that have no status yet. */
export function newWords(words: ChapterWords, statuses: StatusMap): string[] {
  return words.lemmas.filter((l) => !Object.hasOwn(statuses, l));
}

export function sentencePlace(text: DocumentText, sentenceId: string): { text: string; chapterId: string } | null {
  for (const b of text.blocks) {
    const s = b.sentences.find((x) => x.id === sentenceId);
    if (s) return { text: b.text.slice(s.char_start - b.char_start, s.char_end - b.char_start), chapterId: b.chapter_id };
  }
  return null;
}

/** What stands around `text[start:end]`, for a sentence too long to show
 * beside others: whole words, with "…" where it is cut. */
export function clipAround(text: string, start: number, end: number, most = 110): [before: string, word: string, after: string] {
  const [before, word, after] = [text.slice(0, start).trimStart(), text.slice(start, end), text.slice(end).trimEnd()];
  if (before.length + word.length + after.length <= most) return [before, word, after];
  const room = Math.floor((most - word.length) / 2);
  const left = Math.max(room, 2 * room - after.length);
  const right = Math.max(room, 2 * room - before.length);
  // Back to a space, when there is one near (Chinese and Japanese have none).
  const head = before.length <= left ? before : `…${before.slice(-left).replace(/^\S{0,15}\s/, "")}`;
  const tail = after.length <= right ? after : `${after.slice(0, right).replace(/\s\S{0,15}$/, "")}…`;
  return [head, word, tail];
}

/** "1.3 GB", "485 MB". */
export const sizeText = (mb: number) => (mb >= 1000 ? `${(mb / 1000).toFixed(1)} GB` : `${Math.max(1, Math.round(mb))} MB`);

const toHiragana = (c: string) => (c >= "ァ" && c <= "ヶ" ? String.fromCharCode(c.charCodeAt(0) - 0x60) : c);

/** A word cut into what its reading stands above and the kana around it:
 * 食べました, たべました -> ["", 食, た, べました]. */
export function readingParts(word: string, reading: string): { before: string; base: string; reading: string; after: string } {
  const max = Math.min(word.length, reading.length) - 1;
  let head = 0;
  while (head < max && toHiragana(word[head]) === reading[head]) head++;
  let tail = 0;
  while (tail < max - head && toHiragana(word[word.length - 1 - tail]) === reading[reading.length - 1 - tail]) tail++;
  return {
    before: word.slice(0, head),
    base: word.slice(head, word.length - tail),
    reading: reading.slice(head, reading.length - tail),
    after: word.slice(word.length - tail),
  };
}
