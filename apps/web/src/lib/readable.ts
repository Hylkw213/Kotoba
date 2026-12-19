import type { Document } from "../api/types";

/** Whether the reader and player can open `doc`. Anything that needs the
 * whole book (downloading, exporting) checks `status === "ready"` instead. */
export function isReadable(doc: Pick<Document, "status" | "readable">): boolean {
  return doc.status === "ready" || doc.readable === true;
}
