/** Keeps the translation, words and statuses of the book in the player loaded
 * and live while it is one to learn with. For the whole app: it can be playing
 * with the reader closed, and be made a normal book from the library. */
import { useEffect } from "react";
import type { ReferenceChangedEvent } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { primaryLanguage } from "./language";

export function useLearningBook(): void {
  const docId = useReaderStore((s) => s.currentDoc?.id ?? null);
  const language = useReaderStore((s) => (s.currentDoc?.learning ? primaryLanguage(s.currentDoc.language) : null));

  useEffect(() => {
    void useLearningStore.getState().open(docId, language);
  }, [docId, language]);

  useEffect(() => {
    const handlers = {
      "reference.changed": (e: ReferenceChangedEvent) => useLearningStore.getState().onReferenceChanged(e),
      "words.changed": (e: { language: string }) => {
        if (e.language === useLearningStore.getState().language) void useLearningStore.getState().loadStatuses();
      },
    };
    const sub = subscribeToEvents(globalEventsUrl(), handlers, undefined, () => void useLearningStore.getState().refresh());
    return () => sub.close();
  }, []);
}
