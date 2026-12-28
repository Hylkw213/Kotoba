/** Library sort and grouping (listening plan #8): two choices. Grouping puts
 * the books under headers that fold; sorting is the order inside them. Pure so it is easy to test; the
 * grid (`Library.tsx`) just renders what this returns. */

import type { Document } from "../api/types";
import { normalizeForSearch } from "./bookSearch";
import { SMART_SHELVES, matchesShelf, type CollectionShelf, type StatusShelf } from "./collections";

export type LibrarySort = "recent" | "title";
export type LibraryGroup = "none" | "status" | "collection" | "author" | "series";

export const LIBRARY_SORT_LABELS: Record<LibrarySort, string> = {
  recent: "Recently added",
  title: "Title",
};

export const LIBRARY_GROUP_LABELS: Record<LibraryGroup, string> = {
  none: "None",
  status: "Reading status",
  collection: "Collection",
  author: "Author",
  series: "Series",
};

export const UNKNOWN_AUTHOR = "Unknown author";
export const NO_SERIES = "Not in a series";
export const NO_COLLECTION = "Not in a collection";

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

/** Under fixed headers, in their order, without the empty ones. A book can be
 * under several (it is in two collections). */
function groupUnder(
  docs: Document[],
  headers: { key: string; heading: string; has: (d: Document) => boolean }[],
  rest: string,
): LibrarySection[] {
  const sections = headers.map((h) => ({ key: h.key, heading: h.heading, docs: docs.filter(h.has) }));
  const placed = new Set(sections.flatMap((s) => s.docs));
  return [...sections, { key: REST, heading: rest, docs: docs.filter((d) => !placed.has(d)) }].filter((s) => s.docs.length > 0);
}

/** What is being read first, then what could be next. */
const STATUS_ORDER: StatusShelf[] = ["in-progress", "not-started", "finished"];

/** `docs` in the incoming order (the API's newest-first) unless `sort` says
 * otherwise. Series are always in reading order, and by title an author's
 * series come before the other books. `collections` are the headers of the
 * collection grouping: all of them, or the ones that are filtered on. */
export function sectionsFor(
  docs: Document[],
  {
    sort = "recent",
    group = "none",
    collections = [],
  }: { sort?: LibrarySort; group?: LibraryGroup; collections?: { shelf: CollectionShelf; name: string }[] } = {},
): LibrarySection[] {
  const byTitle = sort === "title";
  const sorted = byTitle ? docs.slice().sort((a, b) => cmp(a.title, b.title)) : docs;
  switch (group) {
    case "author":
      return groupBy(sorted, (d) => d.author ?? null, UNKNOWN_AUTHOR, byTitle ? byAuthorOrder : () => 0);
    case "series":
      return groupBy(sorted, (d) => d.series ?? null, NO_SERIES, (a, b) => (a.series ? bySeriesOrder(a, b) : 0));
    case "status":
      return groupUnder(
        sorted,
        STATUS_ORDER.map((id) => ({
          key: id,
          heading: SMART_SHELVES.find((s) => s.id === id)!.label,
          has: (d) => matchesShelf(d, id),
        })),
        "",
      );
    case "collection":
      return groupUnder(
        sorted,
        collections.map((c) => ({ key: c.shelf, heading: c.name, has: (d) => matchesShelf(d, c.shelf) })),
        NO_COLLECTION,
      );
    default:
      return [{ key: "all", heading: null, docs: sorted }];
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

/** "author" and "series" were sorts before grouping was its own choice; they
 * had the books in title order. */
const wasGroup = (v: string | null): v is "author" | "series" => v === "author" || v === "series";

export function loadStoredSort(): LibrarySort {
  const v = read(SORT_KEY);
  return v === "title" || wasGroup(v) ? "title" : "recent";
}

export function loadStoredGroup(): LibraryGroup {
  const v = read(GROUP_KEY);
  if (v != null && Object.hasOwn(LIBRARY_GROUP_LABELS, v)) return v as LibraryGroup;
  const old = read(SORT_KEY);
  return wasGroup(old) ? old : "none";
}

/** Together: storing the sort alone would lose a grouping kept in it. */
export function storeArrangement(sort: LibrarySort, group: LibraryGroup): void {
  write(SORT_KEY, sort);
  write(GROUP_KEY, group);
}

/** The folded sections, as `<group>:<section key>`: each grouping keeps its own. */
export const foldKey = (group: LibraryGroup, section: string): string => `${group}:${section}`;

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
