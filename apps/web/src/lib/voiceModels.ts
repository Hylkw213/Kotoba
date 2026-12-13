import type { VoiceModel } from "../api/types";

/** Whether this computer can run `model`. One rule for every model (the
 * api's `config.unavailable_reason`): one that can't is listed in Settings
 * with the reason, offers no voices, and its languages don't count as
 * supported (no "turn it on" hint for a book in them). */
export function isAvailable(model: VoiceModel): boolean {
  return model.state !== "unavailable";
}

/** Settings' line for a model this computer can't run. */
export function unavailableText(model: VoiceModel): string {
  if (model.unavailable === "needs_gpu") return "Needs a graphics card, so it can't run on this computer";
  return "Not available on this computer yet";
}
