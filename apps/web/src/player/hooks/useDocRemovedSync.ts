/** Follows `doc.deleted` / `doc.restored` (global topic) from every client --
 * the phone trashing a book through the desktop proxy, a second window
 * (#264). The library drops or re-adds the card (`onDocDeleted` /
 * `onDocRestored` in the reader store), and a deleted book that this window
 * is playing stops: the api has stopped preparing it, so the player would
 * otherwise play on into parts that never come. Mounted once, by
 * `PlayerProvider` (it needs the runtime to pause). */

import { useEffect } from "react";
import { globalEventsUrl, subscribeToEvents } from "../../api/sse";
import type { DocRemovedEvent } from "../../api/types";
import { goneElsewhereMessage, isOwnDelete, useReaderStore } from "../../store/reader";
import { pause } from "../playerActions";
import type { PlayerRuntime } from "../playerRuntime";

export function handleDocDeleted(rt: PlayerRuntime, docId: string): void {
  const store = useReaderStore.getState();
  const playing = rt.docId === docId;
  const title = store.documents.find((d) => d.id === docId)?.title ?? store.currentDoc?.title;
  const wasOpen = store.onDocDeleted(docId);
  if (playing) {
    pause(rt);
    // The book loaded in the player but not the open one (the reader moved
    // on while it played): `onDocDeleted` said nothing about it.
    if (!wasOpen && !isOwnDelete(docId)) useReaderStore.getState().setNotice(goneElsewhereMessage(title));
  }
  // Leave the reader if it showed the book.
  if (wasOpen && window.location.hash) window.location.hash = "";
}

export function useDocRemovedSync(rt: PlayerRuntime): void {
  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    const sub = subscribeToEvents(globalEventsUrl(), {
      "doc.deleted": (evt: DocRemovedEvent) => {
        if (evt?.doc_id) handleDocDeleted(rt, evt.doc_id);
      },
      "doc.restored": (evt: DocRemovedEvent) => {
        if (evt?.doc_id) void useReaderStore.getState().onDocRestored(evt.doc_id);
      },
    });
    return () => sub.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
