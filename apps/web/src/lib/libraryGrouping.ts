/** Library sort / grouping (listening plan #8): by author -> series ->
 * series index, with section headers. Pure so it is easy to test; the
 * grid (`Library.tsx`) just renders what this returns. */

import type { Document } from "../api/types";
import { normalizeForSearch } from "./bookSearch";

export type LibrarySort = "recent" | "title" | "author" | "series";

export const LIBRARY_SORT_LABELS: Record<LibrarySort, string> = {
  recent: "Recently added",
  title: "Title",
  author: "Author",
  series: "Series",
};

export const UNKNOWN_AUTHOR = "Unknown author";
export const NO_SERIES = "Not in a series";

export interface LibrarySection {
  key: string;
  /** Header text; `null` = no header (flat sorts). */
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
    key: k || "\u0000unknown",
    heading: k || fallback,
    docs: groups.get(k)!.slice().sort(order),
  }));
}

/** `docs` in the incoming order (the API's newest-first) unless `sort`
 * says otherwise. `flatOrder` is applied by the caller for "recent". */
export function sectionsFor(docs: Document[], sort: LibrarySort): LibrarySection[] {
  switch (sort) {
    case "title":
      return [{ key: "all", heading: null, docs: docs.slice().sort((a, b) => cmp(a.title, b.title)) }];
    case "author":
      return groupBy(docs, (d) => d.author ?? null, UNKNOWN_AUTHOR, byAuthorOrder);
    case "series":
      return groupBy(docs, (d) => d.series ?? null, NO_SERIES, bySeriesOrder);
    default:
      return [{ key: "all", heading: null, docs }];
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

export function loadStoredSort(): LibrarySort {
  try {
    const v = window.localStorage.getItem(SORT_KEY);
    return v === "title" || v === "author" || v === "series" ? v : "recent";
  } catch {
    return "recent";
  }
}

export function storeSort(sort: LibrarySort): void {
  try {
    window.localStorage.setItem(SORT_KEY, sort);
  } catch {
    /* display preference only */
  }
}
