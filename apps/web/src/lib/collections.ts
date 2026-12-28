/** Collections filter (listening plan #7): the chip row's selection and the
 * predicate it applies. Several shelves can be on at once: shelves of the same
 * kind add books (In progress + Not started), different kinds narrow them down
 * (Not started, in Sci-fi). Built-in smart shelves are derived from reading
 * progress / `finished`, never stored. Composes with the sort/group of
 * `libraryGrouping.ts`: this decides which books, that decides the order. */

import type { Document, SynthesisProgress } from "../api/types";

export type StatusShelf = "in-progress" | "finished" | "not-started";
export type SmartShelf = StatusShelf | "prepared";

export type CollectionShelf = `c:${string}`;
export type Shelf = SmartShelf | CollectionShelf;

export const SMART_SHELVES: { id: SmartShelf; label: string }[] = [
  { id: "in-progress", label: "In progress" },
  { id: "not-started", label: "Not started" },
  { id: "finished", label: "Finished" },
  { id: "prepared", label: "Prepared" },
];

/** What "Prepared" needs beyond the document itself. */
export interface ShelfContext {
  /** Ids of books currently in the preparation queue. */
  queuedIds: ReadonlySet<string>;
  /** Per-book synthesis coverage (the store's `synthesisProgress`). */
  progress: Record<string, SynthesisProgress | undefined>;
}

/** A book is Prepared when the user chose to prepare it (`audio_mode ===
 * "full"`), it has left the queue, and its audio is complete.
 *
 * Why these three: `audio_mode` says the whole book was asked for (audio made
 * just by listening never sets it, and `background_synthesis` mirrors it);
 * the queue entry disappears the moment the book finishes, so "not queued"
 * excludes books still waiting or running; and coverage `fraction >= 1`
 * (ready + degraded chunks over total) is the only signal that the audio is
 * actually all there, e.g. after "Delete audio" the mode can still read
 * "full" while coverage has dropped below 1. The storage listing's
 * `downloaded` flag is a per-book disk fact that needs a separate request,
 * so the Library chips (which already hold coverage) don't use it. */
export function isPrepared(d: Document, ctx: ShelfContext): boolean {
  if (d.status !== "ready" || d.audio_mode !== "full" || ctx.queuedIds.has(d.id)) return false;
  // Only the rest was asked for: coverage of the whole book says nothing. It
  // is done when the api says so, or (until the list is loaded again) when it
  // left the queue by itself, which leaves `background_synthesis` on.
  if (d.prepare_from_sentence_id) return !!d.prepared_at || d.background_synthesis;
  const p = ctx.progress[d.id];
  return !!p && p.total > 0 && p.fraction >= 1;
}

/** Same "has been started" test as the Continue row (`ContinueRow.tsx`). */
function started(d: Document): boolean {
  return (
    (d.reading_progress != null && d.reading_progress > 0) ||
    (d.reading_progress == null && d.position_sentence_id != null)
  );
}

export function isFinished(d: Document): boolean {
  return !!d.finished || (d.reading_progress != null && d.reading_progress >= 0.99);
}

/** Started and not finished, with a place to go on from: such a book can be
 * prepared from there on instead of whole. */
export function canPrepareRest(d: Document): boolean {
  return started(d) && !isFinished(d) && d.position_sentence_id != null;
}

export function matchesShelf(d: Document, sel: Shelf, ctx?: ShelfContext): boolean {
  switch (sel) {
    case "in-progress":
      return started(d) && !isFinished(d);
    case "finished":
      return isFinished(d);
    case "not-started":
      return !started(d) && !isFinished(d);
    case "prepared":
      return ctx != null && isPrepared(d, ctx);
    default:
      return (d.collection_ids ?? []).includes(sel.slice(2));
  }
}

export const collectionSelection = (id: string): CollectionShelf => `c:${id}`;

export const isCollectionShelf = (s: Shelf): s is CollectionShelf => s.startsWith("c:");

type ShelfKind = "status" | "prepared" | "collection";
const kindOf = (s: Shelf): ShelfKind => (isCollectionShelf(s) ? "collection" : s === "prepared" ? "prepared" : "status");

/** Whether the book is on the shelves that are on: on one of each kind. */
export function matchesShelves(d: Document, shelves: readonly Shelf[], ctx?: ShelfContext): boolean {
  const kinds = new Set(shelves.map(kindOf));
  return [...kinds].every((k) => shelves.some((s) => kindOf(s) === k && matchesShelf(d, s, ctx)));
}

/** How many books `shelf` has within the other kinds that are on: what
 * choosing it brings, so a count is never of books that wouldn't show. */
export function shelfCount(docs: Document[], shelf: Shelf, on: readonly Shelf[], ctx?: ShelfContext): number {
  const others = [...on.filter((s) => kindOf(s) !== kindOf(shelf)), shelf];
  return docs.filter((d) => matchesShelves(d, others, ctx)).length;
}

export const toggleShelf = (on: readonly Shelf[], shelf: Shelf): Shelf[] =>
  on.includes(shelf) ? on.filter((s) => s !== shelf) : [...on, shelf];

/** The shelves that show: a collection that is gone no longer counts. */
export function activeShelves(on: readonly Shelf[], collectionIds: string[]): Shelf[] {
  return on.filter((s) => !isCollectionShelf(s) || collectionIds.includes(s.slice(2)));
}

/** All books and Languages each keep their own. */
export type ShelfPage = "library" | "learning";
const keyOf = (page: ShelfPage) => `${page}.shelf`;

const isShelf = (v: string): v is Shelf =>
  /^c:./.test(v) || SMART_SHELVES.some((s) => s.id === v);

/** Stored with commas between them, so the one shelf an older version kept
 * reads the same. */
export function loadStoredShelves(page: ShelfPage = "library"): Shelf[] {
  try {
    return [...new Set((window.localStorage.getItem(keyOf(page)) ?? "").split(",").filter(isShelf))];
  } catch {
    return []; // display preference only
  }
}

export function storeShelves(on: readonly Shelf[], page: ShelfPage = "library"): void {
  try {
    if (on.length === 0) window.localStorage.removeItem(keyOf(page));
    else window.localStorage.setItem(keyOf(page), on.join(","));
  } catch {
    /* display preference only */
  }
}
