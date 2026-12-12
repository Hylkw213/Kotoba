/** "About how long will preparing this book take with this voice model?"
 * (ADR 0038). The book's audio length comes from its word count at the
 * 155 words a minute the player's clock uses, divided by the book's
 * speed; the model's speed (`VoiceModel.speed_x`, times faster than real
 * time) is measured on this computer once it has made some audio, a
 * first guess before that. Audio already prepared is left out. */
import type { VoiceModel } from "../api/types";

export const WORDS_PER_MINUTE = 155;

/** Seconds of audio still to make, or null without a word count. */
export function remainingAudioSeconds(
  totalWords: number | null | undefined,
  playbackSpeed = 1,
  fractionDone = 0,
): number | null {
  if (!totalWords || totalWords <= 0) return null;
  const speed = playbackSpeed > 0 ? playbackSpeed : 1;
  const left = Math.min(1, Math.max(0, 1 - fractionDone));
  return ((totalWords / WORDS_PER_MINUTE) * 60 * left) / speed;
}

/** Seconds it would take `model` to make `audioSeconds` of audio here,
 * or null when either is unknown. */
export function prepareSeconds(audioSeconds: number | null, model: Pick<VoiceModel, "speed_x">): number | null {
  if (audioSeconds == null || !model.speed_x || model.speed_x <= 0) return null;
  return audioSeconds / model.speed_x;
}

/** Rounded the way a person would say it: "about 5 min", "about 2 h",
 * "about 3 days". */
export function formatEstimate(seconds: number | null): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
  const mins = seconds / 60;
  if (mins < 1) return "under a minute";
  if (mins < 55) return `about ${Math.max(1, Math.round(mins / (mins < 10 ? 1 : 5)) * (mins < 10 ? 1 : 5))} min`;
  const hours = mins / 60;
  if (hours < 10) {
    const half = Math.round(hours * 2) / 2;
    return `about ${half % 1 === 0 ? half.toFixed(0) : half.toFixed(1)} h`;
  }
  if (hours < 36) return `about ${Math.round(hours)} h`;
  return `about ${Math.round(hours / 24)} days`;
}

/** "about 2.5× faster than listening" / "slower than listening". */
export function speedLabel(model: Pick<VoiceModel, "speed_x" | "device" | "speed_measured">): string | null {
  const x = model.speed_x;
  if (!x || x <= 0) return null;
  const where = model.device === "gpu" ? "on your graphics card" : "on your processor";
  const rounded = x >= 10 ? Math.round(x) : Math.round(x * 10) / 10;
  const how = model.speed_measured ? "" : "about ";
  if (x < 1) return `slower than listening ${where} (${rounded}×)`;
  return `${how}${rounded}× faster than listening ${where}`;
}

export function formatSize(mb: number | null | undefined): string | null {
  if (mb == null || mb <= 0) return null;
  return mb >= 1000 ? `${(mb / 1000).toFixed(1)} GB` : `${Math.round(mb)} MB`;
}
