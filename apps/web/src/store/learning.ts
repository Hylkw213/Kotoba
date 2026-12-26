/** Language learning (#325): the open book's reference text and words, what
 * the reader shows of them, and the listening modes. Loaded and kept in step
 * by `useLearningBook`. */

import { create } from "zustand";
import * as api from "../api/learning";
import { ApiError } from "../api/client";
import type { ChapterWords, Match, ReferenceState, ReferenceText, WordToken } from "../api/learning";
import { chapterWordsInUnits } from "../lib/codePoints";
import { matchBySentence, type StatusMap } from "../lib/learning";
import { PACES, type Pace, type Turtle } from "../player/pacing";
import { useReaderStore } from "./reader";

const inUnits = (words: ChapterWords) => chapterWordsInUnits(words, useReaderStore.getState().text);

export type LearningLayout = "off" | "beside" | "under" | "tap";
export type PauseAfter = "off" | "2" | "5" | "length" | "wait";

/** How the user likes it, for every book. */
export interface LearningPrefs {
  layout: LearningLayout;
  /** A click on a word looks it up, instead of reading on from there. */
  lookUp: boolean;
  /** The same word lights up in the translation too. */
  matchWords: boolean;
  colours: boolean;
  readings: boolean;
  /** Japanese words underlined by how hard they are. */
  levels: boolean;
  pauseAfter: PauseAfter;
  repeat: "1" | "2" | "3" | "5";
  bilingual: boolean;
}

export const LEARNING_DEFAULTS: LearningPrefs = {
  layout: "beside",
  lookUp: true,
  matchWords: true,
  colours: false,
  readings: true,
  levels: true,
  pauseAfter: "off",
  repeat: "1",
  bilingual: false,
};

const CHOICES: Partial<Record<keyof LearningPrefs, readonly string[]>> = {
  layout: ["off", "beside", "under", "tap"],
  pauseAfter: ["off", "2", "5", "length", "wait"],
  repeat: ["1", "2", "3", "5"],
};

const KEY = "reader.learning";

export function parseLearningPrefs(raw: string | null): LearningPrefs {
  const out: Record<string, unknown> = { ...LEARNING_DEFAULTS };
  try {
    const stored = JSON.parse(raw ?? "{}") as Record<string, unknown> | null;
    for (const [key, fallback] of Object.entries(LEARNING_DEFAULTS)) {
      const v = stored?.[key];
      const choices = CHOICES[key as keyof LearningPrefs];
      if (choices ? choices.includes(v as string) : typeof v === typeof fallback) out[key] = v;
    }
  } catch {
    // Not JSON: the defaults.
  }
  return out as unknown as LearningPrefs;
}

function loadPrefs(): LearningPrefs {
  try {
    return parseLearningPrefs(window.localStorage.getItem(KEY));
  } catch {
    return LEARNING_DEFAULTS;
  }
}

const PACE_KEY = "reader.learning.pace";

/** The pace per language, the one each book's speed was last set for, and
 * what that speed was before and became: undone when it is a normal book
 * again. */
interface StoredPaces {
  languages: Record<string, Pace>;
  books: Record<string, Pace>;
  before: Record<string, { was: number; set: number }>;
}

function loadPaces(): StoredPaces {
  const out: StoredPaces = { languages: {}, books: {}, before: {} };
  try {
    const stored = JSON.parse(window.localStorage.getItem(PACE_KEY) ?? "{}") as Partial<StoredPaces> | null;
    for (const part of ["languages", "books"] as const) {
      for (const [key, pace] of Object.entries(stored?.[part] ?? {})) if (pace in PACES) out[part][key] = pace;
    }
    for (const [id, b] of Object.entries(stored?.before ?? {})) if (b?.was > 0 && b.set > 0) out.before[id] = { was: b.was, set: b.set };
  } catch {
    // Blocked storage or no JSON: normal everywhere.
  }
  return out;
}

/** The word whose popup is open. */
export interface OpenWord {
  sentenceId: string;
  token: WordToken;
  surface: string;
  lemma: string;
  chapterId: string;
  /** Where the click was, on screen. */
  at: { x: number; y: number };
  /** The book was playing: it goes on when the popup closes. */
  wasPlaying: boolean;
}

/** The part of the book that is repeated (A-B), sentence ids. */
export interface Loop {
  start: string;
  end: string;
}

interface LearningState {
  prefs: LearningPrefs;
  setPrefs: (patch: Partial<LearningPrefs>) => void;
  paces: StoredPaces;
  setPace: (language: string, pace: Pace) => void;
  /** The book gets the speed of `pace`; it had `speed`. */
  paceSet: (docId: string, pace: Pace, speed: number) => void;
  /** The book has its own speed again. */
  paceGone: (docId: string) => void;
  /** The sentence that is said again slowly (the turtle button). */
  turtle: { sentenceId: string; how: Turtle; pauseAfter: boolean } | null;
  setTurtle: (turtle: LearningState["turtle"]) => void;

  docId: string | null;
  /** The book's language while it is a book to learn with, else null: nothing of
   * this is shown then. */
  language: string | null;
  reference: ReferenceState | null;
  text: ReferenceText | null;
  matches: Map<string, Match>;
  /** Chapter id -> its words; null while loading (or not to be had). */
  words: Record<string, ChapterWords | null>;
  /** Chapters whose words could not be had the last time: a click there has
   * no word to look up. */
  wordsFailed: ReadonlySet<string>;
  statuses: StatusMap;
  /** Sentences whose translation was opened ("on tap"). */
  revealed: ReadonlySet<string>;
  loop: Loop | null;
  openWord: OpenWord | null;
  /** The book has been read aloud since it was opened. Until then a click in
   * the text starts there; from then on it looks the word up. */
  began: boolean;
  begin: () => void;
  /** The dialog that is open: choosing the edition, or correcting a match. */
  dialog: { kind: "edition"; docId: string } | { kind: "match"; sentenceIds: string[] } | null;

  /** Where the text opens instead of at the place being read: a saved word's. */
  place: { docId: string; sentenceId: string } | null;
  setPlace: (place: LearningState["place"]) => void;

  open: (docId: string | null, language: string | null) => Promise<void>;
  /** What can have changed while the reader was closed: nothing listened. */
  refresh: () => Promise<void>;
  onReferenceChanged: (e: api.ReferenceChangedEvent) => void;
  loadReferenceText: () => Promise<void>;
  loadWords: (chapterId: string) => void;
  reloadWords: () => void;
  /** Asks again for the words that could not be had. */
  retryWords: () => void;
  loadStatuses: () => Promise<void>;
  setStatus: (lemma: string, status: api.WordStatus | "new") => Promise<void>;
  toggleRevealed: (sentenceId: string) => void;
  setLoop: (loop: Loop | null) => void;
  setOpenWord: (word: OpenWord | null) => void;
  setDialog: (dialog: LearningState["dialog"]) => void;
}

/** Asked again this long after the connection failed, and each time that
 * fails too, twice as long: the server may have a lasting problem. */
const RETRY_MS = 3000;
const LONGEST_RETRY_MS = 60_000;
const failures = new Map<string, number>();
function retryIn(what: string): number {
  const before = failures.get(what) ?? 0;
  failures.set(what, before + 1);
  return Math.min(LONGEST_RETRY_MS, RETRY_MS * 2 ** before);
}
/** The server said nothing (no connection, or it is starting), so nothing
 * about the book either. */
const noAnswer = (err: unknown) => !(err instanceof ApiError) || err.status === 0 || err.status >= 500;
const without = (set: ReadonlySet<string>, id: string): ReadonlySet<string> => (set.has(id) ? new Set([...set].filter((x) => x !== id)) : set);
/** The newest request for the reference text: an older answer can come later. */
let textRequest = 0;

const EMPTY = {
  reference: null,
  text: null,
  matches: new Map<string, Match>(),
  words: {},
  wordsFailed: new Set<string>(),
  statuses: {},
  revealed: new Set<string>(),
  loop: null,
  openWord: null,
  turtle: null,
  began: false,
};

/** The pace the open book is read at. */
export const currentPace = (s: Pick<LearningState, "language" | "paces">): Pace => (s.language && s.paces.languages[s.language]) || "normal";

function savePaces(paces: StoredPaces): { paces: StoredPaces } {
  try {
    window.localStorage.setItem(PACE_KEY, JSON.stringify(paces));
  } catch {
    // Blocked storage: until the app closes.
  }
  return { paces };
}

export const useLearningStore = create<LearningState>((set, get) => ({
  paces: loadPaces(),
  // Every book of the language gets the speed again, also one where the user
  // moved it since.
  setPace: (language, pace) => set((s) => savePaces({ ...s.paces, languages: { ...s.paces.languages, [language]: pace }, books: {} })),
  paceSet: (docId, pace, speed) =>
    set((s) => savePaces({ ...s.paces, books: { ...s.paces.books, [docId]: pace }, before: { ...s.paces.before, [docId]: { was: s.paces.before[docId]?.was ?? speed, set: PACES[pace].speed } } })),
  paceGone: (docId) =>
    set((s) => {
      const without = <T,>(of: Record<string, T>) => Object.fromEntries(Object.entries(of).filter(([id]) => id !== docId));
      return savePaces({ ...s.paces, books: without(s.paces.books), before: without(s.paces.before) });
    }),
  setTurtle: (turtle) => set({ turtle }),
  prefs: loadPrefs(),
  setPrefs: (patch) => {
    const prefs = { ...get().prefs, ...patch };
    set({ prefs });
    try {
      window.localStorage.setItem(KEY, JSON.stringify(prefs));
    } catch {
      // Blocked storage: the choice just won't survive a restart.
    }
  },

  docId: null,
  language: null,
  dialog: null,
  ...EMPTY,

  open: async (docId, language) => {
    if (get().docId === docId && get().language === language) return get().refresh();
    // A dialog is about sentences of the book before.
    set((s) => ({ docId, language, ...EMPTY, dialog: s.dialog?.kind === "edition" && s.dialog.docId === docId ? s.dialog : null }));
    if (!docId || !language) return;
    void get().loadStatuses();
    try {
      const reference = await api.getReference(docId);
      if (get().docId !== docId || get().language !== language) return;
      set({ reference });
      if (reference) await get().loadReferenceText();
    } catch {
      // The next change event brings it.
    }
  },

  refresh: async () => {
    const { docId, language } = get();
    if (!docId || !language) return;
    void get().loadStatuses();
    get().reloadWords();
    try {
      const reference = await api.getReference(docId);
      if (get().docId !== docId || get().language !== language) return;
      set(reference ? { reference } : { reference, text: null, matches: EMPTY.matches });
      if (reference) await get().loadReferenceText();
    } catch {
      // What there was stays.
    }
  },

  onReferenceChanged: (e) => {
    if (e.doc_id !== get().docId || !get().language) return;
    set({ reference: e.reference });
    if (!e.reference) set({ text: null, matches: EMPTY.matches });
    else if (e.text_changed) void get().loadReferenceText();
  },

  loadReferenceText: async () => {
    const docId = get().docId;
    if (!docId) return;
    const request = ++textRequest;
    const current = () => request === textRequest && get().docId === docId && get().language !== null;
    let text: ReferenceText | null = null;
    try {
      text = await api.getReferenceText(docId);
    } catch (err) {
      // Not ready yet, or gone; else no answer came: what there was stays.
      if (noAnswer(err)) {
        setTimeout(() => current() && void get().loadReferenceText(), retryIn(docId));
        return;
      }
    }
    failures.delete(docId);
    if (current()) set({ text, matches: matchBySentence(text) });
  },

  loadWords: (chapterId) => {
    const { docId, language, words } = get();
    if (!docId || !language || chapterId in words) return;
    set({ words: { ...words, [chapterId]: null } });
    api
      .getChapterWords(docId, chapterId)
      .then(inUnits)
      .then((found) => {
        failures.delete(`${docId}/${chapterId}`);
        if (get().docId === docId && get().language === language) set((s) => ({ words: { ...s.words, [chapterId]: found }, wordsFailed: without(s.wordsFailed, chapterId) }));
      })
      .catch((err) => {
        // Asked again when the chapter comes on screen the next time.
        if (get().docId !== docId || get().language !== language) return;
        // Or in a moment, when no answer came: it is on screen now.
        if (noAnswer(err)) setTimeout(() => get().docId === docId && get().language === language && get().loadWords(chapterId), retryIn(`${docId}/${chapterId}`));
        set((s) => {
          const rest = { ...s.words };
          delete rest[chapterId];
          return { words: rest, wordsFailed: new Set([...s.wordsFailed, chapterId]) };
        });
      });
  },

  /** After a corrected word: every chapter shown so far, again. The old words
   * stay until the new ones are there. */
  reloadWords: () => {
    const { docId, language, words } = get();
    if (!docId || !language) return;
    for (const chapterId of Object.keys(words)) {
      api
        .getChapterWords(docId, chapterId)
        .then(inUnits)
        .then((found) => get().docId === docId && get().language === language && set((s) => ({ words: { ...s.words, [chapterId]: found } })))
        .catch(() => {});
    }
  },

  retryWords: () => {
    for (const chapterId of get().wordsFailed) get().loadWords(chapterId);
  },

  loadStatuses: async () => {
    const language = get().language;
    if (!language) return;
    try {
      const statuses = await api.getWordStatus(language);
      if (get().language === language) set({ statuses });
    } catch {
      // The next `words.changed` tries again.
    }
  },

  setStatus: async (lemma, status) => {
    const language = get().language;
    if (!language) return;
    // Only this word: another can change while the api answers.
    const show = (value: api.WordStatus | "new") => {
      const next = { ...get().statuses };
      if (value === "new") delete next[lemma];
      else next[lemma] = value;
      set({ statuses: next });
    };
    const before = Object.hasOwn(get().statuses, lemma) ? get().statuses[lemma] : "new";
    show(status);
    try {
      if (status === "new") await api.deleteWord(language, lemma);
      else await api.putWord(language, lemma, { status });
    } catch (err) {
      if (get().language === language) show(before);
      throw err;
    }
  },

  toggleRevealed: (id) =>
    set((s) => {
      const revealed = new Set(s.revealed);
      if (!revealed.delete(id)) revealed.add(id);
      return { revealed };
    }),
  setLoop: (loop) => set({ loop }),
  setOpenWord: (openWord) => set({ openWord }),
  begin: () => get().began || set({ began: true }),
  setDialog: (dialog) => set({ dialog }),
  place: null,
  setPlace: (place) => set({ place }),
}));
