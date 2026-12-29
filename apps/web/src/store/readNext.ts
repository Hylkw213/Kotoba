/** The Read next list: the ids of the books to read next, first one first.
 * The api leaves out finished and trashed books. */

import { create } from "zustand";
import * as api from "../api/client";
import type { ReadNext } from "../api/types";
import { reordered } from "../lib/ownOrder";
import { useReaderStore } from "./reader";

interface ReadNextState {
  ids: string[];
  load: () => Promise<void>;
  /** Adds the book, or moves it, to `position`; at the end without one.
   * Like `remove`: false when it failed, which is said. */
  put: (docId: string, position?: number) => Promise<boolean>;
  remove: (docId: string) => Promise<boolean>;
  /** Shown at once, put back if saving fails. */
  reorder: (ids: string[]) => Promise<boolean>;
}

export const useReadNextStore = create<ReadNextState>((set, get) => {
  /** Only the newest answer counts: they can come in out of order. */
  let newest = 0;
  const take = async (request: Promise<ReadNext>): Promise<void> => {
    const mine = ++newest;
    const { document_ids } = await request;
    if (mine === newest) set({ ids: document_ids });
  };
  const change = async (request: Promise<ReadNext>): Promise<boolean> => {
    try {
      await take(request);
      return true;
    } catch {
      useReaderStore.getState().setNotice("Couldn't change Read next. Try again.");
      void get().load();
      return false;
    }
  };
  return {
    ids: [],
    load: () => take(api.getReadNext()).catch(() => {}), // the row just doesn't show
    put: (docId, position) => change(api.putReadNext(docId, position)),
    remove: (docId) => change(api.removeReadNext(docId)),
    reorder: (ids) => {
      set({ ids: reordered(get().ids, ids) });
      return change(api.reorderReadNext(ids));
    },
  };
});
