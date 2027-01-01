/** The player bar's elapsed/total clock math, pure (no React) so the
 * Connect reporter can compute the same numbers. Re-exported by
 * `components/PlayerBar.tsx`. */

const WORDS_PER_MINUTE = 155;

export interface ClockEstimate {
  elapsedEstimateS: number;
  totalEstimateS: number;
  hasUnknownDurations: boolean;
}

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

/** Pure helper behind the player bar's "elapsed / total" clock. Always the
 * book's own time at normal (1x) speed, like Audible and the phone app: the
 * playback speed doesn't change it. Uses real chunk durations where
 * available and `unknownChunkEstimateS` for the rest.
 *
 * `offsetS` is media-time seconds into the current chunk, the same units as
 * `durations[]`, and is clamped to that chunk's duration.
 *
 * `hasUnknownDurations` is true when any chunk's length is an estimate:
 * this signals the UI to show an "≈" indicator. */
export function computeClock(
  totalWords: number,
  chunkIndex: number,
  chunkCount: number,
  offsetS: number = 0,
  durations?: (number | null)[],
): ClockEstimate {
  // Compute the WPM-based fallback estimate (for the entire doc)
  const wpmTotalS = totalWords > 0 ? (totalWords / WORDS_PER_MINUTE) * 60 : 0;

  // Determine if we should use real durations
  if (!durations || durations.length === 0 || chunkCount <= 0) {
    // No duration data at all, or invalid chunk count — pure WPM estimate
    if (chunkCount <= 0 || chunkIndex < 0) {
      return {
        elapsedEstimateS: 0,
        totalEstimateS: wpmTotalS,
        hasUnknownDurations: true,
      };
    }
    const perChunkS = wpmTotalS / chunkCount;
    const clampedOffsetS = Math.min(Math.max(offsetS, 0), perChunkS);
    const elapsedS = perChunkS * chunkIndex + clampedOffsetS;
    return {
      elapsedEstimateS: Math.min(elapsedS, wpmTotalS),
      totalEstimateS: wpmTotalS,
      hasUnknownDurations: true,
    };
  }

  // Count known durations
  const knownCount = durations.filter((d) => d !== null).length;

  // Compute the sum of known durations
  let knownSum = 0;
  for (const d of durations) {
    if (d !== null) knownSum += d;
  }

  // Estimate the average pace for unknown chunks
  const unknownEstS = unknownChunkEstimateS(totalWords, chunkCount, durations);

  // Compute total duration: sum of known + estimate for unknown
  const unknownCount = durations.length - knownCount;
  const totalS = knownSum + unknownCount * unknownEstS;

  // Nothing playing yet (the book is just opening): no elapsed time. Below,
  // `durations[-1]` would be `undefined` and make the elapsed time NaN.
  if (chunkIndex < 0) {
    return {
      elapsedEstimateS: 0,
      totalEstimateS: totalS,
      hasUnknownDurations: durations.some((d) => d === null),
    };
  }

  // Compute elapsed: sum known chunks before current + estimate for unknown + current chunk offset
  let elapsedBeforeS = 0;

  // Sum known chunks strictly before current
  for (let i = 0; i < chunkIndex && i < durations.length; i++) {
    const dur = durations[i];
    if (dur !== null) {
      elapsedBeforeS += dur;
    } else {
      elapsedBeforeS += unknownEstS;
    }
  }

  // Add offset within current chunk, clamped to that chunk's own duration.
  let currentChunkDurationS = unknownEstS;
  if (chunkIndex < durations.length && durations[chunkIndex] !== null) {
    currentChunkDurationS = durations[chunkIndex];
  }
  const clampedOffsetS = Math.min(Math.max(offsetS, 0), currentChunkDurationS);
  const elapsedS = Math.min(elapsedBeforeS + clampedOffsetS, totalS);

  // Check if there are unknown durations in the relevant range
  const hasUnknownBefore = durations.slice(0, chunkIndex).some((d) => d === null);
  const hasUnknownAfter = durations.slice(chunkIndex + 1).some((d) => d === null);
  const hasUnknownCurrent = chunkIndex < durations.length && durations[chunkIndex] === null;

  return {
    elapsedEstimateS: elapsedS,
    totalEstimateS: totalS,
    hasUnknownDurations: hasUnknownBefore || hasUnknownCurrent || hasUnknownAfter,
  };
}
