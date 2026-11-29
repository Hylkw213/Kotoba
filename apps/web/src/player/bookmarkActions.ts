/** Imperative bookmark actions that need the player: bookmark the current
 * sentence (the `B` key, the player bar button) and jump to a bookmark. */

import type { Bookmark } from "../api/types";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { currentSpot } from "./hooks/usePositionPersistence";
import { getDoc, type PlayerRuntime } from "./playerRuntime";

/** Bookmarks the sentence being played (or the saved spot while paused).
 * Resolves to the bookmark, or null when there is nothing to bookmark yet
 * or the request failed. */
export async function bookmarkCurrentSpot(rt: PlayerRuntime): Promise<Bookmark | null> {
  const doc = getDoc();
  if (!doc) return null;
  const spot = currentSpot(rt, doc.id);
  if (!spot) return null;
  try {
    return await useBookmarksStore.getState().add(doc.id, { sentence_id: spot.sentenceId, offset_s: spot.offsetS });
  } catch {
    return null;
  }
}

/** Seeks to a bookmark's sentence and makes the reader follow from there. */
export function jumpToBookmark(seekToSentence: (id: string) => void, bm: Bookmark): void {
  useReaderStore.getState().setFollowingPlayback(true);
  seekToSentence(bm.sentence_id);
}
