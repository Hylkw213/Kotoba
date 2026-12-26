import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/learning";
import type { DictionaryChoice } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { languageName } from "../lib/language";
import { sizeText } from "../lib/learning";
import { errorMessage } from "../lib/useAsyncAction";
import { Button, ErrorText, Hint, ProgressBar } from "../ui";

/** "There is no dictionary yet": says which one and gets it. `atOnce`:
 * without being asked, for somebody who wants to know what a word means. */
export function DictionaryOffer({ language, dictionary, onInstalled, atOnce = false }: {
  atOnce?: boolean;
  /** The language whose words it explains. */
  language: string;
  dictionary: DictionaryChoice;
  onInstalled: () => void;
}) {
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const done = useRef(onInstalled);
  done.current = onInstalled;

  const get = useCallback(() => {
    setProgress(0);
    setError(null);
    api.installDictionary(language, dictionary.language).catch((e) => {
      setProgress(null);
      setError(errorMessage(e));
    });
  }, [language, dictionary.language]);

  useEffect(() => {
    const read = (list: api.DictionaryState[] | undefined) => {
      const mine = list?.find((d) => d.learning === language && d.reading === dictionary.language);
      if (!mine) return;
      setProgress(mine.progress);
      setError(mine.error);
      if (mine.installed) done.current();
    };
    const sub = subscribeToEvents(globalEventsUrl(), { "learning.assets": (e: api.LearningAssetsEvent) => read(e.dictionaries) });
    let gone = false;
    api.listDictionaries().then(
      (list) => {
        if (gone) return;
        read(list);
        // Not again after it failed: that is for the button.
        const mine = list.find((d) => d.learning === language && d.reading === dictionary.language);
        if (atOnce && !mine?.installed && mine?.progress == null && (!mine?.error || /downloaded again/.test(mine.error))) get();
      },
      () => {},
    );
    return () => {
      gone = true;
      sub.close();
    };
  }, [language, dictionary.language, atOnce, get]);

  if (progress !== null) {
    return (
      <div>
        <Hint>Getting the {languageName(language)}–{languageName(dictionary.language)} dictionary…</Hint>
        <ProgressBar value={progress || null} label="Getting the dictionary" />
      </div>
    );
  }
  return (
    <div className="word-dictionary-offer">
      <Hint>
        {languageName(language)}–{languageName(dictionary.language)} dictionary: {dictionary.name}
        {dictionary.size_mb ? `, ${sizeText(dictionary.size_mb)}` : ""}
      </Hint>
      <Button
        size="sm"
        onClick={get}
      >
        Download
      </Button>
      {error && <ErrorText>{error}</ErrorText>}
    </div>
  );
}
