/** Safety net for the "Stalled -- audio is ready but playback hasn't
 * resumed" state: the engine reports `buffering`/`seeking`, yet the server
 * (and usually the client cache) already has the audio the element is
 * waiting for. Normally a chunk delivery wakes the element; but a delivery
 * can get lost between `Prefetcher` (which then believes it was handed
 * over and never re-sends it) and `MediaElementEngine` (a stale-generation
 * drop, a swallowed `appendBuffer` throw, ...). Nothing else would ever
 * re-ask, so the player would sit there forever.
 *
 * This watches the playback state and, once it has been in a waiting state
 * for `thresholdMs` while `diagnose()` says the audio is actually
 * available, calls `recover(reason)` -- the caller re-seeks to the current
 * position, which rebuilds the buffer from the decoded cache and
 * re-requests whatever is missing. Recovery is retried with exponential
 * backoff (capped at `STALL_BACKOFF_CAP_MS`, never giving up) rather than
 * hammered. Pure scheduling
 * logic: timers and the diagnosis are injected so it needs no DOM/React. */

import type { PlaybackState } from "../store/audio";

export const STALL_THRESHOLD_MS = 4000;
const STALL_BACKOFF_CAP_MS = 30_000;

export interface StallWatchdogDeps {
  /** A reason string if the audio needed to continue is available but
   * playback is not progressing; null if we are legitimately waiting (e.g.
   * the chunk is still being synthesized). */
  diagnose: () => string | null;
  recover: (reason: string) => void;
  thresholdMs?: number;
  setTimeoutImpl?: typeof setTimeout;
  clearTimeoutImpl?: typeof clearTimeout;
}

export class StallWatchdog {
  private timer: ReturnType<typeof setTimeout> | null = null;
  private attempts = 0;
  /** True while the last reported state was buffering/seeking. */
  private waiting = false;
  private readonly thresholdMs: number;
  private readonly setT: typeof setTimeout;
  private readonly clearT: typeof clearTimeout;

  constructor(private deps: StallWatchdogDeps) {
    this.thresholdMs = deps.thresholdMs ?? STALL_THRESHOLD_MS;
    this.setT = deps.setTimeoutImpl ?? setTimeout.bind(globalThis);
    this.clearT = deps.clearTimeoutImpl ?? clearTimeout.bind(globalThis);
  }

  /** Feed every playback state change. `buffering` and `seeking` both count
   * as "waiting" (a recovery itself moves buffering -> seeking, and must not
   * reset the attempt counter or restart the clock). Any other state means
   * playback is fine (or intentionally stopped): cancel and reset. */
  onState(state: PlaybackState): void {
    if (state === "buffering" || state === "seeking") {
      this.waiting = true;
      // Never give up while still waiting: a permanent stall with no further
      // recovery attempts (the old 4-attempt budget) left the player wedged
      // until the user intervened. Backoff is capped instead; the attempt
      // counter resets as soon as the state leaves buffering/seeking
      // (playback progressed) via `stop()`.
      if (this.timer === null) this.schedule();
      return;
    }
    this.stop();
  }

  stop(): void {
    this.waiting = false;
    if (this.timer !== null) this.clearT(this.timer);
    this.timer = null;
    this.attempts = 0;
  }

  private schedule(): void {
    const delay =
      this.attempts === 0 ? this.thresholdMs : Math.min(this.thresholdMs * 2 ** this.attempts, STALL_BACKOFF_CAP_MS);
    // Never leak a pending timer: `recover()` runs synchronously inside the
    // timer callback and its seek reports "seeking", which already armed a
    // timer via `onState`; overwriting it left an orphan that fired ~8 s
    // later while playback was fine and re-seeked the player (audible jump).
    if (this.timer !== null) this.clearT(this.timer);
    this.timer = this.setT(() => {
      this.timer = null;
      if (!this.waiting) return;
      const reason = this.deps.diagnose();
      if (reason === null) {
        // Legitimately waiting; look again later.
        this.schedule();
        return;
      }
      this.attempts++;
      this.deps.recover(reason);
      // If recovery didn't get playback going, check again with backoff.
      if (this.waiting) this.schedule();
    }, delay);
  }
}
