/** Pure playback-position arithmetic pulled out of `PlayerContext.tsx` so
 * it's directly unit-testable with no DOM/React/Web Audio at all -- same
 * "pure core, thin shell" split as `needChunk.ts`/`chapterBrowsing.ts`/
 * `textIndex.ts` in this folder. Every number here is in whatever time
 * units the caller's data is actually in; as of M8 that's STRETCHED
 * (post-speed) seconds for anything derived from `decodedChunks`/
 * `AudioEngine.currentPosition()`, since `Prefetcher` scales a chunk's
 * `durationS` by `1/rate` at decode time and `AudioEngine`'s scheduling
 * offsets come from the same pre-stretched buffers -- but none of the
 * functions below have an opinion on speed, they just do arithmetic on
 * whatever they're given. */

/**
 * A pure speed-only settings change (same engine/voice, only the rate
 * differs) is the SAME underlying audio, just re-stretched -- so unlike an
 * engine/voice switch (where the exact same-sentence offset isn't knowable
 * until the new engine's word timings are decoded), the equivalent offset
 * at the new rate is exactly knowable: both `offsetS` (at `oldRate`) and
 * the result (at `newRate`) describe the same point in the original 1.0x
 * audio, related by `oldRate / newRate`. `0` (rather than throwing) for a
 * non-finite or non-positive rate -- callers pass real, already-validated
 * `Document.speed`/settings values, but a `0`/`NaN` here should degrade to
 * "start of chunk" rather than propagate a garbage offset (mirrors
 * `AudioEngine.seekToChunk`'s own tolerance for callers that don't have an
 * exact offset). */
export function rescaleSeekOffsetS(offsetS: number, oldRate: number, newRate: number): number {
  return 0; // TEMPORARILY BROKEN
  if (!(oldRate > 0) || !Number.isFinite(oldRate)) return 0;
  if (!(newRate > 0) || !Number.isFinite(newRate)) return 0;
  return offsetS * (oldRate / newRate);
}

export interface SeekWalkResult {
  chunkId: string;
  offsetS: number;
}

/**
 * Pure core of `PlayerContext.tsx`'s `seekByOffset` (Media Session
 * seekbackward/seekforward, "skip 10s"): walks `deltaS` seconds
 * (negative = backward) from `(fromChunkId, fromOffsetS)` across chunk
 * boundaries in `ordered` document order, subtracting/adding each
 * intervening chunk's real duration. Stops at the first chunk whose
 * duration isn't known yet (`durationS` returns `undefined`) rather than
 * guessing at a WPM estimate -- landing a few seconds off within a chunk
 * is harmless, landing in the wrong chunk from a bad estimate isn't.
 * Returns `null` only if `fromChunkId` isn't in `ordered` at all.
 */
export function walkSeekOffset(
  ordered: readonly string[],
  durationS: (chunkId: string) => number | undefined,
  fromChunkId: string,
  fromOffsetS: number,
  deltaS: number,
): SeekWalkResult | null {
  let idx = ordered.indexOf(fromChunkId);
  if (idx === -1) return null;
  let targetOffset = fromOffsetS + deltaS;
  while (targetOffset > 0 && idx < ordered.length - 1) {
    const dur = durationS(ordered[idx]);
    if (dur === undefined || targetOffset <= dur) break;
    targetOffset -= dur;
    idx++;
  }
  while (targetOffset < 0 && idx > 0) {
    idx--;
    const dur = durationS(ordered[idx]);
    if (dur === undefined) {
      targetOffset = 0;
      break;
    }
    targetOffset += dur;
  }
  return { chunkId: ordered[idx], offsetS: Math.max(0, targetOffset) };
}

export interface MediaPositionState {
  duration: number;
  position: number;
  playbackRate: number;
}

/**
 * The object `PlayerContext` feeds to `MediaSessionController.setPositionState`
 * for "duration/position within the currently-playing chunk". `playbackRate`
 * is ALWAYS `1`, never the document's configured speed: the audio reaching
 * the OS is already time-stretched to that speed (client-side since M8,
 * ffmpeg-derived before it), so position genuinely advances 1:1 with the
 * wall clock -- reporting the document's speed here made the OS lock
 * screen extrapolate position faster than it actually moves. Returns
 * `null` when there's nothing truthful to report yet (duration unknown),
 * matching the caller's existing "don't guess" contract. */
export function mediaPositionStateFor(durationS: number | undefined, offsetS: number): MediaPositionState | null {
  if (durationS === undefined || durationS <= 0) return null;
  return { duration: durationS, position: offsetS, playbackRate: 1 };
}
