/** Persists the desktop-only "Show text overlay on screen" preference to
 * `localStorage` (off by default). Same try/catch-wrapped pattern as
 * `focusMode.ts`, plus a tiny subscribe so the Settings toggle and
 * `player/hooks/useScreenOverlay.ts` (a different part of the tree) see
 * changes immediately without a reload. */

const SCREEN_OVERLAY_KEY = "desktop.screenOverlay";

const listeners = new Set<() => void>();

export function loadStoredScreenOverlay(): boolean {
  try {
    return window.localStorage.getItem(SCREEN_OVERLAY_KEY) === "1";
  } catch {
    return false;
  }
}

export function storeScreenOverlay(on: boolean): void {
  try {
    window.localStorage.setItem(SCREEN_OVERLAY_KEY, on ? "1" : "0");
  } catch {
    // ignore -- the in-memory notify below still applies for this session
  }
  for (const l of listeners) l();
}

/** `useSyncExternalStore`-shaped subscribe. */
export function subscribeScreenOverlay(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
