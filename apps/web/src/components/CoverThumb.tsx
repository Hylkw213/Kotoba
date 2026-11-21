import { useEffect, useState } from "react";
import { getCachedCover, isVersionedCoverUrl, loadCover } from "../lib/coverCache";
import { useReaderStore } from "../store/reader";
import "../cover.css";

/** A book-cover thumbnail, or a plain bordered placeholder box (same
 * aspect ratio) when there's no cover -- shared visual language between
 * the library grid and the lists (sizing/border styling live on the shared
 * `.library-item-cover`/`.library-item-cover-placeholder` classes in
 * `styles.css`).
 *
 * `hasCover` from the API isn't trusted blindly: a failed load falls back to
 * the same placeholder rather than a broken-image icon.
 *
 * Covers with a version (`version`, or looked up by `docId` in the store) go
 * through `lib/coverCache`: the placeholder shows until the decoded image is
 * ready, then the `<img>` fades in; an already-cached cover renders at once.
 * Without a version the plain `<img src>` is used. */
export function CoverThumb({
  src,
  hasCover,
  title,
  version,
  docId,
}: {
  src: string;
  hasCover: boolean;
  title?: string;
  version?: number | null;
  /** Lets the thumb find the cover version itself when the caller only has an id. */
  docId?: string;
}) {
  const storeVersion = useReaderStore((s) => (docId && version === undefined ? s.documents.find((d) => d.id === docId)?.cover_version : undefined));
  const v = version ?? storeVersion ?? null;
  const url = v != null && !src.includes("?") ? `${src}?v=${v}` : src;
  const cached = isVersionedCoverUrl(url);

  const [loaded, setLoaded] = useState<{ url: string; obj: string; fade: boolean } | null>(() => {
    const hit = cached ? getCachedCover(url) : undefined;
    return hit ? { url, obj: hit, fade: false } : null;
  });
  const [broken, setBroken] = useState(false);

  useEffect(() => {
    setBroken(false);
    if (!hasCover || !cached) return;
    const hit = getCachedCover(url);
    if (hit) {
      setLoaded((l) => (l && l.url === url ? l : { url, obj: hit, fade: false }));
      return;
    }
    let live = true;
    loadCover(url).then(
      (obj) => live && setLoaded({ url, obj, fade: true }),
      () => live && setBroken(true),
    );
    return () => {
      live = false;
    };
  }, [url, hasCover, cached]);

  const placeholder = (
    // With a `title` (the library grid) the tile is a small typographic
    // cover; without one (thumbnails in lists) it is a plain neutral tile.
    <div className="library-item-cover library-item-cover-placeholder" aria-hidden="true">
      {title && <span className="library-item-cover-title">{title}</span>}
    </div>
  );
  if (!hasCover || broken) return placeholder;
  if (!cached) {
    return <img className="library-item-cover" src={url} alt="" loading="lazy" onError={() => setBroken(true)} />;
  }
  const ready = loaded && loaded.url === url ? loaded : null;
  if (!ready) return placeholder;
  return (
    <img
      className={`library-item-cover${ready.fade ? " library-item-cover-fade" : ""}`}
      src={ready.obj}
      alt=""
      decoding="async"
      onError={() => setBroken(true)}
    />
  );
}
