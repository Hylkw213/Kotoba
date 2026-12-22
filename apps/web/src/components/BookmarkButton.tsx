/** Player bar button: bookmark the sentence being played, or remove its
 * bookmark when it has one (same as the `B` key). Shows a filled ribbon
 * while the sentence is bookmarked, and flashes "saved" for a moment when a
 * bookmark is added from here or the keyboard. */

import { useEffect, useState } from "react";
import { usePlayer } from "../player/PlayerContext";
import { sentenceBookmark } from "../player/bookmarkActions";
import { useAudioStore } from "../store/audio";
import { useBookmarksStore } from "../store/bookmarks";
import { BookmarkAddGlyph, BookmarkGlyph } from "./BookmarkIcons";
import { IconButton } from "../ui";

export function BookmarkButton() {
  const player = usePlayer();
  const addedNonce = useBookmarksStore((s) => s.addedNonce);
  const items = useBookmarksStore((s) => s.items);
  const bookmarksDocId = useBookmarksStore((s) => s.docId);
  const audioDocId = useAudioStore((s) => s.docId);
  const sentenceId = useAudioStore((s) => s.currentSentenceId);
  const bookmarked = bookmarksDocId !== null && bookmarksDocId === audioDocId && sentenceBookmark(items, sentenceId) !== null;
  const [flash, setFlash] = useState(false);

  useEffect(() => {
    if (addedNonce === 0) return;
    setFlash(true);
    const t = setTimeout(() => setFlash(false), 1600);
    return () => clearTimeout(t);
  }, [addedNonce]);

  // The "saved" flash only while the bookmark is still there: pressing again
  // during it removes the bookmark, and the button must say so at once.
  const saved = flash && bookmarked;

  return (
    <IconButton
      variant="quiet"
      className="player-bar-icon"
      active={bookmarked}
      label={saved ? "Bookmark saved" : bookmarked ? "Remove bookmark" : "Bookmark this sentence"}
      aria-pressed={bookmarked}
      title={bookmarked ? "Remove this sentence's bookmark (B)" : "Bookmark this sentence (B)"}
      onClick={() => player.toggleBookmarkHere()}
    >
      {bookmarked ? <BookmarkGlyph filled /> : <BookmarkAddGlyph />}
    </IconButton>
  );
}
