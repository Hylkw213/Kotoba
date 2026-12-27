/** Language learning (#325): the api calls and their answers, by hand -- the
 * routes in `apps/api/app/routers/learning.py` have no response model. */
import { JSON_HEADERS, request } from "./client";

/** What stands next to a book: another edition, or a machine translation. */
export interface ReferenceState {
  document_id: string;
  kind: "edition" | "translation";
  reference_document_id: string | null;
  reference_title: string | null;
  language: string;
  status: "waiting" | "running" | "ready" | "failed";
  stage: "downloading" | "matching" | "translating" | null;
  pct: number | null;
  /** While it is translating: sentences done, of how many, and the seconds
   * left (null until a few are done). */
  done: number | null;
  total: number | null;
  eta_s: number | null;
  error: string | null;
  /** Share of the book's sentences that have a match, 0 to 1. */
  covered: number | null;
}

/** [learning sentence ids, reference sentence ids, reference text, score (null: by hand)].
 * Without reference sentences: a machine translation, or (no text) nothing. */
export type Match = [string[], string[], string, number | null];

export interface ReferenceText {
  kind: "edition" | "translation";
  language: string;
  reference_document_id: string | null;
  chapters: Record<string, { refs: string[]; manual: boolean; covered: number }>;
  matches: Match[];
}

export interface ReferenceChangedEvent {
  doc_id: string;
  reference: ReferenceState | null;
  text_changed: boolean;
}

export type WordStatus = "learning" | "known";

/** The level of a Japanese word (JLPT, N5 is the easiest), or that it is a name. */
export type WordLevel = "N5" | "N4" | "N3" | "N2" | "N1";
export type WordMark = WordLevel | "name";

/** [start, end, index into `lemmas`, reading, mark]; offsets into the sentence. */
export type WordToken = [start: number, end: number, lemma: number, reading: string | null, mark?: WordMark];

export interface ChapterWords {
  language: string;
  lemmas: string[];
  sentences: Record<string, WordToken[]>;
}

export interface SavedWord {
  language: string;
  lemma: string;
  status: WordStatus;
  saved: boolean;
  surface: string | null;
  reading: string | null;
  definition: string | null;
  note: string | null;
  document_id: string | null;
  document_title: string | null;
  sentence_id: string | null;
  sentence: string | null;
  reference: string | null;
  created_at: string;
  updated_at: string;
}

export type WordUpdate = Partial<
  Pick<
    SavedWord,
    "status" | "saved" | "surface" | "reading" | "definition" | "note" | "document_id" | "sentence_id" | "sentence" | "reference"
  >
>;

export interface DictionaryEntry {
  word: string;
  reading: string | null;
  kind: string | null;
  meanings: string[];
  /** The word in a few translations: "history", "story". */
  brief: string[];
  /** Each of `meanings` in a word or two. */
  short: string[];
  // The rest only when the dictionary has it.
  /** Which form of `word` the text has: "past participle". */
  form?: string;
  /** How a Japanese word is written in kanji. */
  also?: string[];
  ipa?: string;
  gender?: string;
  /** One for each of `meanings`. */
  senses?: Sense[];
}

export interface Sense {
  notes?: string[];
  use?: "transitive" | "intransitive";
  /** A sentence with it, and its translation. */
  example?: [string, string];
}

/** A Chinese character in a word. */
export interface Character {
  char: string;
  /** Pinyin, or the Japanese readings that came from Chinese. */
  sounds: string[];
  native: string[];
  meanings: string[];
}

/** The word of a translation that says the word looked up. */
export interface SaidHere {
  before: string;
  word: string;
  after: string;
  /** The dictionary agrees. */
  sure: boolean;
  /** Which of the meanings that were sent it is. */
  meaning: number | null;
}

/** The dictionary that explains a language's words, there or not. */
export interface DictionaryChoice {
  language: string;
  installed: boolean;
  /** A small one for now: the full one's site didn't answer. */
  partial?: boolean;
  name: string | null;
  size_mb: number | null;
}

export interface Lookup {
  language: string;
  word: string;
  lemma: string;
  mark: WordMark | null;
  /** Which form it is: "polite, past" (Japanese). */
  form: string | null;
  characters: Character[];
  entries: DictionaryEntry[];
  /** What an unknown Chinese or Japanese word is made of. */
  parts: DictionaryEntry[];
  /** Sayings and longer words it is part of in this sentence. */
  phrases: DictionaryEntry[];
  saved: SavedWord | null;
  dictionary: DictionaryChoice | null;
  /** The language the user reads first, when there is no dictionary in it. */
  wanted_language: string | null;
  /** That language's dictionary is here, but hasn't got the word. */
  wanted_installed: boolean;
}

export interface LearningModel {
  id: string;
  name: string;
  description: string;
  license: string;
  size_mb: number;
  downloaded: boolean;
  progress: number | null;
  error: string | null;
}

export interface DictionaryState {
  learning: string;
  reading: string;
  name: string;
  license: string;
  installed: boolean;
  partial?: boolean;
  size_mb: number | null;
  progress: number | null;
  error: string | null;
}

export interface LearningAssetsEvent {
  models?: LearningModel[];
  dictionaries?: DictionaryState[];
}

export interface BookWords {
  known: number;
  learning: number;
  words: number;
  different: number;
  different_known: number;
}

const json = (method: string, body: unknown): RequestInit => ({ method, headers: JSON_HEADERS, body: JSON.stringify(body) });
const wordPath = (language: string, lemma: string) => `/api/words/${language}/${encodeURIComponent(lemma)}`;

export const listReferences = () => request<ReferenceState[]>("/api/learning/references");
export const getReference = (docId: string) => request<ReferenceState | null>(`/api/docs/${docId}/reference`);
export const setReference = (docId: string, body: { reference_document_id: string } | { translate_to: string }) =>
  request<ReferenceState>(`/api/docs/${docId}/reference`, json("PUT", body));
export const removeReference = (docId: string) => request<void>(`/api/docs/${docId}/reference`, { method: "DELETE" });
export const retryReference = (docId: string) =>
  request<ReferenceState>(`/api/docs/${docId}/reference/retry`, { method: "POST" });
/** Has the machine translate what the other edition doesn't have. */
export const translateGaps = (docId: string) => request<ReferenceState>(`/api/docs/${docId}/reference/gaps`, { method: "POST" });
export const getReferenceText = (docId: string) => request<ReferenceText>(`/api/docs/${docId}/reference/text`);
export const setReferenceChapters = (docId: string, chapters: Record<string, string[] | null>) =>
  request<ReferenceState>(`/api/docs/${docId}/reference/chapters`, json("PUT", { chapters }));
export const fixMatch = (docId: string, sentenceIds: string[], referenceIds: string[]) =>
  request<void>(
    `/api/docs/${docId}/reference/fixes`,
    json("POST", { sentence_ids: sentenceIds, reference_sentence_ids: referenceIds }),
  );

export const getChapterWords = (docId: string, chapterId: string) =>
  request<ChapterWords>(`/api/docs/${docId}/words?chapter=${encodeURIComponent(chapterId)}`);
export const getWordStatus = (language: string) =>
  request<Record<string, WordStatus>>(`/api/words/status?language=${language}`);
/** `place`: how the word is read there and what stands around it, for
 * Chinese and Japanese. */
export const lookUp = (language: string, word: string, lemma: string, place: { reading?: string; before?: string; after?: string } = {}) =>
  request<Lookup>(`/api/words/lookup?${new URLSearchParams({ language, word, lemma, ...place })}`);
export const findInTranslation = (body: {
  before: string;
  word: string;
  after: string;
  language: string;
  translation: string;
  translation_language: string;
  meanings: string[];
  meanings_language: string;
}) => request<SaidHere | null>("/api/words/in-sentence", json("POST", body));
/** For each sentence its words that the translation has: [start of the word,
 * start and end in the translation, 1 sure or 0 likely]. */
export type WordMatches = [number, number, number, 0 | 1][][];
export const matchWords = (body: { sentences: string[]; language: string; translation: string; translation_language: string }) =>
  request<WordMatches>("/api/words/matches", json("POST", body));
export const listSavedWords = () => request<SavedWord[]>("/api/words?saved=true");
export const putWord = (language: string, lemma: string, body: WordUpdate) =>
  request<SavedWord>(wordPath(language, lemma), json("PUT", body));
export const deleteWord = (language: string, lemma: string) =>
  request<void>(wordPath(language, lemma), { method: "DELETE" });
export const markKnown = (language: string, lemmas: string[]) =>
  request<{ marked: number }>("/api/words/known", json("POST", { language, lemmas }));
export const setWordSplit = (language: string, parts: string[]) =>
  request<void>("/api/word-splits", json("PUT", { language, parts }));
export const getBookWords = () => request<Record<string, BookWords>>("/api/learning/books");

/** The longest text the api reads out (`/learning/say`). */
export const MOST_SAID = 2000;

export function sayUrl(language: string, text: string, docId?: string | null): string {
  return `/api/learning/say?${new URLSearchParams({ language, text, ...(docId ? { doc_id: docId } : {}) })}`;
}

export function exportUrl(kind: "apkg" | "csv", language: string, name: string, audio: boolean): string {
  return `/api/words/export/${kind}?${new URLSearchParams({ language, language_name: name, audio: String(audio) })}`;
}

export const listLearningModels = () => request<LearningModel[]>("/api/learning/models");
export const downloadLearningModel = (id: string) => request<LearningModel[]>(`/api/learning/models/${id}`, { method: "PUT" });
export const removeLearningModel = (id: string) => request<LearningModel[]>(`/api/learning/models/${id}`, { method: "DELETE" });
export const listDictionaries = () => request<DictionaryState[]>("/api/learning/dictionaries");
export const dictionaryFor = (learning: string) => request<DictionaryChoice | null>(`/api/learning/dictionaries/${learning}`);
export const installDictionary = (learning: string, reading: string) =>
  request<DictionaryState[]>(`/api/learning/dictionaries/${learning}/${reading}`, { method: "PUT" });
export const removeDictionary = (learning: string, reading: string) =>
  request<DictionaryState[]>(`/api/learning/dictionaries/${learning}/${reading}`, { method: "DELETE" });
