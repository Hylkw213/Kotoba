/** "Words": the saved words with the sentence they were found in, per
 * language: hear it, change its status or note, go back to its place in the
 * book, take it off the list, export the lot to Anki. */

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import * as api from "../api/learning";
import type { SavedWord } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { normalizeForSearch } from "../lib/bookSearch";
import { languageName } from "../lib/language";
import { errorMessage, useAsyncAction } from "../lib/useAsyncAction";
import { useVoicePreview } from "../lib/useVoicePreview";
import { useReaderStore } from "../store/reader";
import {
  Button,
  Chip,
  EmptyState,
  ErrorText,
  Hint,
  IconButton,
  Modal,
  SearchField,
  SegmentedControl,
  Switch,
  TextArea,
  TextButton,
} from "../ui";
import { IconEdit, IconNavTrash, IconSpeaker } from "../ui/icons";
import { Toast, type ToastMessage } from "./Toast";
import "../learning.css";

const LETTER = /[\p{L}\p{M}\p{N}]/u;

/** Where the word is in the sentence: by itself ("la", not in "Hola"), else
 * anywhere, as in Chinese and Japanese. -1: not there. */
function placeOf(surface: string, sentence: string): number {
  for (let at = sentence.indexOf(surface); at >= 0; at = sentence.indexOf(surface, at + 1)) {
    if (!LETTER.test(sentence[at - 1] ?? "") && !LETTER.test(sentence[at + surface.length] ?? "")) return at;
  }
  return sentence.indexOf(surface);
}

/** The sentence with the word marked in it. */
export function MarkedSentence({ word }: { word: SavedWord }) {
  const { sentence, surface } = word;
  const at = sentence && surface ? placeOf(surface, sentence) : -1;
  if (!sentence) return null;
  if (at < 0 || !surface) return <>{sentence}</>;
  return (
    <>
      {sentence.slice(0, at)}
      <strong>{surface}</strong>
      {sentence.slice(at + surface.length)}
    </>
  );
}

export function filterWords(words: SavedWord[], language: string | null, query: string): SavedWord[] {
  const q = normalizeForSearch(query.trim());
  return words.filter(
    (w) =>
      (!language || w.language === language) &&
      (!q || [w.lemma, w.surface, w.reading, w.definition, w.note, w.sentence, w.document_title].some((t) => t && normalizeForSearch(t).includes(q))),
  );
}

function ExportDialog({ language, count, onClose }: { language: string; count: number; onClose: () => void }) {
  const [kind, setKind] = useState<"apkg" | "csv">("apkg");
  const [audio, setAudio] = useState(true);
  const make = useAsyncAction();
  // Closing the dialog stops it: no file an unexpected minute later.
  const stop = useRef<AbortController | null>(null);
  useEffect(() => () => stop.current?.abort(), []);
  const name = languageName(language);
  return (
    <Modal title={`Export ${name} words`} className="match-dialog" onClose={onClose}>
      <div className="edition-body">
        <SegmentedControl
          fill
          label="Format"
          value={kind}
          options={[["apkg", "Anki deck"], ["csv", "CSV file"]]}
          onChange={setKind}
        />
        {kind === "apkg" ? (
          <>
            <Hint>
              Open the file in Anki. Each word becomes a card with its sentence, meaning and translation. Export again later: words you
              already have keep their review history.
            </Hint>
            <div className="reading-settings-row">
              <label className="reading-settings-label" htmlFor="words-export-audio">
                With the sentence read out loud
              </label>
              <Switch id="words-export-audio" checked={audio} onChange={setAudio} />
            </div>
          </>
        ) : (
          <Hint>One word per row, for a spreadsheet or another flashcard app.</Hint>
        )}
        {make.pending && kind === "apkg" && audio && <Hint role="status">Reading the sentences out loud. With many words this takes a while.</Hint>}
        {make.error && <ErrorText>{make.error}</ErrorText>}
        <div className="edition-actions">
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            disabled={make.pending}
            onClick={() =>
              void make
                .run(async () => {
                  const { signal } = (stop.current = new AbortController());
                  const res = await fetch(api.exportUrl(kind, language, name, audio), { signal });
                  if (!res.ok) throw new Error(((await res.json().catch(() => null)) as { detail?: string } | null)?.detail ?? res.statusText);
                  const file = await res.blob();
                  if (signal.aborted) return;
                  const url = URL.createObjectURL(file);
                  const a = document.createElement("a");
                  a.href = url;
                  a.download = `kotoba-words-${language}.${kind}`;
                  a.click();
                  setTimeout(() => URL.revokeObjectURL(url), 60_000);
                })
                .then((ok) => ok && onClose())
            }
          >
            {make.pending ? "Making the file…" : `Export ${count} ${count === 1 ? "word" : "words"}`}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

function NoteEditor({ word, onDone }: { word: SavedWord; onDone: () => void }) {
  const [definition, setDefinition] = useState(word.definition ?? "");
  const [note, setNote] = useState(word.note ?? "");
  const save = useAsyncAction();
  return (
    <Modal
      title={word.lemma}
      className="match-dialog"
      onClose={onDone}
      onSubmit={() =>
        void save
          .run(async () => void (await api.putWord(word.language, word.lemma, { definition: definition.trim() || null, note: note.trim() || null })))
          .then((ok) => ok && onDone())
      }
    >
      <div className="edition-body">
        <label className="settings-label" htmlFor="word-definition">
          Meaning
        </label>
        <TextArea id="word-definition" rows={3} value={definition} onChange={(e) => setDefinition(e.target.value)} />
        <label className="settings-label" htmlFor="word-note">
          Note
        </label>
        <TextArea id="word-note" rows={3} value={note} onChange={(e) => setNote(e.target.value)} />
        {save.error && <ErrorText>{save.error}</ErrorText>}
        <div className="edition-actions">
          <Button onClick={onDone}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={save.pending}>
            Save
          </Button>
        </div>
      </div>
    </Modal>
  );
}

/** Rows shown at first, and more at a time while scrolling: thousands of words
 * at once make every key typed in the search wait. */
const PAGE = 100;

function MoreRows({ onMore }: { onMore: () => void }) {
  const ref = useRef<HTMLLIElement>(null);
  const more = useRef(onMore);
  more.current = onMore;
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const seen = new IntersectionObserver((e) => e.some((x) => x.isIntersecting) && more.current(), { rootMargin: "1200px" });
    seen.observe(ref.current!);
    return () => seen.disconnect();
  }, []);
  return (
    <li ref={ref} className="words-more">
      <TextButton onClick={onMore}>Show more</TextButton>
    </li>
  );
}

export function WordsTab({ header, onOpenBook }: { header: (tools: ReactNode) => ReactNode; onOpenBook: (docId: string, sentenceId?: string | null) => void }) {
  const [words, setWords] = useState<SavedWord[] | null>(null);
  // Not the ones in the trash.
  const documents = useReaderStore((s) => s.documents);
  const books = new Set(documents.map((d) => d.id));
  const [failed, setFailed] = useState<string | null>(null);
  const [language, setLanguage] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [exporting, setExporting] = useState(false);
  const [editing, setEditing] = useState<SavedWord | null>(null);
  const action = useAsyncAction();
  const preview = useVoicePreview();
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const closeToast = useCallback(() => setToast(null), []);

  const load = useCallback(() => {
    api.listSavedWords().then(
      (list) => {
        setWords(list);
        // Newest first: the language learned with last.
        setLanguage((l) => l ?? list[0]?.language ?? null);
        setFailed(null);
      },
      (e) => setFailed(errorMessage(e)),
    );
  }, []);
  useEffect(() => {
    load();
    const sub = subscribeToEvents(globalEventsUrl(), { "words.changed": load });
    return () => sub.close();
  }, [load]);

  const languages = [...new Set((words ?? []).map((w) => w.language))].sort((a, b) => languageName(a).localeCompare(languageName(b)));
  const current = languages.includes(language ?? "") ? language! : (languages[0] ?? null);
  const inLanguage = filterWords(words ?? [], current, "");
  const found = filterWords(words ?? [], null, query);
  const shown = filterWords(found, current, "");
  const [rows, setRows] = useState(PAGE);
  useEffect(() => setRows(PAGE), [current, query]);
  const change = (fn: () => Promise<unknown>) =>
    void action.run(async () => {
      await fn();
      load();
    });

  const remove = (w: SavedWord) =>
    change(async () => {
      await api.putWord(w.language, w.lemma, { saved: false });
      setToast({
        text: `“${w.lemma}” is off the list`,
        action: { label: "Undo", onClick: () => change(() => api.putWord(w.language, w.lemma, { saved: true })) },
      });
    });

  return (
    <>
      {header(
        <>
          {inLanguage.length > 0 && <Button onClick={() => setExporting(true)}>Export…</Button>}
          <SearchField className="library-tab-search" value={query} onChange={setQuery} label="Search words" />
        </>,
      )}
      <div className="library-panel words-panel">
        {languages.length > 1 && (
          <div className="words-languages" role="tablist" aria-label="Language">
            {languages.map((l) => (
              <Chip key={l} role="tab" selected={l === current} count={found.filter((w) => w.language === l).length} onClick={() => setLanguage(l)}>
                {languageName(l)}
              </Chip>
            ))}
          </div>
        )}
        {failed && <ErrorText>{failed}</ErrorText>}
        {action.error && <ErrorText>{action.error}</ErrorText>}
        {preview.failed && <ErrorText>No voice here could read this.</ErrorText>}
        {words === null && !failed && <EmptyState role="status">Loading…</EmptyState>}
        {words?.length === 0 && (
          <EmptyState title="No saved words yet">
            Open a book in a language you are learning, click a word in the text and choose Save.
          </EmptyState>
        )}
        {inLanguage.length > 0 && shown.length === 0 && <EmptyState>{languages.length > 1 ? `No ${languageName(current!)} word found.` : "No word found."}</EmptyState>}
        <ul className="words-list">
          {shown.slice(0, rows).map((w) => (
            <li key={`${w.language}/${w.lemma}`} className="words-row">
              <div className="words-row-word">
                <span className="words-lemma" lang={w.language}>
                  {w.lemma}
                </span>
                {w.reading && <Hint as="span">{w.reading}</Hint>}
              </div>
              <div className="words-row-text">
                {w.definition && <p className="words-definition">{w.definition}</p>}
                {w.sentence && (
                  <p className="words-sentence" lang={w.language}>
                    <MarkedSentence word={w} />
                  </p>
                )}
                {w.reference && <p className="words-reference">{w.reference}</p>}
                {w.note && <p className="words-note">{w.note}</p>}
                {w.document_title && (
                  <Hint>
                    {w.document_id && books.has(w.document_id) ? (
                      <TextButton muted onClick={() => onOpenBook(w.document_id!, w.sentence_id)}>
                        {w.document_title}
                      </TextButton>
                    ) : (
                      w.document_title
                    )}
                  </Hint>
                )}
              </div>
              <div className="words-row-actions">
                <SegmentedControl
                  size="sm"
                  label={`How well you know ${w.lemma}`}
                  value={w.status}
                  options={[["learning", "Learning"], ["known", "Known"]]}
                  onChange={(status) => change(() => api.putWord(w.language, w.lemma, { status }))}
                />
                <IconButton
                  size="sm"
                  label={`Hear ${w.sentence ? "the sentence" : w.lemma}`}
                  title="Hear the sentence"
                  aria-pressed={preview.playing === w.lemma}
                  onClick={() => preview.toggle(w.lemma, [api.sayUrl(w.language, w.sentence ?? w.lemma, w.document_id)])}
                >
                  <IconSpeaker />
                </IconButton>
                <IconButton size="sm" label={`Edit ${w.lemma}`} title="Edit meaning and note" onClick={() => setEditing(w)}>
                  <IconEdit />
                </IconButton>
                <IconButton
                  size="sm"
                  label={`Remove ${w.lemma} from the list`}
                  title="Remove from the list"
                  onClick={() => remove(w)}
                >
                  <IconNavTrash />
                </IconButton>
              </div>
            </li>
          ))}
          {rows < shown.length && <MoreRows key={rows} onMore={() => setRows((n) => n + PAGE)} />}
        </ul>
      </div>
      <Toast toast={toast} onClose={closeToast} />
      {exporting && current && <ExportDialog language={current} count={inLanguage.length} onClose={() => setExporting(false)} />}
      {editing && (
        <NoteEditor
          word={editing}
          onDone={() => {
            setEditing(null);
            load();
          }}
        />
      )}
    </>
  );
}
