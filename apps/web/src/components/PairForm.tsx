/** A book to learn from and what stands beside it, in two places next to each
 * other: drop both editions at once (Kotoba sorts out which is which), choose
 * them one by one, or have the translation made by machine. */

import { useEffect, useRef, useState, type ReactNode } from "react";
import * as learningApi from "../api/learning";
import type { LearningModel, ReferenceState } from "../api/learning";
import type { Document } from "../api/types";
import { editionCandidates, isRead, pairProblem, sortPair } from "../lib/learningPair";
import { languagesRead, sizeText } from "../lib/learning";
import { languageChoices, languageName, primaryLanguage } from "../lib/language";
import { errorMessage, useAsyncAction } from "../lib/useAsyncAction";
import { useSpeakable } from "../lib/useSpeakable";
import { useWindowDrop } from "../ui/hooks/useWindowDrop";
import { useReaderStore } from "../store/reader";
import { EXTENSIONS, fileProblem, MIME_TYPES } from "../store/uploads";
import {
  Button,
  ButtonRow,
  DropArea,
  ErrorText,
  FilePicker,
  Hint,
  IconButton,
  Select,
  TaskProgress,
  TextButton,
} from "../ui";
import { IconSwap } from "../ui/icons";
import { BookCover, BookPicker } from "./BookPicker";
import "../learning.css";

/** What is in one of the two places. A file is a book as soon as it is
 * uploaded; `machine` has the language to translate into, once chosen. */
type Place =
  | { kind: "file"; name: string; error?: string }
  | { kind: "book"; id: string }
  | { kind: "machine"; language: string };
type Side = "ours" | "theirs";
interface Pair {
  ours: Place | null;
  theirs: Place | null;
  /** Dropped without saying which is which: sorted once their languages are known. */
  unsorted: boolean;
}

/** Books to learn with: in a language a voice here speaks (or not known yet),
 * the ones the user doesn't read already first. */
export function booksToLearn(documents: Document[], reads: string[], speakable: ReadonlySet<string>): Document[] {
  const language = (d: Document) => primaryLanguage(d.language);
  return documents
    .filter((d) => d.status === "ready" && !d.learning && (!language(d) || speakable.has(language(d)!)))
    .sort((a, b) => Number(reads.includes(language(a) ?? "")) - Number(reads.includes(language(b) ?? "")) || a.title.localeCompare(b.title));
}

function LanguageSelect({ label, value, exclude, onChange }: {
  label: string;
  value: string;
  exclude?: string | null;
  onChange: (code: string) => void;
}) {
  const engines = useReaderStore((s) => s.engines);
  return (
    <Select size="sm" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      {!value && <option value="">Choose a language</option>}
      {languageChoices(engines, [value])
        .filter((l) => l.code !== exclude)
        .map((l) => (
          <option key={l.code} value={l.code}>
            {l.name}
          </option>
        ))}
    </Select>
  );
}

/** A place with a book in it, or one that is still being read in. */
function PlacedBook({ place, doc, onClear }: { place: Place; doc: Document | undefined; onClear?: () => void }) {
  const language = useAsyncAction();
  const failed = place.kind === "file" ? place.error : doc?.status === "failed" ? (doc.error ?? "unknown error") : undefined;
  const name = doc?.title ?? (place.kind === "file" ? place.name : "");
  if (failed) {
    return (
      <div className="pair-place pair-placed">
        <span className="edition-book-title">{name}</span>
        <ErrorText>{doc ? `It couldn't be read: ${failed}` : failed}</ErrorText>
        <Button size="sm" onClick={onClear}>
          Choose another
        </Button>
      </div>
    );
  }
  if (!doc || doc.status !== "ready") {
    return (
      <div className="pair-place pair-placed">
        <span className="edition-book-title">{name}</span>
        <div className="pair-reading">
          <TaskProgress fraction={(doc?.extract_pct ?? 0) / 100} indeterminate={doc?.extract_pct == null} label="Reading the book…" />
        </div>
        <TextButton muted onClick={onClear}>
          Choose another
        </TextButton>
      </div>
    );
  }
  return (
    <div className="pair-place pair-placed">
      <BookCover doc={doc} />
      <span className="edition-book-title">{doc.title}</span>
      {doc.author && <span className="edition-book-meta">{doc.author}</span>}
      <LanguageSelect
        label={`Language of ${doc.title}`}
        value={primaryLanguage(doc.language) ?? ""}
        onChange={(code) => void language.run(() => useReaderStore.getState().updateDocumentDetails(doc.id, { language: code }))}
      />
      {language.error && <ErrorText>{language.error}</ErrorText>}
      {onClear && (
        <TextButton muted onClick={onClear}>
          Choose another
        </TextButton>
      )}
    </div>
  );
}

function EmptyPlace({ onFiles, onLibrary, children }: { onFiles: (files: File[]) => void; onLibrary: () => void; children?: ReactNode }) {
  return (
    <DropArea center className="pair-place" onFiles={onFiles}>
      <span>Drop the book here</span>
      <FilePicker
        multiple
        accept={[...MIME_TYPES, ...EXTENSIONS].join(",")}
        onChange={(e) => {
          const files = [...(e.target.files ?? [])];
          e.target.value = "";
          if (files.length > 0) onFiles(files);
        }}
      >
        Choose a file…
      </FilePicker>
      <Button onClick={onLibrary}>From your library…</Button>
      {children}
    </DropArea>
  );
}

export function PairForm({ docId, fixed = false, files, onStarted, onBack }: {
  /** The book to learn from, when it was chosen already. */
  docId?: string;
  /** It is in Learning and stays: only its translation is chosen. */
  fixed?: boolean;
  /** Dropped before this opened. */
  files?: File[];
  /** The book is in Learning, and this is being made for it (null: nothing). */
  onStarted: (docId: string, reference: ReferenceState | null) => void;
  onBack?: () => void;
}) {
  const documents = useReaderStore((s) => s.documents);
  const settings = useReaderStore((s) => s.settings);
  const speakable = useSpeakable();
  const reads = languagesRead(settings?.languages_read);
  const [pair, setPair] = useState<Pair>({ ours: docId ? { kind: "book", id: docId } : null, theirs: null, unsorted: false });
  const [choosing, setChoosing] = useState<Side | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [models, setModels] = useState<LearningModel[]>([]);
  /** The translation the chosen book still has from before. */
  const [kept, setKept] = useState<ReferenceState | null>(null);
  const start = useAsyncAction();

  const bookIn = (p: Place | null) => (p?.kind === "book" ? documents.find((d) => d.id === p.id) : undefined);
  const ours = bookIn(pair.ours);
  const theirs = bookIn(pair.theirs);
  const isReady = (d: Document | undefined): d is Document => d?.status === "ready";
  const language = isReady(ours) ? primaryLanguage(ours.language) : null;

  const put = (side: Side, place: Place | null) => {
    setProblem(null);
    start.clear();
    setPair((p) => ({ ...p, [side]: place, unsorted: false }));
  };

  /** Uploads a file into the place that stands for it, wherever that is by then. */
  const read = async (place: Place, file: File) => {
    const become = (next: Place) =>
      setPair((p) => ({ ...p, ours: p.ours === place ? next : p.ours, theirs: p.theirs === place ? next : p.theirs }));
    try {
      const wrong = fileProblem(file);
      if (wrong) throw new Error(wrong);
      const { uploadAndTrack, updateDocumentSettingsById } = useReaderStore.getState();
      const added = await uploadAndTrack(file); // often in the library already
      // "Listen only" would delete it once it is closed.
      if (added.ephemeral) await updateDocumentSettingsById(added.id, { ephemeral: false });
      become({ kind: "book", id: added.id });
    } catch (e) {
      become({ kind: "file", name: file.name, error: errorMessage(e) });
    }
  };

  /** Files dropped on (or chosen for) one place, or somewhere on the dialog. */
  const take = (dropped: File[], side?: Side) => {
    setChoosing(null);
    start.clear();
    const most = fixed ? 1 : 2;
    if (dropped.length > most) {
      setProblem(fixed ? "Drop one book: the translation." : "Drop two files at most: the book, and the same book in another language.");
      return;
    }
    const places = dropped.map((f): Place => ({ kind: "file", name: f.name }));
    if (places.length === 2) {
      setPair({ ours: places[0], theirs: places[1], unsorted: true });
    } else {
      const into = side ?? (fixed || pair.ours ? "theirs" : "ours");
      if (!side && pair[into] && pair[into].kind !== "machine") {
        setProblem("Both places are taken. Drop the book on the one it replaces.");
        return;
      }
      setPair((p) => ({ ...p, [into]: places[0], unsorted: !side && (p.unsorted || (!p.ours && !p.theirs)) }));
    }
    setProblem(null);
    void (async () => {
      for (const [i, place] of places.entries()) await read(place, dropped[i]);
    })();
  };
  useWindowDrop((dropped) => take(dropped));

  const opened = useRef(false);
  useEffect(() => {
    learningApi.listLearningModels().then(setModels, () => {});
    if (files?.length && !opened.current) take(files);
    opened.current = true;
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Which is which, once every book that was dropped has been read.
  const settled = pair.unsorted && (!pair.ours || isReady(ours)) && (!pair.theirs || isReady(theirs));
  useEffect(() => {
    if (!settled) return;
    setPair((p) => {
      const turned = ours && theirs ? sortPair(ours, theirs, reads)[0] !== ours : ours ? isRead(ours, reads) && !p.theirs : false;
      return turned ? { ours: p.theirs, theirs: p.ours, unsorted: false } : { ...p, unsorted: false };
    });
  }, [settled]); // eslint-disable-line react-hooks/exhaustive-deps

  // A book that was in Learning before still has its translation.
  const oursId = ours?.id;
  useEffect(() => {
    setKept(null);
    if (!oursId || fixed) return;
    let live = true;
    learningApi.getReference(oursId).then(
      (r) => {
        if (!live || !r) return;
        const known = !r.reference_document_id || useReaderStore.getState().documents.some((d) => d.id === r.reference_document_id);
        if (!known) return;
        setKept(r);
        setPair((p) => ({
          ...p,
          theirs: p.theirs ?? (r.reference_document_id ? { kind: "book", id: r.reference_document_id } : { kind: "machine", language: r.language }),
        }));
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [oursId, fixed]);

  if (choosing) {
    return (
      <div className="edition-body">
        <BookPicker
          title={choosing === "ours" ? "Which book do you want to learn from?" : "Which book is its translation?"}
          books={
            choosing === "ours"
              ? booksToLearn(documents, reads, speakable)
              : ours
                ? editionCandidates(ours, documents, reads)
                : documents.filter((d) => d.status === "ready")
          }
          empty={choosing === "ours" ? "There is no book to learn from in your library yet." : "There is no book in another language in your library yet."}
          onPick={(d) => {
            put(choosing, { kind: "book", id: d.id });
            setChoosing(null);
          }}
          onBack={() => setChoosing(null)}
        />
      </div>
    );
  }

  const machine = pair.theirs?.kind === "machine" ? pair.theirs : null;
  const target = machine && machine.language !== language ? machine.language : "";
  const model = models.find((m) => m.id === (machine ? "translator" : "matcher"));
  const both = isReady(ours) && isReady(theirs);
  const mismatch = both ? pairProblem(ours, theirs) : null;
  const complete = isReady(ours) && language !== null && (machine ? target !== "" : isReady(theirs) && !!theirs.language && !mismatch);
  // The translation it has already: nothing to make again.
  const unchanged =
    kept !== null &&
    kept.document_id === ours?.id &&
    (machine ? kept.kind === "translation" && kept.language === target : kept.reference_document_id !== null && kept.reference_document_id === theirs?.id);
  // By the same author, in a language the user reads: maybe this very book.
  const guesses =
    ours && !pair.theirs && ours.author
      ? editionCandidates(ours, documents, reads)
          .filter((d) => d.author === ours.author && isRead(d, reads))
          .slice(0, 2)
      : [];

  const finish = (withTranslation: boolean) =>
    void start.run(async () => {
      if (!ours) return;
      const store = useReaderStore.getState();
      let reference = withTranslation && unchanged ? kept : null;
      if (withTranslation && !unchanged) {
        reference = await learningApi.setReference(ours.id, machine ? { translate_to: target } : { reference_document_id: theirs!.id });
        // The user just said what they read: words are explained in it.
        const reading = primaryLanguage(reference?.language);
        if (reading && !settings?.languages_read?.length) {
          await store.saveSettings({ languages_read: [...new Set([reading, ...reads])] }).catch(() => {});
        }
      }
      if (!fixed && !ours.learning) await store.updateDocumentSettingsById(ours.id, { learning: true });
      onStarted(ours.id, reference);
    });

  const empty = !pair.ours && !pair.theirs;
  return (
    <div className="edition-body">
      {!fixed && empty && (
        <Hint size="md">
          You read the book in the language you are learning, with its translation beside it. Have both? Drop the two files here at once, and
          Kotoba sees which is which.
        </Hint>
      )}
      <div className="pair">
        <section className="pair-side" aria-label="The book you learn from">
          <h3 className="pair-heading">The book you will read</h3>
          <Hint className="pair-language">In the language you are learning</Hint>
          {pair.ours ? (
            <PlacedBook place={pair.ours} doc={ours} onClear={fixed ? undefined : () => put("ours", null)} />
          ) : (
            <EmptyPlace onFiles={(f) => take(f, "ours")} onLibrary={() => setChoosing("ours")} />
          )}
        </section>
        {!fixed && (
          <IconButton
            className="pair-swap"
            label="Swap the two books"
            disabled={empty || machine !== null}
            onClick={() => setPair((p) => ({ ours: p.theirs, theirs: p.ours, unsorted: false }))}
          >
            <IconSwap />
          </IconButton>
        )}
        <section className="pair-side" aria-label="Its translation">
          <h3 className="pair-heading">Its translation</h3>
          <Hint className="pair-language">In a language you already know</Hint>
          {machine ? (
            <div className="pair-place pair-placed">
              <span className="edition-book-title">Machine translation</span>
              <LanguageSelect
                label="Translate into"
                value={target}
                exclude={language}
                onChange={(code) => put("theirs", { kind: "machine", language: code })}
              />
              <Hint>
                Made on this computer. It makes mistakes, most of all from Chinese and Japanese. A novel takes half an hour to a few hours, but
                you can read what is done meanwhile.
              </Hint>
              <TextButton muted onClick={() => put("theirs", null)}>
                Use a book instead
              </TextButton>
            </div>
          ) : pair.theirs ? (
            <PlacedBook place={pair.theirs} doc={theirs} onClear={() => put("theirs", null)} />
          ) : (
            <EmptyPlace onFiles={(f) => take(f, "theirs")} onLibrary={() => setChoosing("theirs")}>
              {guesses.length > 0 && (
                <span className="pair-guesses">
                  <Hint as="span">Is it one of these?</Hint>
                  {guesses.map((d) => (
                    <Button key={d.id} size="sm" className="pair-guess" title={d.title} onClick={() => put("theirs", { kind: "book", id: d.id })}>
                      {d.title}
                    </Button>
                  ))}
                </span>
              )}
              <span className="pair-or">
                <Hint as="span">Don't have it?</Hint>
                <Button size="sm" onClick={() => put("theirs", { kind: "machine", language: reads.find((l) => l !== language) ?? "" })}>
                  Use a machine translation
                </Button>
              </span>
            </EmptyPlace>
          )}
        </section>
      </div>
      {problem && <ErrorText>{problem}</ErrorText>}
      {mismatch && <ErrorText>{mismatch}</ErrorText>}
      {start.error && <ErrorText>{start.error}</ErrorText>}
      {language && !speakable.has(language) && (
        <Hint>No voice model speaks {languageName(language)}, so you can read this book here but not listen to it.</Hint>
      )}
      {complete && !unchanged && model && !model.downloaded && (
        <Hint>
          The first time, Kotoba downloads what it needs for this: {sizeText(model.size_mb)} ({model.license}).
        </Hint>
      )}
      <ButtonRow align="end">
        {onBack && <Button onClick={onBack}>Back</Button>}
        {!fixed && isReady(ours) && language && !pair.theirs && (
          <Button disabled={start.pending} onClick={() => finish(false)}>
            Add without a translation
          </Button>
        )}
        <Button variant="primary" disabled={!complete || start.pending} onClick={() => finish(true)}>
          {fixed ? "Use this translation" : "Add to Languages"}
        </Button>
      </ButtonRow>
    </div>
  );
}
