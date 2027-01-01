import { useEffect, useRef, useState } from "react";
import { readBookPreview, type BookPreview } from "../lib/bookPreview";
import { formatBytes } from "../lib/format";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useWindowDrop } from "../ui/hooks/useWindowDrop";
import { useCollectionsStore } from "../store/collections";
import { useReaderStore } from "../store/reader";
import { EXTENSIONS, fileProblem, MIME_TYPES, runSummary, useUploadsStore } from "../store/uploads";
import {
  Button,
  ButtonRow,
  Chip,
  Cover,
  ErrorText,
  FilePicker,
  HiddenFileInput,
  Hint,
  IconButton,
  ItemRow,
  Menu,
  MenuItem,
  Modal,
  TextInput,
  useDropdown,
} from "../ui";
import { IconClose, IconNavBooks, IconTranslation, IconVoices } from "../ui/icons";
import { AUDIO_ACCEPT } from "./AddAudiobookDialog";

const ACCEPT = [...MIME_TYPES, ...EXTENSIONS].join(",");

/** "Add book…" in the library's title row: files to listen to, one or many
 * (the file dialog opens at once), or a book to learn a language with. */
export function AddBooksButton({ onFiles, onAudio, onLearn, primary = false }: {
  onFiles: (files: File[]) => void;
  /** The files of one audiobook. */
  onAudio: (files: File[]) => void;
  onLearn: () => void;
  primary?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const audio = useRef<HTMLInputElement>(null);
  const menu = useDropdown();
  const pick = (then?: () => void) => () => {
    menu.close(true);
    then?.();
  };
  return (
    <span ref={menu.wrapRef}>
      <Button ref={menu.triggerRef} variant={primary ? "primary" : "secondary"} {...menu.triggerProps}>
        Add book…
      </Button>
      <HiddenFileInput
        ref={input}
        multiple
        accept={ACCEPT}
        onChange={(e) => {
          const files = [...(e.target.files ?? [])];
          if (input.current) input.current.value = ""; // the same file again is a change, too
          if (files.length > 0) onFiles(files);
        }}
      />
      <HiddenFileInput
        ref={audio}
        multiple
        accept={AUDIO_ACCEPT}
        onChange={(e) => {
          const files = [...(e.target.files ?? [])];
          if (audio.current) audio.current.value = "";
          if (files.length > 0) onAudio(files);
        }}
      />
      {menu.open && (
        <Menu label="Add book" anchor={menu.triggerRef} className="add-book-menu" onClose={menu.close}>
          <MenuItem icon={<IconNavBooks />} description="Choose one or more files" onSelect={pick(() => input.current?.click())}>
            Books to listen to
          </MenuItem>
          <MenuItem icon={<IconVoices />} description="Read by a person: MP3, M4B and more" onSelect={pick(() => audio.current?.click())}>
            Audiobook
          </MenuItem>
          <MenuItem icon={<IconTranslation />} description="Read it with its translation beside it" onSelect={pick(onLearn)}>
            Language book
          </MenuItem>
        </Menu>
      )}
    </span>
  );
}

/** "The book.epub" -> what is before and after the last dot. */
function nameParts(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? [name.slice(0, dot), name.slice(dot + 1).toUpperCase()] : [name, ""];
}

/** One chosen file. It is there at once by its file name; the book's own cover,
 * title and author follow when they have been read from the file. */
function ChosenFile({ file, onLeaveOut }: { file: File; onLeaveOut: () => void }) {
  const problem = fileProblem(file);
  const [book, setBook] = useState<BookPreview | null>(null);
  const [cover, setCover] = useState<string | null>(null);
  useEffect(() => {
    if (problem) return;
    const abort = new AbortController();
    let url: string | null = null;
    void readBookPreview(file, abort.signal).then((read) => {
      if (abort.signal.aborted || !read) return;
      setBook(read);
      if (read.cover) setCover((url = URL.createObjectURL(read.cover)));
    });
    return () => {
      abort.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [file, problem]);
  const [stem, type] = nameParts(file.name);
  const title = book?.title || stem;
  return (
    <ItemRow
      cover={<Cover size="sm" src={cover} mark={type === "MARKDOWN" ? "MD" : type.slice(0, 5)} onError={() => setCover(null)} />}
      title={title}
      tip={file.name}
      meta={problem ? undefined : [book?.author, type, formatBytes(file.size)].filter(Boolean).join(" · ")}
      trailing={
        <IconButton label={`Leave out ${title}`} size="sm" onClick={onLeaveOut}>
          <IconClose />
        </IconButton>
      }
    >
      {problem && <ErrorText as="span">{problem}</ErrorText>}
    </ItemRow>
  );
}

/** The files just chosen (`chosen`), and the collection they go into: the one
 * that is shown (`shown`) unless another is picked, or none. */
export function AddBooksDialog({ chosen, shown, onAdd, onOpen, onClose }: {
  chosen: File[];
  shown: string | null;
  onAdd: (files: File[], collectionId: string | null) => void;
  /** Shows a book that is only opened, not added. */
  onOpen: (docId: string) => void;
  onClose: () => void;
}) {
  const collections = useCollectionsStore((s) => s.collections);
  const [files, setFiles] = useState(chosen);
  const [into, setInto] = useState(shown);
  /** The name of a new collection; null: none is being made. */
  const [name, setName] = useState<string | null>(null);
  const action = useAsyncAction();
  const readable = files.filter((f) => !fileProblem(f));
  // The same file again is not a second book.
  const addMore = (more: File[]) =>
    setFiles((had) => [...had, ...more.filter((f) => !had.some((h) => h.name === f.name && h.size === f.size))]);
  useWindowDrop(addMore);
  const leaveOut = (file: File) => {
    const rest = files.filter((f) => f !== file);
    if (rest.length === 0) onClose();
    else setFiles(rest);
  };
  const add = () =>
    action.run(async () => {
      const id = name?.trim() ? (await useCollectionsStore.getState().create(name.trim())).id : into;
      onClose();
      onAdd(readable, id);
    });
  const openOnly = () =>
    action.run(async () => {
      const doc = await useReaderStore.getState().uploadAndTrack(readable[0], true);
      onClose();
      onOpen(doc.id);
    });
  return (
    <Modal title={files.length > 1 ? "Add books" : "Add book"} className="add-books-dialog" initialFocus=".add-books-submit" onClose={onClose}>
      <form
        className="add-books"
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        <ul className="add-books-files">
          {files.map((f) => (
            <ChosenFile key={`${f.name} ${f.size}`} file={f} onLeaveOut={() => leaveOut(f)} />
          ))}
        </ul>
        <span className="add-books-more">
          <FilePicker
            size="sm"
            multiple
            accept={ACCEPT}
            onChange={(e) => {
              const more = [...(e.target.files ?? [])];
              e.target.value = ""; // the same file again is a change, too
              addMore(more);
            }}
          >
            Add another book…
          </FilePicker>
        </span>
        <div className="add-books-into" role="group" aria-label="Collection">
          <Hint as="span" className="add-books-label">Add to a collection</Hint>
          {collections.map((c) => (
            <Chip
              key={c.id}
              className="add-books-chip"
              selected={name === null && into === c.id}
              onClick={() => {
                setInto(name === null && into === c.id ? null : c.id);
                setName(null);
              }}
            >
              <span>{c.name}</span>
            </Chip>
          ))}
          {name === null ? (
            <Chip dashed onClick={() => setName("")}>New collection</Chip>
          ) : (
            <TextInput
              autoFocus
              size="sm"
              className="add-books-new"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="New collection"
              aria-label="New collection name"
            />
          )}
        </div>
        {action.error && <ErrorText>{action.error}</ErrorText>}
        <ButtonRow align="end">
          {readable.length === 1 && (
            <Button disabled={action.pending} onClick={() => void openOnly()}>
              Open without adding
            </Button>
          )}
          <Button className="add-books-submit" type="submit" variant="primary" disabled={readable.length === 0 || action.pending}>
            {readable.length > 1 ? `Add ${readable.length} books` : "Add book"}
          </Button>
        </ButtonRow>
      </form>
    </Modal>
  );
}

/** How adding is coming along, and what couldn't be read. Also for a
 * single book: sorted by title it may be far down the page. */
export function AddBooksStatus() {
  const { running, done, total, run, clear } = useUploadsStore();
  // Read once: not there any more on the next visit.
  useEffect(() => clear, [clear]);
  if (running) return <Hint className="add-books-status" role="status">{total > 1 ? `Adding ${Math.min(done + 1, total)} of ${total}…` : "Adding…"}</Hint>;
  if (run.failed.length > 0) return <ErrorText className="add-books-status" role="status">{runSummary(run)}</ErrorText>;
  return run.added.length > 0 ? <Hint className="add-books-status" role="status">{runSummary(run)}</Hint> : null;
}
