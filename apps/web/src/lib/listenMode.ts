/** "Listen" (cover art, like an audiobook app's now-playing screen) vs
 * "Read & Listen" (the text with the sentence being read highlighted) --
 * a per-viewer preference, remembered across documents and reloads. */
export type ListenMode = "listen" | "read";

const LISTEN_MODE_KEY = "reader.listenMode";

export function loadListenMode(): ListenMode {
  try {
    return localStorage.getItem(LISTEN_MODE_KEY) === "listen" ? "listen" : "read";
  } catch {
    return "read";
  }
}

export function storeListenMode(mode: ListenMode): void {
  try {
    localStorage.setItem(LISTEN_MODE_KEY, mode);
  } catch {
    // Private mode / blocked storage: the choice just won't survive a reload.
  }
}
