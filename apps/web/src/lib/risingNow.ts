let last = 0;

/** The time, but never back by the little a clock is corrected with now and
 * then: later is always more. The limit is the api's `HELD_UP_S`. */
export function risingNow(): number {
  const now = Date.now();
  last = now > last || last - now > 90_000 ? now : last + 1;
  return last;
}
