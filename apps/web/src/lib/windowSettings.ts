/** The settings this window keeps itself (localStorage), which a backup
 * should bring along. The list is also what a restore may write: a backup
 * is a file from elsewhere, so nothing else is taken from it. Each reader of
 * these keys already copes with values it doesn't understand. */
const KEYS = [
  "reader.reading",
  "reader.listenMode",
  "reader.pagesViewBooks",
  "reader.pagesZoom",
  "player.volume",
  "library.sort",
  "library.group",
  "queue.speedStat",
];

export function collectWindowSettings(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const key of KEYS) {
    try {
      const v = window.localStorage.getItem(key);
      if (v != null) out[key] = v;
    } catch {
      // storage is off: nothing to bring along
    }
  }
  return out;
}

export function applyWindowSettings(settings: Record<string, string>): void {
  for (const key of KEYS) {
    const v = settings[key];
    if (typeof v !== "string") continue;
    try {
      window.localStorage.setItem(key, v);
    } catch {
      // ignore
    }
  }
}
