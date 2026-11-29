/** Sleep-timer state machine. Pure logic only (no timers, no stores) -- the
 * caller supplies the clock as epoch milliseconds and does the wiring.
 * Port of apps/mobile/lib/player/logic/sleep_timer.dart. */

export type SleepMode = "off" | "duration" | "endOfChapter";

/** Result of one tick. */
export interface SleepTick {
  /** Wall-clock ms left (null when off). */
  readonly remaining: number | null;
  /** Volume multiplier 0..1 (fades linearly over the last SLEEP_FADE_MS). */
  readonly volume: number;
  readonly expired: boolean;
}

export interface SleepTimerState {
  readonly mode: SleepMode;
  /** The originally requested duration, ms (duration mode only). */
  readonly durationMs: number | null;
  /** Epoch ms at which a duration timer expires (duration mode only). */
  readonly endsAtMs: number | null;
  /** Playback position, ms, at which the chapter ends (endOfChapter only). */
  readonly chapterEndMs: number | null;
}

/** How long the volume fades before the timer runs out. */
export const SLEEP_FADE_MS = 10_000;
/** Expire this much before the true chapter end so we do not overshoot. */
export const CHAPTER_END_SLACK_MS = 250;
/** extendOnInteraction resets a duration timer with at most this much left. */
export const EXTEND_THRESHOLD_MS = 60_000;

/** Preset timer durations, minutes. */
export const SLEEP_PRESET_MINUTES: readonly number[] = [5, 10, 15, 30, 45, 60, 90];

/** No timer. */
export const offSleepTimer = (): SleepTimerState => ({
  mode: "off",
  durationMs: null,
  endsAtMs: null,
  chapterEndMs: null,
});

/** A timer that expires `durationMs` wall-clock ms after `nowMs`. */
export const afterSleepTimer = (durationMs: number, nowMs: number): SleepTimerState => ({
  mode: "duration",
  durationMs,
  endsAtMs: nowMs + durationMs,
  chapterEndMs: null,
});

/** A timer that expires when playback reaches `chapterEndMs`. */
export const endOfChapterTimer = (chapterEndMs: number): SleepTimerState => ({
  mode: "endOfChapter",
  durationMs: null,
  endsAtMs: null,
  chapterEndMs,
});

/** Whether a timer is running. */
export const isSleepActive = (state: SleepTimerState): boolean => state.mode !== "off";

/** One tick of the state machine at `nowMs` (epoch ms) and playback position
 * `positionMs` (ms); `speed` scales the end-of-chapter countdown. */
export function tickSleepTimer(
  state: SleepTimerState,
  nowMs: number,
  positionMs: number,
  speed = 1.0,
): SleepTick {
  let remainingMs: number;
  switch (state.mode) {
    case "off":
      return { remaining: null, volume: 1.0, expired: false };
    case "duration":
      remainingMs = state.endsAtMs! - nowMs;
      break;
    case "endOfChapter": {
      const leftMs = state.chapterEndMs! - positionMs;
      remainingMs = Math.round(leftMs / (speed <= 0 ? 1 : speed));
      break;
    }
  }
  const expired =
    state.mode === "endOfChapter" ? remainingMs <= CHAPTER_END_SLACK_MS : remainingMs <= 0;
  if (expired) return { remaining: 0, volume: 0, expired: true };
  const volume = remainingMs >= SLEEP_FADE_MS ? 1.0 : remainingMs / SLEEP_FADE_MS;
  return { remaining: remainingMs, volume: Math.min(1, Math.max(0, volume)), expired: false };
}

/** After user interaction: a duration timer with 60 s or less left is reset
 * to its original duration; end-of-chapter (and off) states are returned
 * as is. */
export function extendOnInteraction(state: SleepTimerState, nowMs: number): SleepTimerState {
  if (state.mode === "duration") {
    const leftMs = state.endsAtMs! - nowMs;
    if (leftMs <= EXTEND_THRESHOLD_MS) {
      return { ...state, endsAtMs: nowMs + state.durationMs! };
    }
  }
  return state;
}
