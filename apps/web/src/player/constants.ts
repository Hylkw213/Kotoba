/** Speed bounds shared by the `PlayerBar` speed control, the settings
 * "Default speed" select and the ArrowUp/ArrowDown keyboard shortcuts
 * (`keyboardShortcuts.ts`) -- kept in one place so they can't silently drift
 * apart. Same range and step as the phone app and the api
 * (`DocumentSettingsUpdate.speed`). */

export const SPEED_MIN = 0.5;
export const SPEED_MAX = 3.5;
/** The finest step (slider, Shift+arrow, and the api's rounding). */
export const SPEED_STEP = 0.05;
/** One ArrowUp/ArrowDown press (Shift = SPEED_STEP). */
export const SPEED_KEY_STEP = 0.1;
/** Quick-pick chips next to the speed slider. */
export const SPEED_PRESETS: readonly number[] = [1.0, 1.25, 1.5, 2.0];

/** Clamps to [SPEED_MIN, SPEED_MAX] and rounds to the nearest 0.05 (matches
 * the quantization the api applies to the settings PATCH). */
export function clampSpeed(speed: number): number {
  const clamped = Math.min(SPEED_MAX, Math.max(SPEED_MIN, speed));
  return Math.round(clamped * 20) / 20;
}

/** "1.0", "1.25", "1.05": two decimals, one trailing zero dropped. */
export function formatSpeedValue(speed: number): string {
  return (Math.round(speed * 100) / 100).toFixed(2).replace(/0$/, "");
}

/** Every selectable speed, SPEED_MIN..SPEED_MAX in SPEED_STEP increments. */
export function speedSteps(): number[] {
  const out: number[] = [];
  const n = Math.round((SPEED_MAX - SPEED_MIN) / SPEED_STEP);
  for (let i = 0; i <= n; i++) out.push(Math.round((SPEED_MIN + i * SPEED_STEP) * 100) / 100);
  return out;
}
