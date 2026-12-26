/** How much of each book that is learned with is known words, for the
 * library cards. */
import { useEffect, useState } from "react";
import { getBookWords, type BookWords } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useReaderStore } from "../store/reader";

const NONE: Record<string, BookWords> = {};

export const knownText = (w: BookWords) => `${Math.floor(w.known * 100)}% of words known`;

export function useBookWords(): Record<string, BookWords> {
  const books = useReaderStore((s) => s.documents.filter((d) => d.learning && d.status === "ready").map((d) => d.id).join());
  const [words, setWords] = useState(NONE);
  useEffect(() => {
    if (!books) {
      setWords(NONE);
      return;
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = () => void getBookWords().then(setWords, () => {});
    load();
    const sub = subscribeToEvents(globalEventsUrl(), {
      "words.changed": () => {
        clearTimeout(timer);
        timer = setTimeout(load, 1000);
      },
    });
    return () => {
      clearTimeout(timer);
      sub.close();
    };
  }, [books]);
  return words;
}
