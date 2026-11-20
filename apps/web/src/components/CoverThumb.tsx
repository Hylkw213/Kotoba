import { useState } from "react";

/** A book-cover thumbnail, or a plain bordered placeholder box (same
 * aspect ratio) when there's no cover -- shared visual language between
 * the "Documents" tab and the "Library" tab (both render through the same
 * `Library.tsx` grid, see `App.tsx`/`LibraryTab.tsx`), so "a book
 * with/without a cover" only has one look anywhere in this app.
 * Sizing/aspect-ratio/border styling live on the shared
 * `.library-item-cover`/`.library-item-cover-placeholder` classes in
 * `styles.css`.
 *
 * `hasCover` from the API isn't trusted blindly: an `onError` on the
 * `<img>` itself (a stale flag, or the cover file having since been
 * removed/unreadable) falls back to the same placeholder rather than
 * showing a broken-image icon. */
export function CoverThumb({ src, hasCover, title }: { src: string; hasCover: boolean; title?: string }) {
  const [broken, setBroken] = useState(false);
  const showPlaceholder = !hasCover || broken;
  if (showPlaceholder) {
    // With a `title` (the library grid) the tile is a small typographic
    // cover; without one (thumbnails in lists) it is a plain neutral tile.
    return (
      <div className="library-item-cover library-item-cover-placeholder" aria-hidden="true">
        {title && <span className="library-item-cover-title">{title}</span>}
      </div>
    );
  }
  return (
    <img className="library-item-cover" src={src} alt="" loading="lazy" onError={() => setBroken(true)} />
  );
}
