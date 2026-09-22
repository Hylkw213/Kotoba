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

export interface WholeDocumentPosition {
  /** Whole-document duration estimate, wall-clock (post-speed) seconds. */
  durationS: number;
  /** Elapsed wall-clock seconds from the start of the document to the
   * current chunk + intra-chunk offset. */
  positionS: number;
}

/**
 * Whole-document duration + elapsed position (M9), for feeding
 * `mediaPositionStateFor` below so the OS lock screen reports "where am I
 * in the book" instead of "where am I in this ~10s chunk" (the M9 bug: the
 * chunk restarting every few seconds made the scrubber meaningless, and on
 * Android is suspected to have made Chrome treat playback as a rapid
 * string of separate short tracks rather than one long one).
 *
 * `chunkDurationsBaseSpeedS` is `useAudioStore().chunkDurationsS` --
 * per-chunk durations at 1.0x, fetched from `GET .../audio/durations` and
 * indexed by position in the document's chunk list (`null` for a chunk not
 * yet synthesized). This is the SAME array `PlayerBar.tsx`'s `computeClock`
 * uses for the in-app "elapsed / total" clock, so whenever both have the
 * same data, the lock-screen numbers this produces agree with the ones the
 * user can already see on screen.
 *
 * This is deliberately a SEPARATE, simpler implementation from
 * `computeClock`, not a shared call into it: `computeClock` lives in
 * `components/PlayerBar.tsx`, which itself imports from this module's
 * sibling `PlayerContext.tsx` (`usePlayer`/`PlayerApi`) -- importing
 * `computeClock` back into `player/` would create a real circular module
 * dependency AND invert the framework-agnostic player layer's dependency
 * on a UI component, which is exactly the "component -> player-internals
 * layering inversion" the comment this replaces already called out for
 * exactly this reason. This task's file-ownership rules also keep
 * `PlayerBar.tsx` off limits to extract a shared core out of. So: no WPM
 * fallback here (unlike `computeClock`, which estimates unknown chunks at
 * 155 WPM when fewer than 20 durations are known) -- if there is at least
 * one known duration, every unknown chunk is estimated at the average of
 * the known ones (the same idea as `computeClock`'s "plenty of known
 * chunks" branch, just without its 20-chunk threshold); if NONE are known
 * yet, this returns `null` rather than guess from word count alone --
 * per the M9 brief, an absent number (the OS just shows no
 * duration/scrubber) is better than a confidently wrong one. In practice a
 * document a user is actively listening to has usually already been
 * synthesized at least well ahead of the playhead (M7's offline flow
 * downloads a FULLY synthesized book before it's ever played at all), so
 * `chunkDurationsBaseSpeedS` usually has few or no gaps and this returns
 * (close to) the exact real total -- the WPM fallback `computeClock` needs
 * for a freshly-opened, still-synthesizing document matters far less here.
 *
 * If a future change needs these two to be pixel-identical, the right fix
 * is extracting `computeClock`'s core into this file and having
 * `PlayerBar.tsx` call it instead of defining its own -- not available
 * under this change's file-ownership constraints.
 */
export function wholeDocumentPositionState(
  chunkDurationsBaseSpeedS: readonly (number | null)[] | null | undefined,
  chunkIndex: number,
  offsetS: number,
  speed: number,
): WholeDocumentPosition | null {
  if (!chunkDurationsBaseSpeedS || chunkDurationsBaseSpeedS.length === 0) return null;
  if (!Number.isInteger(chunkIndex) || chunkIndex < 0 || chunkIndex >= chunkDurationsBaseSpeedS.length) return null;
  const effectiveSpeed = speed > 0 && Number.isFinite(speed) ? speed : 1;

  const isKnown = (d: number | null | undefined): d is number =>
    d !== null && d !== undefined && Number.isFinite(d) && d >= 0;

  let knownSum = 0;
  let knownCount = 0;
  for (const d of chunkDurationsBaseSpeedS) {
    if (isKnown(d)) {
      knownSum += d;
      knownCount++;
    }
  }
  if (knownCount === 0) return null; // nothing real to report yet -- see docstring

  const avgKnownS = knownSum / knownCount;
  let totalBaseS = 0;
  let elapsedBaseS = 0;
  for (let i = 0; i < chunkDurationsBaseSpeedS.length; i++) {
    const d = chunkDurationsBaseSpeedS[i];
    const durS = isKnown(d) ? d : avgKnownS;
    totalBaseS += durS;
    if (i < chunkIndex) elapsedBaseS += durS;
  }

  const totalS = totalBaseS / effectiveSpeed;
  const currentD = chunkDurationsBaseSpeedS[chunkIndex];
  const currentWallClockS = (isKnown(currentD) ? currentD : avgKnownS) / effectiveSpeed;
  const clampedOffsetS = Math.min(Math.max(offsetS, 0), currentWallClockS);
  const positionS = Math.min(elapsedBaseS / effectiveSpeed + clampedOffsetS, totalS);

  return { durationS: totalS, positionS };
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
