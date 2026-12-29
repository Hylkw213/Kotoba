/** User collections (shelves). Membership also rides on each document's
 * `collection_ids`, so every write refreshes the library list too. */

import { create } from "zustand";
import * as api from "../api/client";
import type { Collection } from "../api/types";
import { reordered } from "../lib/ownOrder";
import { useReaderStore } from "./reader";

interface CollectionsState {
  collections: Collection[];
  load: () => Promise<void>;
  create: (name: string) => Promise<Collection>;
  rename: (id: string, name: string) => Promise<void>;
  remove: (id: string) => Promise<void>;
  reorder: (ids: string[]) => Promise<void>;
  /** The books in a collection: shown at once, put back if saving fails. */
  reorderBooks: (id: string, docIds: string[]) => Promise<void>;
  setMember: (id: string, docId: string, member: boolean) => Promise<void>;
}

const refreshDocs = () => useReaderStore.getState().loadLibrary();

export const useCollectionsStore = create<CollectionsState>((set, get) => ({
  collections: [],
  load: async () => {
    try {
      set({ collections: await api.listCollections() });
    } catch {
      /* the chips just don't show */
    }
  },
  create: async (name) => {
    const c = await api.createCollection(name);
    await get().load();
    return c;
  },
  rename: async (id, name) => {
    await api.renameCollection(id, name);
    await get().load();
  },
  remove: async (id) => {
    await api.deleteCollection(id);
    await Promise.all([get().load(), refreshDocs()]);
  },
  reorder: async (ids) => {
    set({ collections: await api.reorderCollections(ids) });
  },
  reorderBooks: async (id, docIds) => {
    const put = (document_ids: (c: Collection) => string[]) =>
      set({ collections: get().collections.map((c) => (c.id === id ? { ...c, document_ids: document_ids(c) } : c)) });
    put((c) => reordered(c.document_ids ?? [], docIds));
    try {
      const saved = await api.reorderCollectionBooks(id, docIds);
      put(() => saved.document_ids ?? []);
    } catch {
      useReaderStore.getState().setNotice("Couldn't save the new order. Try again.");
      await get().load();
    }
  },
  setMember: async (id, docId, member) => {
    if (member) await api.addToCollection(id, docId);
    else await api.removeFromCollection(id, docId);
    await Promise.all([get().load(), refreshDocs()]);
  },
}));
