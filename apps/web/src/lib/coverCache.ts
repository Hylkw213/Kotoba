/** In-memory cache of decoded book covers. The desktop app's `kotoba://`
 * scheme responses aren't in Chromium's HTTP cache, so each `<img>` remount
 * re-fetched and re-decoded. Here each versioned cover URL is fetched once,
 * turned into an object URL and pre-decoded; later lookups are synchronous.
 * Object URLs are only revoked when a newer version of the same doc's cover
 * supersedes them. */
const promises = new Map<string, Promise<string>>();
const resolved = new Map<string, string>();

/** `/api/docs/<id>/cover?v=N` -> `<id>` (null if not a versioned cover URL). */
function docKey(url: string): string | null {
  const m = /^\/api\/docs\/([^/?]+)\/cover\?v=/.exec(url);
  return m ? m[1] : null;
}

export function isVersionedCoverUrl(url: string): boolean {
  return docKey(url) !== null;
}

/** The object URL if already loaded, else undefined (synchronous). */
export function getCachedCover(url: string): string | undefined {
  return resolved.get(url);
}

function supersede(url: string): void {
  const id = docKey(url);
  if (id === null) return;
  for (const [other, obj] of [...resolved]) {
    if (other !== url && docKey(other) === id) {
      resolved.delete(other);
      promises.delete(other);
      URL.revokeObjectURL(obj);
    }
  }
}

export function loadCover(url: string): Promise<string> {
  const existing = promises.get(url);
  if (existing) return existing;
  const p = (async () => {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`cover ${url}: HTTP ${res.status}`);
    const blob = await res.blob();
    const obj = URL.createObjectURL(blob);
    try {
      const img = new Image();
      img.src = obj;
      await img.decode();
    } catch {
      URL.revokeObjectURL(obj);
      throw new Error(`cover ${url}: undecodable`);
    }
    resolved.set(url, obj);
    supersede(url);
    return obj;
  })();
  promises.set(url, p);
  // Don't cache failures: a later attempt may succeed.
  p.catch(() => {
    if (promises.get(url) === p) promises.delete(url);
  });
  return p;
}

/** Warm the cache for `urls` with bounded concurrency; never rejects. */
export async function prefetchCovers(urls: string[], concurrency = 6): Promise<void> {
  const queue = urls.filter((u) => !resolved.has(u));
  const worker = async () => {
    for (let u = queue.shift(); u !== undefined; u = queue.shift()) {
      try {
        await loadCover(u);
      } catch {
        /* the CoverThumb shows its placeholder on its own */
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(concurrency, queue.length) }, worker));
}

/** Test hook. */
export function _resetCoverCache(): void {
  promises.clear();
  resolved.clear();
}
