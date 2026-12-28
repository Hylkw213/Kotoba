/** Collections filter (listening plan #7): the chip row's selection and the
 * predicate it applies. Built-in smart shelves are derived from reading
 * progress / `finished`, never stored. Composes with the sort/group of
 * `libraryGrouping.ts`: this decides which books, that decides the order. */

import type { Document, SynthesisProgress } from "../api/types";

export type SmartShelf = "in-progress" | "finished" | "not-started" | "prepared";

/** "learning": the collection of the books to learn a language with. It is
 * there by itself while there are any, and follows `Document.learning`. */
export type ShelfSelection = null | SmartShelf | "learning" | `c:${string}`;

export const SMART_SHELVES: { id: SmartShelf; label: string }[] = [
  { id: "in-progress", label: "In progress" },
  { id: "finished", label: "Finished" },
  { id: "not-started", label: "Not started" },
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

export function matchesShelf(d: Document, sel: ShelfSelection, ctx?: ShelfContext): boolean {
  if (sel == null) return true;
  switch (sel) {
    case "in-progress":
      return started(d) && !isFinished(d);
    case "finished":
      return isFinished(d);
    case "not-started":
      return !started(d) && !isFinished(d);
    case "prepared":
      return ctx != null && isPrepared(d, ctx);
    case "learning":
      return d.learning;
    default:
      return (d.collection_ids ?? []).includes(sel.slice(2));
  }
}

export const collectionSelection = (id: string): ShelfSelection => `c:${id}`;

/** The shelf that shows: a collection that is gone shows everything. */
export function activeShelf(sel: ShelfSelection, docs: Document[], collectionIds: string[]): ShelfSelection {
  if (sel === "learning") return docs.some((d) => d.learning) ? sel : null;
  return sel?.startsWith("c:") && !collectionIds.includes(sel.slice(2)) ? null : sel;
}

const KEY = "library.shelf";

export function loadStoredShelf(): ShelfSelection {
  try {
    const v = window.localStorage.getItem(KEY);
    if (v === "in-progress" || v === "finished" || v === "not-started" || v === "prepared" || v === "learning") return v;
    if (v?.startsWith("c:")) return v as ShelfSelection;
  } catch {
    /* display preference only */
  }
  return null;
}

export function storeShelf(sel: ShelfSelection): void {
  try {
    if (sel == null) window.localStorage.removeItem(KEY);
    else window.localStorage.setItem(KEY, sel);
  } catch {
    /* display preference only */
  }
}
