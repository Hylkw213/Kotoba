/** Persists the sidebar's selected tab ("Documents" or "Library", see
 * `App.tsx`) to `localStorage` -- same tiny try/catch-wrapped pattern as
 * `panelResize.ts`'s `loadStoredWidth`/`storeWidth`, since storage can be
 * unavailable (private browsing, disabled) and this is only a display
 * preference, never worth failing the app over.
 *
 * "trash" is a valid `SidebarTab` but is deliberately NOT
 * persisted: it is reached from the header's overflow menu, not the tab
 * strip, so restoring it on the next load would drop you into a view
 * you didn't ask for with no visibly-selected tab to explain it.
 */

export type SidebarTab = "documents" | "library" | "queue" | "disk" | "learning" | "words" | "trash";

const SIDEBAR_TAB_KEY = "panels.sidebarTab";

export function loadStoredSidebarTab(): SidebarTab {
  try {
    const v = window.localStorage.getItem(SIDEBAR_TAB_KEY);
    if (v === "downloads") return "queue"; // the old name
    return v === "documents" || v === "library" || v === "queue" || v === "disk" || v === "learning" || v === "words" ? v : "library";
  } catch {
    return "library";
  }
}

export function storeSidebarTab(tab: SidebarTab): void {
  if (tab === "trash") return;
  try {
    window.localStorage.setItem(SIDEBAR_TAB_KEY, tab);
  } catch {
    // ignore — tab stays in memory for this session
  }
}
