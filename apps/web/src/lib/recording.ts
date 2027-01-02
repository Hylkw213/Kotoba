/** Audiobooks read by a person (`store/recordings.ts`). */
import type { Recording } from "../api/types";

/** The `engine_id` of a book that is read by one. */
export const RECORDING = "recording";

/** Kept in step with `services/recordings/files.py`. */
export const AUDIO_EXTENSIONS = [".mp3", ".m4b", ".m4a", ".mp4", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav", ".webm", ".mka", ".wma", ".aiff", ".aif"];

const byName = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** Audible's own formats: they only play with the account they were bought with. */
export function isLockedAudio(file: File): boolean {
  return /\.(aax|aaxc|aa)$/i.test(file.name);
}

export function lockedProblem(file: File): string {
  return `${file.name} is locked by Audible, so Kotoba can't read it. An audiobook without that lock (MP3, M4B, ...) works.`;
}

export function isAudioFile(file: File): boolean {
  if (isLockedAudio(file)) return false;
  const name = file.name.toLowerCase();
  return AUDIO_EXTENSIONS.some((e) => name.endsWith(e)) || file.type.startsWith("audio/");
}

/** As they are listed: "Part 2" before "Part 10". The api goes by the track
 * numbers in the files first. */
export function inOrder(files: File[]): File[] {
  return [...files].sort((a, b) => byName.compare(a.name, b.name));
}

/** What is being done with it, in a few words, or null when that is over. */
export function recordingProgress(r: Recording): string | null {
  const pct = r.pct == null ? "" : ` ${Math.round(r.pct)}%`;
  if (r.status === "waiting") return "Waiting for its turn";
  if (r.status === "listening") return r.stage === "downloading" ? `Downloading${pct}` : `Listening${pct}`;
  return r.status === "matching" ? `Almost ready${pct}` : null;
}
