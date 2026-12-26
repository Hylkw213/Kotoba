/** The two books of a pair to learn with (#325): which one is learned from,
 * which one stands beside it, and whether they belong together at all. */
import type { ReferenceState } from "../api/learning";
import type { Document } from "../api/types";
import { languageName, primaryLanguage } from "./language";

type Book = Pick<Document, "id" | "language">;

/** How well the user reads a language: 0 is best, Infinity not at all. */
function readRank(book: Book, reads: string[]): number {
  const i = reads.indexOf(primaryLanguage(book.language) ?? "");
  return i === -1 ? Infinity : i;
}

/** Two books dropped together, as [the one to learn from, its translation]:
 * the translation is the one in the language the user reads best. As they
 * came when that doesn't tell. */
export function sortPair<T extends Book>(a: T, b: T, reads: string[]): [T, T] {
  return readRank(a, reads) < readRank(b, reads) ? [b, a] : [a, b];
}

/** Whether a single book is rather the translation: in a language the user reads. */
export const isRead = (book: Book, reads: string[]) => readRank(book, reads) !== Infinity;

/** Why these two can't be a pair, or null. */
export function pairProblem(ours: Book, theirs: Book): string | null {
  if (ours.id === theirs.id) return "This is the same file twice. Add the book in another language too.";
  const language = primaryLanguage(ours.language);
  if (language && language === primaryLanguage(theirs.language)) {
    return `Both are in ${languageName(language)}. One has to be in the language you are learning. If a language is wrong, change it above.`;
  }
  return null;
}

/** Two editions of one book match for 80% or more, two different books for
 * less than 30%; a shortened edition is in between. */
const SAME_BOOK = 0.45;

/** Whether a finished match says these are not the same book. */
export const looksWrong = (r: ReferenceState) =>
  r.kind === "edition" && r.status === "ready" && r.covered !== null && r.covered < SAME_BOOK;

/** Books that can stand beside `doc`: in another language, the ones in a
 * language the user reads first. */
export function editionCandidates(doc: Document, documents: Document[], reads: string[]): Document[] {
  const own = primaryLanguage(doc.language);
  const rank = (d: Document) => {
    const i = reads.indexOf(primaryLanguage(d.language) ?? "");
    return i === -1 ? reads.length : i;
  };
  const sameAuthor = (d: Document) => Number(!(doc.author && d.author && doc.author === d.author));
  return documents
    .filter((d) => d.id !== doc.id && d.status === "ready" && d.language && primaryLanguage(d.language) !== own)
    .sort((a, b) => rank(a) - rank(b) || sameAuthor(a) - sameAuthor(b) || a.title.localeCompare(b.title));
}
