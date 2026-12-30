import type { Collection, Document, Settings } from "../api/types";
import { useCollectionsStore } from "../store/collections";
import { useReaderStore } from "../store/reader";

/** The library as it was when Kotoba was last open, so that the window shows
 * the books at once: at a start it is there before the api answers. What the
 * api says replaces it moments later. Nothing is decided on it, and losing it
 * only means an empty page until then. */
interface LastLibrary {
  /** The build that wrote it: another one may expect other fields. */
  build: string;
  documents: Document[];
  collections: Collection[];
  settings: Settings;
}

const KEY = "library.last";
/** The file name of a build's script has its hash. */
const BUILD = import.meta.url;
const WRITE_DELAY_MS = 1000;
/** Some thousands of books; localStorage as a whole holds about 5 million. */
const MAX_CHARS = 2_000_000;

function load(): LastLibrary | null {
  try {
    const last = JSON.parse(window.localStorage.getItem(KEY) ?? "null") as LastLibrary | null;
    return last?.build === BUILD && Array.isArray(last.documents) && Array.isArray(last.collections) && last.settings ? last : null;
  } catch {
    return null;
  }
}

function save(): void {
  const { documents, settings } = useReaderStore.getState();
  if (!settings) return;
  const last: LastLibrary = { build: BUILD, documents, collections: useCollectionsStore.getState().collections, settings };
  try {
    const text = JSON.stringify(last);
    if (text.length > MAX_CHARS) window.localStorage.removeItem(KEY);
    else window.localStorage.setItem(KEY, text);
  } catch {
    // No storage: the next start shows the books when the api answers.
  }
}

/** Shows the last library and keeps it up to date from here on. Before the
 * first render. Returns a function that stops it. */
export function startLastLibrary(): () => void {
  const last = load();
  if (last) {
    useReaderStore.setState({ documents: last.documents, settings: last.settings });
    useCollectionsStore.setState({ collections: last.collections });
    // Pages only ask for the settings when there are none.
    void useReaderStore.getState().loadSettings();
  }
  let timer: ReturnType<typeof setTimeout> | undefined;
  const changed = () => {
    // Not before the api's own answer: until then this is the old one.
    if (!useReaderStore.getState().libraryLoaded || useReaderStore.getState().error) return;
    timer ??= setTimeout(() => {
      timer = undefined;
      save();
    }, WRITE_DELAY_MS);
  };
  const stops = [
    useReaderStore.subscribe((s, before) => {
      if (s.documents !== before.documents || s.settings !== before.settings || s.libraryLoaded !== before.libraryLoaded) changed();
    }),
    useCollectionsStore.subscribe(changed),
  ];
  return () => {
    clearTimeout(timer);
    for (const stop of stops) stop();
  };
}
