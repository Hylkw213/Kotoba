/** Pure walk logic for `AudioEngine`'s `onNeedChunk` callback, extracted
 * out of `PlayerContext.tsx` so it's testable without a DOM/React harness
 * (this file, like `AudioEngine`/`Prefetcher`, never touches React).
 *
 * A chunk the engine needs (a seek/resume target) can already sit in the
 * shared decoded-chunk cache from an earlier pass -- e.g. it was
 * prefetched and delivered once already, then `AudioEngine.seekToChunk()`
 * reset its own `entries` (discarding its copy) and jumped elsewhere.
 * `Prefetcher` never re-delivers a chunk it has already marked `decoded`
 * (it won't re-fetch it either), so without redelivering it here directly
 * from the cache, the engine would wait forever for a delivery that will
 * never come.
 *
 * Redelivering ONLY the requested chunk isn't enough, though: once that
 * lone redelivered chunk finishes playing, `AudioEngine._handleEnded` sees
 * more of the document exists and goes to `buffering`, expecting
 * `schedule()` to be called again for whatever comes next -- but that next
 * chunk was *also* already decoded in an earlier pass (nothing new to
 * fetch), so `Prefetcher` has no reason to redeliver it either, and
 * playback stalls in `buffering` forever right after the one chunk we DID
 * redeliver. So: walk forward from the requested chunk in document order,
 * scheduling every contiguously still-cached chunk directly from the
 * cache, and only hand the first actual gap (a genuine cache miss, or one
 * evicted via `Prefetcher.onEvicted`) to the Prefetcher to fetch/decode
 * normally.
 *
 * Duplicate-schedule hazard: `resetDeliveryAnchor` (called per chunk,
 * below) can itself synchronously flush-and-deliver that exact chunk --
 * if it was decoded out of order and still sitting undelivered behind an
 * earlier chunk, `Prefetcher._flushDeliverable()` delivers it via
 * `onDecoded`, which populates the cache AND schedules it, both as a side
 * effect of the `resetDeliveryAnchor` call. So the cache is read *before*
 * calling `resetDeliveryAnchor`: only a chunk that was ALREADY cached
 * beforehand is scheduled explicitly here -- one that becomes cached only
 * as a result of the `resetDeliveryAnchor` call was just scheduled by that
 * side effect, and scheduling it again here would push a duplicate entry
 * into `AudioEngine` (see its `schedule()` dedup guard for the last line
 * of defense against that).
 */
export interface NeedChunkDeps<TPayload> {
  /** The shared decoded-chunk cache: a payload if `chunkId` is currently
   * decoded and cached, undefined otherwise. */
  getCached: (chunkId: string) => TPayload | undefined;
  /** Re-anchors the Prefetcher's in-order delivery at `chunkId` -- may
   * synchronously deliver `chunkId` (and thus schedule it, via the
   * caller's `onDecoded`) as a side effect if it was decoded but still
   * undelivered. */
  resetDeliveryAnchor: (chunkId: string) => void;
  /** Schedules `chunkId`'s already-decoded `payload` into the engine. */
  schedule: (chunkId: string, payload: TPayload) => void;
  /** The next playable chunk id after `chunkId` in document order, or
   * undefined at (or past) the end. */
  nextPlayableChunkId: (chunkId: string) => string | undefined;
  /** Asks the Prefetcher to fetch/decode a genuine cache miss. */
  requestChunk: (chunkId: string) => void;
}

export function walkOnNeedChunk<TPayload>(startChunkId: string, deps: NeedChunkDeps<TPayload>): void {
  let cursor: string | undefined = startChunkId;
  while (cursor) {
    const cachedBeforeFlush = deps.getCached(cursor);
    deps.resetDeliveryAnchor(cursor);
    if (cachedBeforeFlush) {
      // Already decoded+delivered in an earlier pass -- resetDeliveryAnchor's
      // "already delivered" branch just re-anchors past it without
      // redelivering (nothing re-fetches an already-`decoded` chunk), so it
      // must be scheduled explicitly here.
      deps.schedule(cursor, cachedBeforeFlush);
    } else if (!deps.getCached(cursor)) {
      // Still not cached even after the resetDeliveryAnchor call above --
      // a genuine gap.
      break;
    }
    // else: wasn't cached before, but resetDeliveryAnchor's flush just
    // delivered it out of `pendingDelivery` and the caller's `onDecoded`
    // already scheduled it -- don't schedule it again.
    cursor = deps.nextPlayableChunkId(cursor);
  }
  if (cursor) deps.requestChunk(cursor);
}
