import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";

/** `#/doc/<id>` is the reader. */
export function parseDocIdFromHash(hash: string): string | null {
  const m = hash.match(/^#\/doc\/([^/]+)$/);
  return m ? decodeURIComponent(m[1]) : null;
}

/** Opens a book in the reader (and loads it into the player). `sentenceId`:
 * shows that place (a saved word's); the one being read stays. */
export function navigateToDoc(docId: string, sentenceId?: string | null): void {
  useLearningStore.getState().setPlace(sentenceId ? { docId, sentenceId } : null);
  // Same hash => no hashchange; re-clicking a stuck/errored book must retry.
  if (parseDocIdFromHash(window.location.hash) === docId) void useReaderStore.getState().ensureOpen(docId);
  window.location.hash = `#/doc/${encodeURIComponent(docId)}`;
}
