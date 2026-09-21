/** Persists the sidebar's selected tab ("Documents", "Library", or
 * "Trash", see `App.tsx`) to `localStorage` -- same tiny try/catch-wrapped
 * pattern as `panelResize.ts`'s `loadStoredWidth`/`storeWidth`, since
 * storage can be unavailable (private browsing, disabled) and this is
 * only a display preference, never worth failing the app over.
 */

export type SidebarTab = "documents" | "library" | "trash";

const SIDEBAR_TAB_KEY = "panels.sidebarTab";

export function loadStoredSidebarTab(): SidebarTab {
  try {
    const stored = window.localStorage.getItem(SIDEBAR_TAB_KEY);
    return stored === "library" || stored === "trash" ? stored : "documents";
  } catch {
    return "documents";
  }
}

export function storeSidebarTab(tab: SidebarTab): void {
  try {
    window.localStorage.setItem(SIDEBAR_TAB_KEY, tab);
  } catch {
    // ignore — tab stays in memory for this session
  }
}
