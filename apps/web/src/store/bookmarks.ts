/** Bookmarks and notes of the open book. Loaded by `BookmarksHost`, kept in
 * step with the phone through the global `bookmarks.changed` event. Writes go
 * straight to the api (the desktop is online by definition); the phone is the
 * offline-first side. */

import { create } from "zustand";
import * as api from "../api/client";
import type { Bookmark } from "../api/types";

/** What the note dialog is editing: an existing bookmark, or a new one that
 * is only created when the dialog is saved ("Bookmark with note…"). */
export type EditorTarget =
  | { mode: "edit"; id: string }
  | { mode: "new"; sentenceId: string; endSentenceId: string | null; quote: string };

interface BookmarksState {
  docId: string | null;
  items: Bookmark[];
  editor: EditorTarget | null;
  /** Bumped when a bookmark is added from the keyboard/button, so the player
   * bar button can flash. */
  addedNonce: number;
  load: (docId: string | null) => Promise<void>;
  add: (
    docId: string,
    body: { sentence_id: string; end_sentence_id?: string | null; offset_s?: number; note?: string | null },
  ) => Promise<Bookmark>;
  saveNote: (id: string, note: string) => Promise<void>;
  remove: (id: string) => Promise<void>;
  openEditor: (target: EditorTarget) => void;
  closeEditor: () => void;
}

function upsert(items: Bookmark[], bm: Bookmark): Bookmark[] {
  const i = items.findIndex((b) => b.id === bm.id);
  if (i < 0) return [...items, bm];
  const next = items.slice();
  next[i] = bm;
  return next;
}

export const useBookmarksStore = create<BookmarksState>((set, get) => ({
  docId: null,
  items: [],
  editor: null,
  addedNonce: 0,
  load: async (docId) => {
    if (docId !== get().docId) set({ docId, items: [], editor: null });
    if (!docId) return;
    try {
      const items = await api.listBookmarks(docId);
      if (get().docId === docId) set({ items });
    } catch {
      // Keep what we have; the next change event reloads.
    }
  },
  add: async (docId, body) => {
    const existing = get().items.find(
      (b) => b.sentence_id === body.sentence_id && (b.end_sentence_id ?? null) === (body.end_sentence_id ?? null),
    );
    if (existing && get().docId === docId) return existing;
    const bm = await api.createBookmark(docId, {
      sentence_id: body.sentence_id,
      end_sentence_id: body.end_sentence_id ?? null,
      // The api defaults this to 0 too; the generated type wants it spelled out.
      offset_s: body.offset_s ?? 0,
      note: body.note ?? null,
    });
    if (get().docId === docId) set((s) => ({ items: upsert(s.items, bm), addedNonce: s.addedNonce + 1 }));
    return bm;
  },
  saveNote: async (id, note) => {
    const bm = await api.updateBookmark(id, { note: note.trim() || null });
    set((s) => ({ items: upsert(s.items, bm) }));
  },
  remove: async (id) => {
    await api.deleteBookmark(id);
    set((s) => ({ items: s.items.filter((b) => b.id !== id) }));
  },
  openEditor: (editor) => set({ editor }),
  closeEditor: () => set({ editor: null }),
}));
