import type { Document } from "../api/types";
import { isFinished } from "./collections";

/** What to read when `current` has ended: the first book of Read next, or else
 * the next one in its series that isn't finished. */
export function nextBook(docs: Document[], readNext: readonly string[], current: Document): Document | null {
  const usable = (d: Document | undefined): d is Document => !!d && d.id !== current.id && d.status === "ready" && !d.deleted_at;
  const chosen = readNext.map((id) => docs.find((d) => d.id === id)).find(usable);
  if (chosen) return chosen;
  const { series, series_index: at } = current;
  if (!series || at == null) return null;
  const later = docs
    .filter((d) => usable(d) && d.series === series && d.series_index != null && d.series_index > at && !isFinished(d))
    .sort((a, b) => a.series_index! - b.series_index!);
  return later[0] ?? null;
}
