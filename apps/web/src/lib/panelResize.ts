/**
 * Resizable panel widths for the two-column layouts: the app shell
 * (sidebar | main) and the reader (chapter-nav column | text view).
 *
 * The widths are a pure display preference, so they persist to
 * `localStorage` rather than the backend. The clamping below is what keeps
 * the layout usable on narrow viewports: the panel being resized can never
 * take more than what's left after reserving the neighbouring panel's
 * minimum width, and when the container is narrower than both minimums
 * together the floor drops (to 0) so the flex row never overflows the
 * screen.
 */

export const SIDEBAR_WIDTH_KEY = "panels.sidebarWidth";
export const CHAPTER_NAV_WIDTH_KEY = "panels.chapterNavWidth";

export interface PanelSize {
  /** Width (px) used when nothing is stored yet. */
  initial: number;
  /** The panel can't be dragged below this — except when the viewport is
   * too narrow to fit both minimums (see `clampDividerWidth`). */
  min: number;
  /** Absolute upper bound (px). */
  max: number;
  /** Minimum width (px) the neighbouring panel on the OTHER side of the
   * divider must keep. */
  minOther: number;
}

/** The app sidebar ("Documents" / "Library" column). */
export const SIDEBAR_SIZE: PanelSize = { initial: 280, min: 220, max: 480, minOther: 320 };
/** The reader's chapter-nav column. */
export const CHAPTER_NAV_SIZE: PanelSize = { initial: 220, min: 160, max: 480, minOther: 320 };

/**
 * Clamp a candidate width (`startPx` moved by `deltaPx`) for the resizable
 * panel. The cap is `min(max, containerPx - minOther)` so a drag can never
 * squeeze the neighbouring panel below `minOther`; the floor is
 * `min(min, cap)` so a container narrower than both minimums together
 * still gets a valid width (down to 0) instead of `NaN`/overflow.
 */
export function clampDividerWidth(
  startPx: number,
  deltaPx: number,
  size: PanelSize,
  containerPx: number,
): number {
  const cap = Math.max(0, Math.min(size.max, containerPx - size.minOther));
  const floor = Math.min(size.min, cap);
  return Math.min(Math.max(startPx + deltaPx, floor), cap);
}

/**
 * Read a stored panel width, falling back to `size.initial` when nothing is
 * stored, the value isn't a finite number, or `localStorage` itself is
 * unavailable (private browsing, storage disabled). Stored values are
 * clamped into `[min, max]` so a hand-edited or corrupted value can't
 * break the layout.
 */
export function loadStoredWidth(key: string, size: PanelSize): number {
  let raw: string | null;
  try {
    raw = window.localStorage.getItem(key);
  } catch {
    return size.initial;
  }
  if (raw == null) return size.initial;
  const n = Number(raw);
  if (!Number.isFinite(n)) return size.initial;
  return Math.min(Math.max(n, size.min), size.max);
}

/**
 * Persist a panel width, rounded to whole pixels. Failures are swallowed —
 * this is a display preference, and storage can be unavailable for the
 * same reasons `loadStoredWidth` falls back; the in-memory width still
 * works for this session.
 */
export function storeWidth(key: string, px: number): void {
  try {
    window.localStorage.setItem(key, String(Math.round(px)));
  } catch {
    // ignore — width stays in memory for this session
  }
}
