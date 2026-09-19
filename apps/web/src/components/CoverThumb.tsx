import { useState } from "react";

/** A book-cover thumbnail, or a plain bordered placeholder box (same
 * aspect ratio) when there's no cover -- shared visual language between
 * the "My Books" grid (`Library.tsx`, already-uploaded documents) and the
 * "Library" folder-browse tab (`LibraryFolder.tsx`, not-yet-imported
 * books), so "a book with/without a cover" only has one look anywhere in
 * this app. Sizing/aspect-ratio/border styling live on the shared
 * `.library-item-cover`/`.library-item-cover-placeholder` classes in
 * `styles.css`.
 *
 * `hasCover` from the API isn't trusted blindly: an `onError` on the
 * `<img>` itself (a stale flag, or the cover file having since been
 * removed/unreadable) falls back to the same placeholder rather than
 * showing a broken-image icon. */
export function CoverThumb({ src, hasCover }: { src: string; hasCover: boolean }) {
  const [broken, setBroken] = useState(false);
  const showPlaceholder = !hasCover || broken;
  if (showPlaceholder) {
    return <div className="library-item-cover library-item-cover-placeholder" aria-hidden="true" />;
  }
  return (
    <img className="library-item-cover" src={src} alt="" loading="lazy" onError={() => setBroken(true)} />
  );
}
