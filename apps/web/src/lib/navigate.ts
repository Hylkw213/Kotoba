import { useReaderStore } from "../store/reader";

export function parseDocIdFromHash(hash: string): string | null {
  const m = hash.match(/^#\/doc\/([^/]+)$/);
  return m ? decodeURIComponent(m[1]) : null;
}

/** Opens a book in the reader (and loads it into the player). */
export function navigateToDoc(docId: string): void {
  // Same hash => no hashchange; re-clicking a stuck/errored book must retry.
  if (parseDocIdFromHash(window.location.hash) === docId) void useReaderStore.getState().ensureOpen(docId);
  window.location.hash = `#/doc/${encodeURIComponent(docId)}`;
}
