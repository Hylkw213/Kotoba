import type { GpuMode } from "../api/types";

/** Pure `gpu_mode` label/description mapping, shared between
 * `SettingsDialog.tsx`'s GPU section (the long-form explanation + live
 * VRAM) and `PlayerBar.tsx`'s compact segmented control (a `title`
 * tooltip per pill) — one source of truth for the three modes' copy, kept
 * here (not in either component) the same way `engineAvailability.ts`
 * factors out engine-status mapping logic for reuse + easy unit testing.
 * Mirrors `apps/api/app/models.py::GpuMode`. */
export interface GpuModeOption {
  value: GpuMode;
  /** Short label -- fits a Settings-dialog radio row or a player-bar pill. */
  label: string;
  /** One-line explanation -- the Settings dialog renders it under the
   * label; the player bar uses it as each pill's `title` tooltip. */
  description: string;
}

export const GPU_MODE_OPTIONS: GpuModeOption[] = [
  {
    value: "full",
    label: "Full",
    description:
      "Uses the GPU freely — prepares the rest of whatever is playing, plus any book you chose to prepare, in the background.",
  },
  {
    value: "balanced",
    label: "Balanced",
    description:
      "Keeps about 15 minutes ready ahead of what's playing, topping up in short bursts and freeing the GPU in between.",
  },
  {
    value: "paused",
    label: "Paused",
    description:
      "No synthesis at all — the GPU is fully free for other apps. Already-cached audio still plays.",
  },
];

/** Looks up one mode's option, falling back to "balanced"'s -- the
 * default (never throws — callers get a widened `Settings.gpu_mode` from
 * the wire and shouldn't crash the bar/dialog over an unrecognized future
 * value). */
export function gpuModeOption(mode: GpuMode): GpuModeOption {
  return GPU_MODE_OPTIONS.find((o) => o.value === mode) ?? GPU_MODE_OPTIONS[1];
}
