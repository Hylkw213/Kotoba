/** The player bar's elapsed/total clock math, pure (no React) so the
 * Connect reporter can compute the same numbers. Re-exported by
 * `components/PlayerBar.tsx`. */

const WORDS_PER_MINUTE = 155;

export interface ClockEstimate {
  elapsedEstimateS: number;
  totalEstimateS: number;
  hasUnknownDurations: boolean;
}

/** Pure helper behind the player bar's "elapsed / total" clock. Uses real
 * chunk durations where available, falls back to WPM estimate for unknown
 * chunks. Computes wall-clock times by dividing by speed.
 *
 * If durations are provided, they're assumed to be at base speed (1.0x).
 * When fewer than 20 chunks have known durations, falls back to 155 WPM for
 * unknown chunks; otherwise uses the average known-chunk duration to infer
 * an appropriate pace for unknown chunks.
 *
 * `offsetS` (M10.3): BASE-SPEED/media-time seconds into the current chunk
 * -- the same units as `durations[]`, NOT already-wall-clock. This changed
 * with the cutover to `MediaElementEngine`: `currentTime` (what
 * `useAudioStore().positionOffsetS`, this function's real caller, is fed
 * from) advances in *media* time, unscaled by `element.playbackRate` --
 * see that file's module docstring. Pre-M10.3 the same field held
 * already-client-stretched (wall-clock) seconds, because `Prefetcher` used
 * to re-stretch each buffer to the real target rate before decode. So the
 * offset is summed into the base-speed elapsed total BEFORE dividing by
 * speed, and clamped against the current chunk's own BASE duration, not a
 * wall-clock one.
 *
 * Returns `hasUnknownDurations: true` if any chunk in the range [0, chunkIndex)
 * is unknown, or if there are chunks after the current one that are still
 * unknown — this signals the UI to show an "≈" indicator. */
/** Base-speed seconds `computeClock` assumes for a chunk with no known
 * duration: the average known duration once 20+ are known, else the 155 WPM
 * share of the whole document. Exported so per-chapter lengths (chapters
 * menu) use the identical estimate. */
export function unknownChunkEstimateS(
  totalWords: number,
  chunkCount: number,
  durations?: (number | null)[],
): number {
  const wpmTotalS = totalWords > 0 ? (totalWords / WORDS_PER_MINUTE) * 60 : 0;
  const perChunkWpm = chunkCount > 0 ? wpmTotalS / chunkCount : 0;
  if (!durations || durations.length === 0) return perChunkWpm;
  let knownCount = 0;
  let knownSum = 0;
  for (const d of durations) {
    if (d !== null) {
      knownCount++;
      knownSum += d;
    }
  }
  return knownCount >= 20 ? knownSum / knownCount : perChunkWpm;
}

export function computeClock(
  totalWords: number,
  speed: number,
  chunkIndex: number,
  chunkCount: number,
  offsetS: number = 0,
  durations?: (number | null)[],
): ClockEstimate {
  const effectiveSpeed = speed > 0 ? speed : 1;

  // Compute the WPM-based fallback estimate (for the entire doc at base speed)
  const wpmTotalS = totalWords > 0 ? (totalWords / WORDS_PER_MINUTE) * 60 : 0;

  // Determine if we should use real durations
  if (!durations || durations.length === 0 || chunkCount <= 0) {
    // No duration data at all, or invalid chunk count — pure WPM estimate
    const totalAtSpeed = wpmTotalS / effectiveSpeed;
    if (chunkCount <= 0 || chunkIndex < 0) {
      return {
        elapsedEstimateS: 0,
        totalEstimateS: totalAtSpeed,
        hasUnknownDurations: true,
      };
    }
    // Estimate per chunk at base speed. `offsetS` is base-speed too (M10.3)
    // -- sum it with the base-speed elapsed prefix, THEN divide by speed.
    const perChunkBase = wpmTotalS / chunkCount;
    const clampedOffsetBase = Math.min(Math.max(offsetS, 0), perChunkBase);
    const elapsedAtSpeed = (perChunkBase * chunkIndex + clampedOffsetBase) / effectiveSpeed;
    return {
      elapsedEstimateS: Math.min(elapsedAtSpeed, totalAtSpeed),
      totalEstimateS: totalAtSpeed,
      hasUnknownDurations: true,
    };
  }

  // Count known durations
  const knownCount = durations.filter((d) => d !== null).length;

  // Compute the sum of known durations (at base speed 1.0x)
  let knownSum = 0;
  for (const d of durations) {
    if (d !== null) knownSum += d;
  }

  // Estimate the average pace for unknown chunks
  const unknownEstS = unknownChunkEstimateS(totalWords, chunkCount, durations);

  // Compute total duration: sum of known + estimate for unknown (all at base speed)
  const unknownCount = durations.length - knownCount;
  const totalAtBaseSpeed = knownSum + unknownCount * unknownEstS;
  const totalAtSpeed = totalAtBaseSpeed / effectiveSpeed;

  // Nothing playing yet (the book is just opening): no elapsed time. Below,
  // `durations[-1]` would be `undefined` and make the elapsed time NaN.
  if (chunkIndex < 0) {
    return {
      elapsedEstimateS: 0,
      totalEstimateS: totalAtSpeed,
      hasUnknownDurations: durations.some((d) => d === null),
    };
  }

  // Compute elapsed: sum known chunks before current + estimate for unknown + current chunk offset
  let elapsedAtBaseSpeed = 0;

  // Sum known chunks strictly before current
  for (let i = 0; i < chunkIndex && i < durations.length; i++) {
    const dur = durations[i];
    if (dur !== null) {
      elapsedAtBaseSpeed += dur;
    } else {
      elapsedAtBaseSpeed += unknownEstS;
    }
  }

  // Add offset within current chunk. `offsetS` is base-speed (media-time)
  // seconds (M10.3), the same units as `durations[]` -- clamp it to the
  // current chunk's own BASE duration and sum it into the base-speed
  // elapsed total before dividing by speed (see this function's docstring).
  let currentChunkDurationS = unknownEstS;
  if (chunkIndex < durations.length && durations[chunkIndex] !== null) {
    currentChunkDurationS = durations[chunkIndex];
  }
  const clampedOffsetBase = Math.min(Math.max(offsetS, 0), currentChunkDurationS);
  const elapsedAtSpeed = Math.min((elapsedAtBaseSpeed + clampedOffsetBase) / effectiveSpeed, totalAtSpeed);

  // Check if there are unknown durations in the relevant range
  const hasUnknownBefore = durations.slice(0, chunkIndex).some((d) => d === null);
  const hasUnknownAfter = durations.slice(chunkIndex + 1).some((d) => d === null);
  const hasUnknownCurrent = chunkIndex < durations.length && durations[chunkIndex] === null;

  return {
    elapsedEstimateS: elapsedAtSpeed,
    totalEstimateS: totalAtSpeed,
    hasUnknownDurations: hasUnknownBefore || hasUnknownCurrent || hasUnknownAfter,
  };
}
