/** Which PDFs are read as pages instead of text, and how far zoomed in.
 * Kept in this browser, like the listen mode (`listenMode.ts`). */

import { clampZoom } from "./pageLayout";

export type PdfView = "text" | "pages";

const BOOKS_KEY = "reader.pagesViewBooks";
const ZOOM_KEY = "reader.pagesZoom";
/** Newest first; enough for anyone, and the list can't grow forever. */
const MAX_BOOKS = 500;

function books(): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(BOOKS_KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

export function loadPdfView(docId: string): PdfView {
  return books().includes(docId) ? "pages" : "text";
}

export function storePdfView(docId: string, view: PdfView): void {
  const others = books().filter((id) => id !== docId);
  try {
    localStorage.setItem(BOOKS_KEY, JSON.stringify((view === "pages" ? [docId, ...others] : others).slice(0, MAX_BOOKS)));
  } catch {
    // Blocked storage: the choice just won't survive a reload.
  }
}

export function loadPagesZoom(): number {
  try {
    const v = Number(localStorage.getItem(ZOOM_KEY));
    return v > 0 ? clampZoom(v) : 1;
  } catch {
    return 1;
  }
}

export function storePagesZoom(zoom: number): void {
  try {
    localStorage.setItem(ZOOM_KEY, String(zoom));
  } catch {
    // as above
  }
}
