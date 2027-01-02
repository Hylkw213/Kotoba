/** Imperative bookmark actions that need the player: toggle the bookmark on
 * the current sentence (the `B` key, the player bar button) and jump to a
 * bookmark. */

import type { Bookmark } from "../api/types";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { currentSpot } from "./hooks/usePositionPersistence";
import { getDoc, type PlayerRuntime } from "./playerRuntime";

/** The bookmark of just this one sentence, if there is one: the one the
 * player bar button shows as set and removes. A range that merely covers
 * the sentence doesn't count; it's removed from the reader's menu. */
export function sentenceBookmark(items: readonly Bookmark[], sentenceId: string | null): Bookmark | null {
  if (!sentenceId) return null;
  return items.find((b) => b.sentence_id === sentenceId && !b.end_sentence_id) ?? null;
}

export function sayBookmarkFailed(what: "save" | "remove"): void {
  useReaderStore.getState().setNotice(`Couldn't ${what} the bookmark. Try again.`);
}

/** Toggles the bookmark on the sentence being played (or the saved spot
 * while paused): removes it when that sentence has one, else adds one.
 * Resolves to what happened, or null when there is nothing to bookmark yet
 * or the request failed (which it says). */
export async function toggleBookmarkAtCurrentSpot(rt: PlayerRuntime): Promise<"added" | "removed" | null> {
  const doc = getDoc();
  if (!doc) return null;
  const spot = currentSpot(rt, doc.id, { anchored: false });
  if (!spot) return null;
  const store = useBookmarksStore.getState();
  const existing = store.docId === doc.id ? sentenceBookmark(store.items, spot.sentenceId) : null;
  try {
    if (existing) {
      await store.remove(existing.id);
      return "removed";
    }
    await store.add(doc.id, { sentence_id: spot.sentenceId, offset_s: spot.offsetS });
    return "added";
  } catch {
    sayBookmarkFailed(existing ? "remove" : "save");
    return null;
  }
}

/** Seeks to a bookmark's sentence and makes the reader follow from there. */
export function jumpToBookmark(seekToSentence: (id: string) => void, bm: Bookmark): void {
  useReaderStore.getState().setFollowingPlayback(true);
  seekToSentence(bm.sentence_id);
}
