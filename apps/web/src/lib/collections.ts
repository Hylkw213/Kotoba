/** Collections filter (listening plan #7): the chip row's selection and the
 * predicate it applies. Built-in smart shelves are derived from reading
 * progress / `finished`, never stored. Composes with the sort/group of
 * `libraryGrouping.ts`: this decides which books, that decides the order. */

import type { Document } from "../api/types";

export type SmartShelf = "in-progress" | "finished" | "not-started";

/** `null` = All books, a smart shelf, or a collection id. */
export type ShelfSelection = null | SmartShelf | `c:${string}`;

export const SMART_SHELVES: { id: SmartShelf; label: string }[] = [
  { id: "in-progress", label: "In progress" },
  { id: "finished", label: "Finished" },
  { id: "not-started", label: "Not started" },
];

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

export function matchesShelf(d: Document, sel: ShelfSelection): boolean {
  if (sel == null) return true;
  switch (sel) {
    case "in-progress":
      return started(d) && !isFinished(d);
    case "finished":
      return isFinished(d);
    case "not-started":
      return !started(d) && !isFinished(d);
    default:
      return (d.collection_ids ?? []).includes(sel.slice(2));
  }
}

export const collectionSelection = (id: string): ShelfSelection => `c:${id}`;

const KEY = "library.shelf";

export function loadStoredShelf(): ShelfSelection {
  try {
    const v = window.localStorage.getItem(KEY);
    if (v === "in-progress" || v === "finished" || v === "not-started") return v;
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
