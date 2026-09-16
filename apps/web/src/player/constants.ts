/** Speed bounds shared by the `PlayerBar` speed `<select>` and the
 * ArrowUp/ArrowDown keyboard shortcuts (`keyboardShortcuts.ts`) — kept in
 * one place so the two can't silently drift apart. */

export const SPEED_MIN = 0.8;
export const SPEED_MAX = 3.0;
export const SPEED_STEP = 0.1;

/** Clamps to [SPEED_MIN, SPEED_MAX] and rounds to one decimal (matches the
 * quantization `api.formatSpeed`/the settings PATCH expect). */
export function clampSpeed(speed: number): number {
  const clamped = Math.min(SPEED_MAX, Math.max(SPEED_MIN, speed));
  return Math.round(clamped * 10) / 10;
}
