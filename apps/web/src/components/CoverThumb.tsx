import { useEffect, useState, type ReactNode } from "react";
import { getCachedCover, isVersionedCoverUrl, loadCover } from "../lib/coverCache";
import { useReaderStore } from "../store/reader";
import { Cover, type CoverSize } from "../ui";

/** A book's <Cover>, with its picture loaded: the plain tile when there is
 * no cover. How it looks (`size`, `square`, ...) is the part's.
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
  children,
  ...look
}: {
  src: string;
  hasCover: boolean;
  title?: string;
  version?: number | null;
  /** Lets the thumb find the cover version itself when the caller only has an id. */
  docId?: string;
  size?: CoverSize;
  square?: boolean;
  lift?: boolean;
  selected?: boolean;
  className?: string;
  /** What sits on the cover (badges, a tick). */
  children?: ReactNode;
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

  // With a `title` (the library grid) the tile is a small typographic cover;
  // without one (thumbnails in lists) it is a plain neutral tile.
  const ready = loaded && loaded.url === url ? loaded : null;
  const shown = !hasCover || broken ? null : cached ? (ready?.obj ?? null) : url;
  return (
    <Cover
      {...look}
      src={shown}
      title={title}
      fade={cached && ready?.fade}
      lazy={!cached}
      onError={() => setBroken(true)}
    >
      {children}
    </Cover>
  );
}
