/** Persists whether the app sidebar is collapsed while a document is open
 * (see `App.tsx`; independent of focus mode, which also hides the chapter
 * list). Same try/catch-wrapped pattern as `focusMode.ts`: a display
 * preference only, never worth failing the app over. */

const SIDEBAR_COLLAPSED_KEY = "panels.sidebarCollapsed";

export function loadStoredSidebarCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

export function storeSidebarCollapsed(on: boolean): void {
  try {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, on ? "1" : "0");
  } catch {
    // ignore -- stays in memory for this session
  }
}
