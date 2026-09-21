/** Persists the reader's "focus mode" (just the text column + player bar,
 * no library sidebar and no chapter list -- see `App.tsx`/`Reader.tsx`)
 * to `localStorage`. Same try/catch-wrapped pattern as `sidebarTab.ts`:
 * a display preference only, never worth failing the app over. */

const FOCUS_MODE_KEY = "panels.focusMode";

export function loadStoredFocusMode(): boolean {
  try {
    return window.localStorage.getItem(FOCUS_MODE_KEY) === "1";
  } catch {
    return false;
  }
}

export function storeFocusMode(on: boolean): void {
  try {
    window.localStorage.setItem(FOCUS_MODE_KEY, on ? "1" : "0");
  } catch {
    // ignore -- stays in memory for this session
  }
}
