/** Pure timeline/window math for `MediaElementEngine` -- no DOM, no
 * `MediaSource`/`SourceBuffer`, unit-tested directly. Same "pure core, thin
 * shell" split as this folder's other extracted cores (`needChunk.ts`,
 * `playbackMath.ts`, `chapterBrowsing.ts`).
 *
 * Coordinate model
 * -----------------
 * `MediaElementEngine` appends each chunk's WebM/Opus segment to ONE
 * `SourceBuffer` in 'sequence' mode (each append lands immediately after
 * the previous one on the element's `currentTime` timeline, using
 * browser-generated timestamps -- see that file's docstring). Segments
 * concatenate back to back with NO gap between them: `entries` are
 * contiguous, `entries[i+1].ctxStart === entries[i].ctxStart +
 * entries[i].duration` always (modulo eviction dropping a prefix).
 *
 * `ctxStart`/`duration` mirror `AudioEngine.ChunkTiming` exactly
 * (`ctxStart` = where word-timing offset 0 sounds, `duration` = this
 * chunk's audio duration) so `Highlighter` needs no changes at all to
 * consume either engine.
 *
 * `gap_before_ms` -- NOT currently rendered, see `MediaElementEngine.ts`'s
 * "gap_before_ms" docstring section for the full story (in short: the
 * M10.1 backend remux is a pure `-c:a copy` container change with no
 * silence baked in, so there is nothing for this module to subtract --
 * every appended segment IS its content, start to end, and that's exactly
 * what `ctxStart`/`duration` describe here). This module has no gap
 * concept at all as a result -- there's nothing to model until the
 * feature is actually restored.
 */

export interface TimelineEntry {
  chunkId: string;
  /** Start of this chunk's audio on the element's `currentTime` timeline
   * -- word-timing offset 0 sounds here. Matches
   * `AudioEngine.ChunkTiming.ctxStart`. */
  ctxStart: number;
  /** This chunk's audio duration. */
  duration: number;
}

/** End of the appended segment -- also where the NEXT chunk's segment
 * starts, since 'sequence' mode appends contiguously with no gap. */
export function segmentEnd(e: TimelineEntry): number {
  return e.ctxStart + e.duration;
}

/** Index of the entry whose `[ctxStart, ctxStart+duration)` contains `t`,
 * or -1 if `t` isn't covered by anything currently appended (before the
 * first entry, after the last). `entries` must be sorted ascending by
 * `ctxStart` with no overlaps, which `MediaElementEngine` guarantees by
 * always appending in document order via 'sequence' mode and never
 * reordering `entries` except to drop a contiguous prefix on eviction. */
export function findEntryIndexAtTime(
  entries: readonly TimelineEntry[],
  t: number,
  eps = 1e-6,
): number {
  let lo = 0;
  let hi = entries.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const e = entries[mid];
    const end = segmentEnd(e);
    // `eps` is deliberately ONE-SIDED (only guards `ctxStart` against
    // floating-point underflow noise -- `ctxStart`/`duration` are
    // themselves derived from real `buffered.end()` reads, so tiny error
    // is plausible there). The `end` check is a hard `t >= end` with no
    // slop: adding tolerance on BOTH sides would make two adjacent
    // entries' windows overlap by `2*eps` right at their shared boundary,
    // an ambiguous zone where the result would depend on which entry the
    // binary search happens to probe first rather than on `t`. With only
    // the start tolerant, `t === end` (exact boundary) unambiguously
    // belongs to the NEXT entry -- start inclusive, end exclusive.
    if (t < e.ctxStart - eps) {
      hi = mid - 1;
    } else if (t >= end) {
      lo = mid + 1;
    } else {
      return mid;
    }
  }
  return -1;
}

/** In-chunk offset for word-timing lookup. Clamped to 0 so a `t` a hair
 * before `ctxStart` from floating-point slop right at the boundary reads
 * as "before word 0", exactly like `AudioEngine`'s identical clamp. */
export function inChunkOffset(entry: TimelineEntry, t: number): number {
  return Math.max(0, t - entry.ctxStart);
}

/** Element `currentTime` to seek to for `offsetS` into `entry`'s audio. */
export function seekTargetTimeS(entry: TimelineEntry, offsetS: number): number {
  return entry.ctxStart + Math.max(0, offsetS);
}

export interface EvictionPlan {
  /** How many entries to drop from the FRONT of the bookkeeping array
   * (they're always the oldest/earliest, since eviction only ever removes
   * a contiguous prefix that's fallen behind the playhead). */
  dropCount: number;
  /** End of the `SourceBuffer.remove(0, removeEndS)` call that frees the
   * corresponding bytes. Always equal to `segmentEnd` of the last dropped
   * entry, so the removed byte range and the dropped bookkeeping agree
   * exactly. */
  removeEndS: number;
}

/** Decide how much buffered history to evict, given the current playhead
 * and how much to retain behind it. Only ever drops a PREFIX of `entries`
 * (the oldest, furthest-behind chunks) -- `AudioEngine` had no equivalent
 * of this at all (Web Audio never runs out of room the way a
 * `SourceBuffer` does for a 12-hour book's ~5,600 chunks); see
 * `MediaElementEngine`'s module docstring's "Buffer management" section.
 *
 * Deliberately conservative: an entry is only eligible once it has fully
 * ENDED behind the retention window (`segmentEnd(e) <= playheadS -
 * behindWindowS`), so the entry actually containing (or about to contain)
 * the playhead is never touched, no matter how small `behindWindowS` is --
 * evicting what's currently playing (or a moment from playing) would be
 * "the classic MSE bug" for the *forward* direction instead of the
 * backward one this whole feature exists to avoid. Returns `null` when
 * there's nothing (yet) worth evicting, so the caller can skip issuing a
 * no-op `remove()`. */
export function planEviction(
  entries: readonly TimelineEntry[],
  playheadS: number,
  behindWindowS: number,
  eps = 1e-6,
): EvictionPlan | null {
  if (!Number.isFinite(behindWindowS) || behindWindowS < 0) return null;
  const cutoff = playheadS - behindWindowS;
  let dropCount = 0;
  let removeEndS = 0;
  for (const e of entries) {
    const end = segmentEnd(e);
    // Same epsilon `findEntryIndexAtTime` gives a chunk right at its own
    // boundary -- an entry whose end sits exactly ON the cutoff (floating
    // point exact equality, vanishingly rare but not impossible for a
    // playhead landing precisely on a chunk boundary at eviction-check
    // time) must NOT be evicted if position lookup would still consider
    // it current. Erring towards keeping one extra entry a moment too
    // long is harmless; evicting the one about to play is not.
    if (end > cutoff - eps) break;
    dropCount++;
    removeEndS = end;
  }
  if (dropCount === 0) return null;
  return { dropCount, removeEndS };
}

/** Whether `chunkId` currently has a live entry -- i.e. its bytes are
 * still buffered (not evicted, and already appended, not just requested).
 * `MediaElementEngine.seekToChunk` uses this to decide between a free
 * `currentTime` seek (still buffered) and a full reset + re-append
 * (evicted, or never appended in the first place) -- see its docstring
 * for why those need fundamentally different handling under 'sequence'
 * mode. */
export function isBuffered(entries: readonly TimelineEntry[], chunkId: string): boolean {
  return entries.some((e) => e.chunkId === chunkId);
}
