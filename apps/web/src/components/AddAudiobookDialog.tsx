import { useMemo, useState } from "react";
import type { Document } from "../api/types";
import { formatBytes } from "../lib/format";
import { normalizeForSearch } from "../lib/bookSearch";
import { AUDIO_EXTENSIONS, inOrder, isAudioFile } from "../lib/recording";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useReaderStore } from "../store/reader";
import { useRecordingsStore } from "../store/recordings";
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
  return books.filter(fits).sort((a, b) => b.title.length - a.title.length)[0];
}

/** An audiobook read by a person: its files, and the book they are of. With
 * the ebook it becomes that book's voice; without, Kotoba writes the text
 * from what is said. */
export function AddAudiobookDialog({ chosen, book, docId, onClose, onAdded }: {
  /** The audio files; what else was dropped with them is left out. */
  chosen: File[];
  /** The ebook, when it was dropped along with them. */
  book?: File;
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
  const [ebook, setEbook] = useState<File | string | null>(() => book ?? docId ?? bookNamedLike(chosen, books)?.id ?? null);
  const [kind, setKind] = useState<"ebook" | "audio">(ebook ? "ebook" : "audio");
  const [choosing, setChoosing] = useState(false);
  const action = useAsyncAction();
  const doc = typeof ebook === "string" ? documents.find((d) => d.id === ebook) : undefined;
  const replaces = kind === "ebook" && doc !== undefined && recordings[doc.id] !== undefined;
  const problem = ebook instanceof File ? fileProblem(ebook) : null;
  const size = files.reduce((n, f) => n + f.size, 0);

  const addMore = (more: File[]) =>
    setFiles((had) => inOrder([...had, ...more.filter((f) => isAudioFile(f) && !had.some((h) => h.name === f.name && h.size === f.size))]));
  const add = () =>
    action.run(async () => {
      let to: string | null = null;
      if (kind === "ebook") {
        to = ebook instanceof File ? (await useReaderStore.getState().uploadAndTrack(ebook)).id : ebook;
        if (ebook instanceof File) {
          setEbook(to); // not uploaded again when the audio is refused
          // A book that was here already, with an audiobook: ask before that one goes.
          if (to && recordings[to]) return;
        }
      }
      const added = await useRecordingsStore.getState().add(files, to);
      onClose();
      onAdded?.(added);
    });

  if (choosing) {
    return (
      <Modal title="Add audiobook" className="add-books-dialog" onClose={onClose} onEscape={() => setChoosing(false)}>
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
    <Modal title="Add audiobook" className="add-books-dialog" initialFocus=".add-books-submit" onClose={onClose}>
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
              key={`${f.name} ${f.size}`}
              cover={<Cover size="sm" mark={f.name.split(".").pop()!.toUpperCase().slice(0, 4)} />}
              title={f.name}
              tip={f.name}
              meta={formatBytes(f.size)}
              trailing={
                files.length > 1 && (
                  <IconButton label={`Leave out ${f.name}`} size="sm" onClick={() => setFiles(files.filter((x) => x !== f))}>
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
          <Button onClick={onClose}>Cancel</Button>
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
