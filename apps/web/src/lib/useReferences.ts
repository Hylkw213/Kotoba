/** The translation of every book that has one, live, for the library cards. */
import { useEffect, useState } from "react";
import * as api from "../api/learning";
import type { ReferenceChangedEvent, ReferenceState } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";

export function useReferences(): Record<string, ReferenceState | null> {
  const [states, setStates] = useState<Record<string, ReferenceState | null>>({});
  useEffect(() => {
    api.listReferences().then(
      // What an event said meanwhile is newer.
      (list) => setStates((s) => ({ ...Object.fromEntries(list.map((r) => [r.document_id, r])), ...s })),
      () => {},
    );
    const sub = subscribeToEvents(globalEventsUrl(), {
      "reference.changed": (e: ReferenceChangedEvent) => setStates((s) => ({ ...s, [e.doc_id]: e.reference })),
    });
    return () => sub.close();
  }, []);
  return states;
}
