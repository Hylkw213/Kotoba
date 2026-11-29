/** User collections (shelves). Membership also rides on each document's
 * `collection_ids`, so every write refreshes the library list too. */

import { create } from "zustand";
import * as api from "../api/client";
import type { Collection } from "../api/types";
import { useReaderStore } from "./reader";

interface CollectionsState {
  collections: Collection[];
  load: () => Promise<void>;
  create: (name: string) => Promise<Collection>;
  rename: (id: string, name: string) => Promise<void>;
  remove: (id: string) => Promise<void>;
  reorder: (ids: string[]) => Promise<void>;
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
  setMember: async (id, docId, member) => {
    if (member) await api.addToCollection(id, docId);
    else await api.removeFromCollection(id, docId);
    await Promise.all([get().load(), refreshDocs()]);
  },
}));
