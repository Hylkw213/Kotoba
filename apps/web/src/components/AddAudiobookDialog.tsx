import { useMemo, useRef, useState } from "react";
import type { Document } from "../api/types";
import { formatBytes } from "../lib/format";
import { normalizeForSearch } from "../lib/bookSearch";
import { AUDIO_EXTENSIONS, inOrder, isAudioFile, isLockedAudio, lockedProblem, pathOf } from "../lib/recording";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useReaderStore } from "../store/reader";
import { useRecordingsStore } from "../store/recordings";
import { useWindowDrop } from "../ui/hooks/useWindowDrop";
import { EXTENSIONS, fileProblem, MIME_TYPES } from "../store/uploads";
import { Button, ButtonRow, Cover, ErrorText, FilePicker, Hint, IconButton, ItemRow, Modal, SegmentedControl } from "../ui";
import { IconClose } from "../ui/icons";
import { BookCover, BookPicker } from "./BookPicker";

export const AUDIO_ACCEPT = ["audio/*", ...AUDIO_EXTENSIONS].join(",");

/** The book of the library whose whole title is in the files' names. */
export function bookNamedLike(files: File[], books: Document[]): Document | undefined {
  const words = (s: string) => normalizeForSearch(s).split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  const name = new Set(files.slice(0, 3).flatMap((f) => words(f.name.replace(/\.[^.]*$/, ""))));
  const fits = (d: Document) => {
    const title = words(d.title.split(":")[0]);
    return title.join("").length >= 4 && title.every((w) => name.has(w));
  };
  // A text Kotoba wrote down from audio (a .md) is the last one to be "the ebook".
  const written = (d: Document) => Number(d.filename?.endsWith(".md") ?? false);
  return books.filter(fits).sort((a, b) => written(a) - written(b) || b.title.length - a.title.length)[0];
}

const ebooksIn = (files: File[]) => files.filter((f) => !isAudioFile(f) && !fileProblem(f));

/** Also what comes with an audiobook as notes: only the book when there is no other. */
const isPlainText = (file: File) => /\.(txt|md|markdown)$/i.test(file.name);

/** One sentence on what of `files` isn't used; a picture of the cover and such go without saying. */
function notUsed(files: File[], hasBook: boolean): string | null {
  const locked = files.find(isLockedAudio);
  if (locked) return lockedProblem(locked);
  const more = ebooksIn(files).slice(hasBook ? 0 : 1).map((f) => f.name);
  if (more.length === 0) return null;
  return `${hasBook ? "This audiobook has its book already" : "An audiobook has one ebook"}. Left out: ${more.join(", ")}.`;
}

/** An audiobook read by a person: its files, and the book they are of. With
 * the ebook it becomes that book's voice; without, Kotoba writes the text
 * from what is said. */
export function AddAudiobookDialog({ chosen, docId, onClose, onAdded }: {
  /** The audio files, and maybe the ebook; what else was dropped with them is left out. */
  chosen: File[];
  /** The book it is for, when it was opened from there. */
  docId?: string;
  onClose: () => void;
  onAdded?: (doc: Document) => void;
}) {
  const documents = useReaderStore((s) => s.documents);
  const recordings = useRecordingsStore((s) => s.byDoc);
  const books = useMemo(
    () => documents.filter((d) => d.status === "ready" && !recordings[d.id]?.own_text),
    [documents, recordings],
  );
  const [files, setFiles] = useState(() => inOrder(chosen.filter(isAudioFile)));
  const [ebook, setEbook] = useState<File | string | null>(() => docId ?? ebooksIn(chosen).find((f) => !isPlainText(f)) ?? bookNamedLike(chosen, books)?.id ?? ebooksIn(chosen)[0] ?? null);
  const [kind, setKind] = useState<"ebook" | "audio">(ebook ? "ebook" : "audio");
  const [choosing, setChoosing] = useState(false);
  /** What was given and isn't used, and why. */
  const [leftOut, setLeftOut] = useState(() => notUsed(chosen, docId !== undefined));
  const upload = useRef(new AbortController());
  const action = useAsyncAction();
  const doc = typeof ebook === "string" ? documents.find((d) => d.id === ebook) : undefined;
  const replaces = kind === "ebook" && doc !== undefined && recordings[doc.id] !== undefined;
  const problem = ebook instanceof File ? fileProblem(ebook) : null;
  const size = files.reduce((n, f) => n + f.size, 0);

  const close = () => {
    upload.current.abort();
    onClose();
  };
  const addMore = (more: File[]) => {
    const book = ebooksIn(more)[0];
    if (book && !docId) {
      setEbook(book);
      setKind("ebook");
    }
    setLeftOut(notUsed(more, docId !== undefined));
    setFiles((had) => inOrder([...had, ...more.filter((f) => isAudioFile(f) && !had.some((h) => pathOf(h) === pathOf(f) && h.size === f.size && h.lastModified === f.lastModified))]));
  };
  useWindowDrop(addMore);
  const add = () =>
    action.run(async () => {
      const { signal } = upload.current;
      let to: string | null = null;
      if (kind === "ebook") {
        to = ebook instanceof File ? (await useReaderStore.getState().uploadAndTrack(ebook)).id : ebook;
        if (ebook instanceof File) {
          setEbook(to); // not uploaded again when the audio is refused
          // A book that was here already, with an audiobook: ask before that one goes.
          if (to && useRecordingsStore.getState().byDoc[to]) return;
        }
        if (signal.aborted) return;
      }
      const added = await useRecordingsStore.getState().add(files, to, signal);
      onClose();
      onAdded?.(added);
    });

  if (choosing) {
    return (
      <Modal title="Add audiobook" className="add-books-dialog" onClose={close} onEscape={() => setChoosing(false)}>
        <div className="add-books">
          <BookPicker
            title="Which book is this?"
            books={books}
            empty="There are no books in your library yet."
            onBack={() => setChoosing(false)}
            onPick={(d) => {
              setEbook(d.id);
              setChoosing(false);
            }}
          />
        </div>
      </Modal>
    );
  }
  return (
    <Modal title="Add audiobook" className="add-books-dialog" initialFocus=".add-books-submit" onClose={close}>
      <form
        className="add-books"
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        <ul className="add-books-files">
          {files.map((f) => (
            <ItemRow
              key={`${pathOf(f)} ${f.size} ${f.lastModified}`}
              cover={<Cover size="sm" mark={f.name.split(".").pop()!.toUpperCase().slice(0, 4)} />}
              title={pathOf(f).split("/").slice(-2).join("/")}
              tip={pathOf(f)}
              meta={formatBytes(f.size)}
              trailing={
                files.length > 1 && (
                  <IconButton label={`Leave out ${pathOf(f)}`} size="sm" onClick={() => setFiles(files.filter((x) => x !== f))}>
                    <IconClose />
                  </IconButton>
                )
              }
            />
          ))}
        </ul>
        <span className="add-books-more">
          <FilePicker
            size="sm"
            multiple
            accept={AUDIO_ACCEPT}
            onChange={(e) => {
              const more = [...(e.target.files ?? [])];
              e.target.value = ""; // the same file again is a change, too
              addMore(more);
            }}
          >
            Add more files…
          </FilePicker>
          {files.length > 1 && <Hint as="span">{`One audiobook of ${files.length} files, ${formatBytes(size)}`}</Hint>}
        </span>
        {leftOut && <Hint role="status">{leftOut}</Hint>}
        <div className="add-audiobook-text">
          {!docId && (
            <SegmentedControl
              label="The text of the audiobook"
              fill
              value={kind}
              options={[["ebook", "I have the ebook"], ["audio", "Only the audio"]]}
              onChange={setKind}
            />
          )}
          {kind === "audio" ? (
            <Hint>
              Kotoba listens to it and writes down the text, so you can read along. Names and rare words can be misspelled: with the
              ebook the text is the real one. You can still give it one later.
            </Hint>
          ) : (
            <>
              {doc ? (
                <ItemRow cover={<BookCover doc={doc} size="sm" />} title={doc.title} tip={doc.title} meta={doc.author} />
              ) : (
                ebook instanceof File && (
                  <ItemRow cover={<Cover size="sm" mark={ebook.name.split(".").pop()!.toUpperCase().slice(0, 5)} />} title={ebook.name} tip={ebook.name} meta={formatBytes(ebook.size)} />
                )
              )}
              {problem && <ErrorText>{problem}</ErrorText>}
              {!docId && (
                <ButtonRow>
                  <Button size="sm" onClick={() => setChoosing(true)}>From your library…</Button>
                  <FilePicker
                    size="sm"
                    accept={[...MIME_TYPES, ...EXTENSIONS].join(",")}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      e.target.value = "";
                      if (file) setEbook(file);
                    }}
                  >
                    Choose a file…
                  </FilePicker>
                </ButtonRow>
              )}
              <Hint>
                {replaces
                  ? "It replaces the audiobook this book has now."
                  : "The book is read by the narrator from then on, and the text lights up along with the voice."}
              </Hint>
            </>
          )}
        </div>
        {action.error && <ErrorText>{action.error}</ErrorText>}
        <ButtonRow align="end">
          <Button onClick={close}>Cancel</Button>
          <Button
            className="add-books-submit"
            type="submit"
            variant="primary"
            disabled={files.length === 0 || action.pending || (kind === "ebook" && (!ebook || problem !== null))}
          >
            {action.pending ? "Adding…" : replaces ? "Replace audiobook" : "Add audiobook"}
          </Button>
        </ButtonRow>
      </form>
    </Modal>
  );
}
