/** Skip back / forward button intervals (global settings `skip_back_s` /
 * `skip_forward_s`; the api only accepts these values). */

import type { Settings } from "../api/types";

export const SKIP_INTERVAL_OPTIONS = [10, 15, 30, 45, 60] as const;
export const DEFAULT_SKIP_BACK_S = 15;
export const DEFAULT_SKIP_FORWARD_S = 30;

function valid(v: number | undefined, fallback: number): number {
  return (SKIP_INTERVAL_OPTIONS as readonly number[]).includes(v as number) ? (v as number) : fallback;
}

export function skipBackS(settings: Pick<Settings, "skip_back_s"> | null | undefined): number {
  return valid(settings?.skip_back_s, DEFAULT_SKIP_BACK_S);
}

export function skipForwardS(settings: Pick<Settings, "skip_forward_s"> | null | undefined): number {
  return valid(settings?.skip_forward_s, DEFAULT_SKIP_FORWARD_S);
}
