/** Whether Languages in the sidebar has a use: there is a book to learn with, or words
 * were saved before. */
import { useEffect, useState } from "react";
import { listSavedWords } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useReaderStore } from "../store/reader";

export function useHasLearning(): boolean {
  const learning = useReaderStore((s) => s.documents.some((d) => d.learning));
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (learning) return;
    const load = () => void listSavedWords().then((words) => setSaved(words.length > 0), () => {});
    load();
    const sub = subscribeToEvents(globalEventsUrl(), { "words.changed": load });
    return () => sub.close();
  }, [learning]);
  return learning || saved;
}
