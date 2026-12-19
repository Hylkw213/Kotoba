/** When to make the first sound (see `MediaElementEngine`'s `startHoldS`).
 *
 * On a computer without a fast GPU the next part can take longer to make
 * than the first one takes to play: a heading ("Chapter One") is over in two
 * seconds, the paragraph after it takes eight to prepare. Starting the moment
 * the first part lands means one sentence and then silence. The engine makes
 * audio faster than it is listened to overall, so one wait at the start, long
 * enough for the next parts to stay ahead of the playhead, removes the gaps.
 */

/** How many parts ahead to plan for. Further ones have had the length of
 * these to get ahead. */
export const HOLD_LOOKAHEAD = 4;
/** Plan with a little less than the measured speed: parts vary. */
const SPEED_MARGIN = 0.85;
/** Handing over a finished part (encoding, the request, fetching it). */
const HANDOVER_S = 0.3;

export interface UpcomingPart {
  /** Its length in seconds at 1x, estimated if it isn't made yet. */
  audioS: number;
  /** Its audio exists already: it only has to be fetched. */
  ready: boolean;
}

/** Seconds to wait before starting, so that none of `upcoming` (the parts
 * after the buffered ones, in order) is late. `bufferedS` is the audio on
 * hand at 1x, `playbackRate` how fast it is listened to, and `speedX` how
 * many seconds of audio the engine makes per second (null: not known yet,
 * so don't wait). An engine slower than the listener can't keep up whatever
 * the head start: then only the very next part counts. */
export function startHoldS(
  bufferedS: number,
  upcoming: readonly UpcomingPart[],
  playbackRate: number,
  speedX: number | null,
): number {
  if (speedX === null || !(speedX > 0)) return 0;
  const rate = playbackRate > 0 ? playbackRate : 1;
  const speed = speedX * SPEED_MARGIN;
  const parts = speed > rate ? upcoming.slice(0, HOLD_LOOKAHEAD) : upcoming.slice(0, 1);
  let madeAtS = 0;
  let neededAtS = bufferedS / rate;
  let hold = 0;
  for (const part of parts) {
    if (!part.ready) madeAtS += part.audioS / speed + HANDOVER_S;
    hold = Math.max(hold, madeAtS - neededAtS);
    neededAtS += part.audioS / rate;
  }
  return hold;
}
