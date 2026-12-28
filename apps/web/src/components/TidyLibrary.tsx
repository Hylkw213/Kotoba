import { useCallback, useEffect, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { LibraryTidy, LibraryTidyResult } from "../api/types";
import { useReaderStore } from "../store/reader";
import { Button, ErrorText, Hint, Modal, ModalFooter, Notice, Switch } from "../ui";
import { SettingItem } from "./settingsUi";

const books = (n: number) => `${n} ${n === 1 ? "book" : "books"}`;
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The two ways Kotoba can lay out the library folder. Both are off until
 * turned on, show every change before the first one, and can be put back. */
interface Kind {
  setting: "organize_library" | "collection_folders";
  get: () => Promise<LibraryTidy>;
  apply: () => Promise<LibraryTidyResult>;
  undo: () => Promise<LibraryTidyResult>;
  label: string;
  description: string;
  /** Changes waiting for a yes, in the settings and on the library page. */
  waiting: (n: number) => string;
  notice: (n: number) => string;
  title: string;
  intro: string;
  agree: (n: number) => string;
  working: string;
  keep: string;
  failed: (n: number) => string;
  staying: (tidy: LibraryTidy) => (string | false)[];
  undoLabel: string;
  undoDescription: string;
  undone: (failed: number) => string;
}

/** Each file named after the book's title (ADR 50). */
const NAMES: Kind = {
  setting: "organize_library",
  get: () => api.getLibraryTidy(),
  apply: () => api.tidyLibrary(),
  undo: () => api.undoLibraryTidy(),
  label: "Keep the folder tidy",
  description:
    "Names each file after the book’s title, like Steve Jobs.epub. Books stay in the folder they are in. Leaves alone books you rename yourself afterwards, books managed by Calibre, and Word, text and Markdown files.",
  waiting: (n) => `${books(n)} can get a clear name`,
  notice: (n) => `Kotoba can give ${books(n)} in your library folder clear names.`,
  title: "Tidy your library folder",
  intro:
    "Kotoba names each file after the book's title. Books stay in the folder they are in, and your reading positions are kept. Books you add later are done by themselves. You can put the old names back in Settings > Storage.",
  agree: (n) => `Rename ${books(n)}`,
  working: "Renaming…",
  keep: "Keep my file names",
  failed: (n) => `${books(n)} couldn't be renamed. Is the folder read-only?`,
  staying: (tidy) => [
    tidy.pending > 0 && `${books(tidy.pending)} still being read in: renamed when that is done.`,
    tidy.pdf > 0 &&
      `${tidy.pdf} ${tidy.pdf === 1 ? "PDF" : "PDFs"}: not renamed until you set the title with Edit details, because PDFs are often labelled wrong.`,
    tidy.calibre > 0 && `${books(tidy.calibre)} managed by Calibre: never renamed.`,
  ],
  undoLabel: "Put the old names back",
  undoDescription: "Gives every file Kotoba renamed here its old name, and turns tidying off.",
  undone: (failed) =>
    failed
      ? `The old names are back, except for ${failed} ${failed === 1 ? "file" : "files"} that moved or whose old name is taken.`
      : "The old names are back.",
};

/** A folder for each collection, with its books in it (ADR 52). */
const FOLDERS: Kind = {
  setting: "collection_folders",
  get: () => api.getCollectionFolders(),
  apply: () => api.applyCollectionFolders(),
  undo: () => api.undoCollectionFolders(),
  label: "A folder for each collection",
  description:
    "Puts the books of each collection in a folder with its name. A book in several collections goes in the folder of the one highest in your list (Manage, on the library page). Books in no collection stay where they are.",
  waiting: (n) => `${books(n)} can go in a collection’s folder`,
  notice: (n) => `Kotoba can put ${books(n)} in a folder for their collection.`,
  title: "A folder for each collection",
  intro:
    "Kotoba moves these files into a folder named after their collection. A book in several collections goes in the folder of the highest one in your list, and is still in all of them in Kotoba. Your reading positions are kept. After this, files follow by themselves when you change your collections. You can put everything back in Settings > Storage.",
  agree: (n) => `Move ${books(n)}`,
  working: "Moving…",
  keep: "Keep my folders",
  failed: (n) => `${books(n)} couldn't be moved. Is the folder read-only?`,
  staying: (tidy) => [
    tidy.pending > 0 && `${books(tidy.pending)} still being read in: moved when that is done.`,
    tidy.uploads > 0 &&
      `${tidy.uploads} ${tidy.uploads === 1 ? "upload" : "uploads"}: not in your library folder, so there is no file to move.`,
    tidy.calibre > 0 && `${books(tidy.calibre)} managed by Calibre: never moved.`,
  ],
  undoLabel: "Put the books back",
  undoDescription: "Moves every book Kotoba put in a collection’s folder back to where it was, and turns this off.",
  undone: (failed) =>
    failed ? `The books are back where they were, except for ${books(failed)} that couldn't be moved.` : "The books are back where they were.",
};

/** What `kind` would do to the library folder, kept up to date; null
 * without a folder, while not `active`, or while it can't be told. */
function useLibraryTidy(kind: Kind, active: boolean): { tidy: LibraryTidy | null; reload: () => void } {
  const saved = useReaderStore((s) => s.settings?.library_folder_path ?? null);
  const folder = active ? saved : null; // it reads the whole folder: only when it's of use
  const [tidy, setTidy] = useState<LibraryTidy | null>(null);
  const [turn, setTurn] = useState(0);
  const reload = useCallback(() => setTurn((n) => n + 1), []);

  useEffect(() => {
    if (!folder) {
      setTidy(null);
      return;
    }
    let stale = false;
    kind.get().then(
      (t) => !stale && setTidy(t),
      () => !stale && setTidy(null), // the folder isn't answering: the library page says so
    );
    return () => {
      stale = true;
    };
  }, [kind, folder, turn]);

  useEffect(() => {
    if (!folder) return;
    const sub = subscribeToEvents(globalEventsUrl(), { "library.tidy": reload });
    return () => sub.close();
  }, [folder, reload]);

  return { tidy, reload };
}

/** The files that would get another name or folder, before anything is done. */
function TidyDialog({ kind, tidy, onClose, onDone }: { kind: Kind; tidy: LibraryTidy; onClose: () => void; onDone: () => void }) {
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(work: () => Promise<string | null>) {
    setBusy(true);
    setError(null);
    try {
      const problem = await work();
      onDone();
      if (problem === null) onClose();
      else setError(problem);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const agree = () =>
    run(async () => {
      const { failed } = await kind.apply();
      return failed ? kind.failed(failed) : null;
    });
  const keep = () =>
    run(async () => {
      await saveSettings({ [kind.setting]: false });
      return null;
    });

  const staying = kind.staying(tidy).filter((line): line is string => Boolean(line));

  return (
    <Modal title={kind.title} className="tidy-dialog" onClose={busy ? undefined : onClose}>
      <div className="tidy-body">
        <p className="tidy-intro">{kind.intro}</p>
        <ul className="tidy-list" aria-label="Changes" tabIndex={0}>
          {tidy.moves.map((m) => (
            <li key={m.from_path}>
              <span className="tidy-to">{m.to_path}</span>
              <Hint as="span" className="tidy-from">
                {m.from_path}
              </Hint>
            </li>
          ))}
        </ul>
        {staying.map((line) => (
          <Hint key={line} className="tidy-staying">
            {line}
          </Hint>
        ))}
        {error && <ErrorText>{error}</ErrorText>}
      </div>
      <ModalFooter>
        <Button className="tidy-keep" disabled={busy} onClick={() => void keep()}>
          {kind.keep}
        </Button>
        <Button variant="primary" className="tidy-agree" disabled={busy || tidy.moves.length === 0} onClick={() => void agree()}>
          {busy ? kind.working : kind.agree(tidy.moves.length)}
        </Button>
      </ModalFooter>
    </Modal>
  );
}

/** On the library page, only for what is turned on: this folder has books that
 * wait for a yes (the dialog was closed, or another folder was chosen). */
export function TidyNotice() {
  return (
    <>
      <KindNotice kind={NAMES} />
      <KindNotice kind={FOLDERS} />
    </>
  );
}

function KindNotice({ kind }: { kind: Kind }) {
  const enabled = useReaderStore((s) => s.settings?.[kind.setting] ?? false);
  const { tidy, reload } = useLibraryTidy(kind, enabled);
  const [open, setOpen] = useState(false);
  if (!tidy) return null;
  const ask = tidy.enabled && !tidy.confirmed && tidy.moves.length > 0;
  return (
    <>
      {ask && (
        <Notice
          className="tidy-notice"
          role="status"
          action={
            <Button size="sm" className="tidy-review" onClick={() => setOpen(true)}>
              See the changes
            </Button>
          }
        >
          {kind.notice(tidy.moves.length)}
        </Notice>
      )}
      {open && <TidyDialog kind={kind} tidy={tidy} onClose={() => setOpen(false)} onDone={reload} />}
    </>
  );
}

/** Settings > Storage > Library folder: on or off (the default), the changes
 * waiting for a yes, and the way back. Turning it on shows the changes. */
export function TidySetting() {
  return <KindSetting kind={NAMES} />;
}

/** The same for collection folders. */
export function CollectionFoldersSetting() {
  return <KindSetting kind={FOLDERS} />;
}

function KindSetting({ kind }: { kind: Kind }) {
  const { tidy, reload } = useLibraryTidy(kind, true);
  const folder = useReaderStore((s) => s.settings?.library_folder_path ?? null);
  const enabled = useReaderStore((s) => s.settings?.[kind.setting] ?? false);
  const id = kind === NAMES ? "settings-organize-library" : "settings-collection-folders";
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const [open, setOpen] = useState(false);
  /** Agreed to in the dialog, which stays to say what couldn't be renamed. */
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  async function run(work: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      await work();
      reload();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const toggle = (on: boolean) =>
    run(async () => {
      await saveSettings({ [kind.setting]: on });
      if (on) setOpen(true);
    });
  const undo = () =>
    run(async () => {
      const { failed } = await kind.undo();
      await loadSettings();
      setNote(kind.undone(failed));
    });

  const close = () => {
    setOpen(false);
    setAgreed(false);
  };
  const waiting = enabled && tidy && !tidy.confirmed ? tidy.moves.length : 0;
  return (
    <>
      <SettingItem
        label={kind.label}
        description={kind.description}
        htmlFor={id}
        status={
          note || !folder
            ? { id: `${id}-note`, text: note ?? "Choose a library folder first, under Library." }
            : undefined
        }
        error={error}
      >
        <Switch
          id={id}
          checked={enabled}
          disabled={busy || !folder}
          onChange={(v) => void toggle(v)}
        />
      </SettingItem>
      {waiting > 0 && (
        <SettingItem label={kind.waiting(waiting)} description="Nothing changes until you agree.">
          <Button className="settings-tidy-review" onClick={() => setOpen(true)}>
            See the changes
          </Button>
        </SettingItem>
      )}
      {tidy && tidy.undoable > 0 && (
        <SettingItem
          label={kind.undoLabel}
          description={kind.undoDescription}
        >
          <Button className="settings-tidy-undo" disabled={busy} onClick={() => void undo()}>
            {busy ? "Working…" : "Put back"}
          </Button>
        </SettingItem>
      )}
      {open && tidy && (waiting > 0 || agreed) && (
        <TidyDialog
          kind={kind}
          tidy={tidy}
          onClose={close}
          onDone={() => {
            setAgreed(true);
            reload();
          }}
        />
      )}
    </>
  );
}
