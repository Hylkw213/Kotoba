/** Pure playback-position arithmetic pulled out of `PlayerContext.tsx` so
 * it's directly unit-testable with no DOM/React/Web Audio at all -- same
 * "pure core, thin shell" split as `needChunk.ts`/`chapterBrowsing.ts`/
 * `textIndex.ts` in this folder.
 *
 * M10.3: nothing is stretched client-side anymore (`MediaElementEngine`
 * plays the source audio through `element.playbackRate` instead of a
 * hand-rolled WSOLA pass over the PCM -- see that file's module
 * docstring), so every `offsetS`/`durationS` a caller passes in here is in
 * MEDIA time: the same units as the server's word timings and
 * `chunkDurationsS`, unscaled by speed, at every rate. That is what let
 * `rescaleSeekOffsetS` (M8.3's "a pure speed change is the same audio,
 * just re-stretched, so the equivalent offset is exactly knowable by
 * `oldRate/newRate`") disappear outright rather than move here: a speed
 * change no longer touches position at all (see
 * `PlayerContext.tsx`'s `ensurePrefetcherForSettings`), so there is no
 * offset left to rescale. `wholeDocumentPositionState`/
 * `mediaPositionStateFor` below are the two functions that DO still care
 * about speed -- they convert this media-time position into WALL-CLOCK
 * time for the Media Session, which is the one place that distinction
 * still matters. */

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
 *
 * M10.3: `offsetS` is now MEDIA time (unscaled -- see the module docstring),
 * the same units `chunkDurationsBaseSpeedS` was always in, rather than
 * already-wall-clock as it was pre-M10.3 (when `AudioEngine`'s scheduling
 * offsets came from buffers `Prefetcher` had already stretched to the real
 * target rate). So the current chunk's offset is now summed into
 * `elapsedBaseS` BEFORE dividing by speed, not added to an
 * already-divided `elapsedBaseS / effectiveSpeed` afterward -- and it's
 * clamped against the chunk's own BASE duration, not a wall-clock one.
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
  const currentBaseS = isKnown(currentD) ? currentD : avgKnownS;
  const clampedOffsetBaseS = Math.min(Math.max(offsetS, 0), currentBaseS);
  const positionS = Math.min((elapsedBaseS + clampedOffsetBaseS) / effectiveSpeed, totalS);

  return { durationS: totalS, positionS };
}

export interface MediaPositionState {
  duration: number;
  position: number;
  playbackRate: number;
}

/**
 * The object `PlayerContext` feeds to `MediaSessionController.setPositionState`
 * for "duration/position within the currently-playing chunk".
 *
 * M10.3: `playbackRate` is now the REAL configured speed, not a hardcoded
 * `1`. Pre-M10.3 the audio reaching the OS was already time-stretched
 * client-side to the target rate, so position genuinely advanced 1:1 with
 * the wall clock and reporting the document's speed here would have made
 * the OS extrapolate position faster than it actually moved. Now the
 * opposite is true: nothing is stretched, `element.playbackRate` is the
 * real rate, and `duration`/`position` (from `wholeDocumentPositionState`
 * above) are already-converted wall-clock numbers -- so the OS needs the
 * real rate to extrapolate correctly BETWEEN `setPositionState` calls
 * (which don't fire every frame). Falls back to `1x` for a non-finite or
 * non-positive rate, same tolerance every other speed-aware function in
 * this module gives a bad rate. Returns `null` when there's nothing
 * truthful to report yet (duration unknown), matching the caller's
 * existing "don't guess" contract. */
export function mediaPositionStateFor(
  durationS: number | undefined,
  offsetS: number,
  playbackRate: number,
): MediaPositionState | null {
  if (durationS === undefined || durationS <= 0) return null;
  const rate = playbackRate > 0 && Number.isFinite(playbackRate) ? playbackRate : 1;
  return { duration: durationS, position: offsetS, playbackRate: rate };
}
