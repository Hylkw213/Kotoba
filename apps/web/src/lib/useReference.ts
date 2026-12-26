import { useEffect, useState } from "react";
import { getReference, type ReferenceChangedEvent, type ReferenceState } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";

/** What stands beside a book, kept up to date; undefined while asking. */
export function useReference(docId: string) {
  const [reference, setReference] = useState<ReferenceState | null | undefined>(undefined);
  useEffect(() => {
    let live = true;
    let heard = false;
    const answer = (r: ReferenceState | null) => {
      // What an event said meanwhile is newer.
      if (live && !heard) setReference(r);
    };
    setReference(undefined);
    const sub = subscribeToEvents(globalEventsUrl(), {
      "reference.changed": (e: ReferenceChangedEvent) => {
        if (e.doc_id !== docId) return;
        heard = true;
        setReference(e.reference);
      },
    });
    getReference(docId).then(answer, () => answer(null));
    return () => {
      live = false;
      sub.close();
    };
  }, [docId]);
  return [reference, setReference] as const;
}
