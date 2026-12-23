import type { VoiceModel } from "../api/types";

/** Whether this computer can run `model`. One rule for every model (the
 * api's `config.unavailable_reason`): one that can't is listed in Settings
 * with the reason, offers no voices, and its languages don't count as
 * supported (no "download it" hint for a book in them). */
export function isAvailable(model: VoiceModel): boolean {
  return model.state !== "unavailable";
}
