/** Player bar button: bookmark the sentence being played (same as the `B`
 * key). Flashes a check for a moment when a bookmark was saved. */

import { useEffect, useState } from "react";
import { usePlayer } from "../player/PlayerContext";
import { useBookmarksStore } from "../store/bookmarks";
import { BookmarkAddGlyph, BookmarkGlyph } from "./BookmarkIcons";

export function BookmarkButton() {
  const player = usePlayer();
  const addedNonce = useBookmarksStore((s) => s.addedNonce);
  const [flash, setFlash] = useState(false);

  useEffect(() => {
    if (addedNonce === 0) return;
    setFlash(true);
    const t = setTimeout(() => setFlash(false), 1600);
    return () => clearTimeout(t);
  }, [addedNonce]);

  return (
    <button
      type="button"
      className={`player-bar-icon${flash ? " active" : ""}`}
      aria-label={flash ? "Bookmark saved" : "Bookmark this sentence"}
      title="Bookmark this sentence (B)"
      onClick={() => player.bookmarkHere()}
    >
      {flash ? <BookmarkGlyph filled /> : <BookmarkAddGlyph />}
    </button>
  );
}
