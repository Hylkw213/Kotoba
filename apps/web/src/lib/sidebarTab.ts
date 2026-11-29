/** Persists the sidebar's selected tab ("Documents" or "Library", see
 * `App.tsx`) to `localStorage` -- same tiny try/catch-wrapped pattern as
 * `panelResize.ts`'s `loadStoredWidth`/`storeWidth`, since storage can be
 * unavailable (private browsing, disabled) and this is only a display
 * preference, never worth failing the app over.
 *
 * "trash", "stats" and "generation" are valid `SidebarTab`s but are deliberately NOT
 * persisted: both are reached from the header's overflow menu, not the tab
 * strip, so restoring either on the next load would drop you into a view
 * you didn't ask for with no visibly-selected tab to explain it.
 */

export type SidebarTab = "documents" | "library" | "downloads" | "trash" | "generation" | "stats";

const SIDEBAR_TAB_KEY = "panels.sidebarTab";

export function loadStoredSidebarTab(): SidebarTab {
  try {
    const v = window.localStorage.getItem(SIDEBAR_TAB_KEY);
    return v === "documents" || v === "library" || v === "downloads" ? v : "library";
  } catch {
    return "library";
  }
}

export function storeSidebarTab(tab: SidebarTab): void {
  if (tab === "trash" || tab === "generation" || tab === "stats") return;
  try {
    window.localStorage.setItem(SIDEBAR_TAB_KEY, tab);
  } catch {
    // ignore — tab stays in memory for this session
  }
}
