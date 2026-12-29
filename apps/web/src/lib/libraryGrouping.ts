/** Library sort (listening plan #8): one choice. By author or series puts the
 * books under headers that fold. Pure so it is easy to test; the
 * grid (`Library.tsx`) just renders what this returns. */

import type { Document } from "../api/types";
import { normalizeForSearch } from "./bookSearch";

/** `custom`: the order the user gave the books of a collection. */
export type LibrarySort = "recent" | "title" | "author" | "series" | "custom";

export const LIBRARY_SORT_LABELS: Record<LibrarySort, string> = {
  recent: "Recently added",
  title: "Title",
  author: "Author",
  series: "Series",
  custom: "My order",
};

export const UNKNOWN_AUTHOR = "Unknown author";
export const NO_SERIES = "Not in a series";

export interface LibrarySection {
  key: string;
  /** Header text; `null` = no header (not grouped). */
  heading: string | null;
  docs: Document[];
}

const collator = new Intl.Collator(undefined, { sensitivity: "base", numeric: true });

function cmp(a: string, b: string): number {
  return collator.compare(a, b);
}

/** "Book 2 of Saga" (the index prints without a trailing ".0"). */
export function seriesLabel(doc: Pick<Document, "series" | "series_index">): string | null {
  if (!doc.series) return null;
  if (doc.series_index == null) return doc.series;
  return `Book ${formatIndex(doc.series_index)} of ${doc.series}`;
}

export function formatIndex(n: number): string {
  return Number.isInteger(n) ? String(n) : String(Math.round(n * 100) / 100);
}

/** Series index ascending, books without an index after those with one,
 * then by title. */
function bySeriesOrder(a: Document, b: Document): number {
  const ai = a.series_index ?? Number.POSITIVE_INFINITY;
  const bi = b.series_index ?? Number.POSITIVE_INFINITY;
  if (ai !== bi) return ai < bi ? -1 : 1;
  return cmp(a.title, b.title);
}

/** Within one author: series (alphabetical) in index order first, then the
 * books that aren't in a series, by title. */
function byAuthorOrder(a: Document, b: Document): number {
  if (!!a.series !== !!b.series) return a.series ? -1 : 1;
  if (a.series && b.series) {
    const c = cmp(a.series, b.series);
    if (c !== 0) return c;
    return bySeriesOrder(a, b);
  }
  return cmp(a.title, b.title);
}

/** What is left over goes under the last header, whatever the grouping. */
const REST = "\u0000unknown";

function groupBy(
  docs: Document[],
  keyOf: (d: Document) => string | null,
  fallback: string,
  order: (a: Document, b: Document) => number,
): LibrarySection[] {
  const groups = new Map<string, Document[]>();
  for (const d of docs) {
    const k = keyOf(d) ?? "";
    const list = groups.get(k);
    if (list) list.push(d);
    else groups.set(k, [d]);
  }
  const keys = [...groups.keys()].sort((a, b) => {
    if (a === "" || b === "") return a === "" ? (b === "" ? 0 : 1) : -1; // unknown last
    return cmp(a, b);
  });
  return keys.map((k) => ({
    key: k || REST,
    heading: k || fallback,
    docs: groups.get(k)!.slice().sort(order),
  }));
}

/** `docs` as `ids` has them; a book that isn't in it comes last. */
function byOwnOrder(docs: Document[], ids: readonly string[] = []): Document[] {
  const at = new Map(ids.map((id, i) => [id, i]));
  const place = (d: Document) => at.get(d.id) ?? ids.length;
  return docs.slice().sort((a, b) => place(a) - place(b));
}

/** `docs` in the incoming order (the API's newest-first) unless `sort` says
 * otherwise. Series are in reading order, and an author's series come before
 * the other books. `custom` takes the books as `order` has them. */
export function sectionsFor(
  docs: Document[],
  { sort = "recent", order }: { sort?: LibrarySort; order?: readonly string[] } = {},
): LibrarySection[] {
  const one = (sorted: Document[]) => [{ key: "all", heading: null, docs: sorted }];
  switch (sort) {
    case "author":
      return groupBy(docs, (d) => d.author ?? null, UNKNOWN_AUTHOR, byAuthorOrder);
    case "series":
      return groupBy(docs, (d) => d.series ?? null, NO_SERIES, bySeriesOrder);
    case "title":
      return one(docs.slice().sort((a, b) => cmp(a.title, b.title)));
    case "custom":
      return one(byOwnOrder(docs, order));
    default:
      return one(docs);
  }
}

/** Whether the library search `query` (already `normalizeForSearch`ed)
 * finds the book: in its title, author or series, ignoring case and
 * accents, the same way the in-book search and the phone do (#283). */
export function matchesLibraryQuery(
  doc: Pick<Document, "title"> & { author?: string | null; series?: string | null },
  query: string,
): boolean {
  return [doc.title, doc.author, doc.series].some((v) => v != null && normalizeForSearch(v).includes(query));
}

const SORT_KEY = "library.sort";
const GROUP_KEY = "library.group";
const FOLDED_KEY = "library.folded";

function read(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null; // display preference only
  }
}

function write(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* display preference only */
  }
}

export function loadStoredSort(): LibrarySort {
  // Test builds of 1.1.1 had grouping as a choice of its own.
  const group = read(GROUP_KEY);
  const v = group === "author" || group === "series" ? group : read(SORT_KEY);
  return v != null && Object.hasOwn(LIBRARY_SORT_LABELS, v) ? (v as LibrarySort) : "recent";
}

export function storeSort(sort: LibrarySort): void {
  write(SORT_KEY, sort);
  try {
    window.localStorage.removeItem(GROUP_KEY);
  } catch {
    /* display preference only */
  }
}

/** The folded sections, as `<sort>:<section key>`: author and series each keep their own. */
export const foldKey = (sort: LibrarySort, section: string): string => `${sort}:${section}`;

export function loadFolded(): Set<string> {
  try {
    const v: unknown = JSON.parse(read(FOLDED_KEY) ?? "[]");
    return new Set(Array.isArray(v) ? v.filter((k): k is string => typeof k === "string") : []);
  } catch {
    return new Set();
  }
}

export function storeFolded(folded: ReadonlySet<string>): void {
  write(FOLDED_KEY, JSON.stringify([...folded]));
}
