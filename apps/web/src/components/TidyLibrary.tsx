import { useCallback, useEffect, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { LibraryTidy } from "../api/types";
import { useReaderStore } from "../store/reader";
import { Button, ErrorText, Hint, Modal, Notice, Switch } from "../ui";
import { SettingItem } from "./settingsUi";

const books = (n: number) => `${n} ${n === 1 ? "book" : "books"}`;
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** What naming the books in the library folder after their titles would do (ADR 50), kept up
 * to date; null without a folder, while not `active`, or while it can't be told. */
function useLibraryTidy(active: boolean): { tidy: LibraryTidy | null; reload: () => void } {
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
    api.getLibraryTidy().then(
      (t) => !stale && setTidy(t),
      () => !stale && setTidy(null), // the folder isn't answering: the library page says so
    );
    return () => {
      stale = true;
    };
  }, [folder, turn]);

  useEffect(() => {
    if (!folder) return;
    const sub = subscribeToEvents(globalEventsUrl(), { "library.tidy": reload });
    return () => sub.close();
  }, [folder, reload]);

  return { tidy, reload };
}

/** The books that would get another name, before anything is renamed. */
function TidyDialog({ tidy, onClose, onDone }: { tidy: LibraryTidy; onClose: () => void; onDone: () => void }) {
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
      const { failed } = await api.tidyLibrary();
      return failed ? `${books(failed)} couldn't be renamed. Is the folder read-only?` : null;
    });
  const keep = () =>
    run(async () => {
      await saveSettings({ organize_library: false });
      return null;
    });

  const staying = [
    tidy.pending > 0 && `${books(tidy.pending)} still being read in: renamed when that is done.`,
    tidy.pdf > 0 &&
      `${tidy.pdf} ${tidy.pdf === 1 ? "PDF" : "PDFs"}: not renamed until you set the title with Edit details, because PDFs are often labelled wrong.`,
    tidy.calibre > 0 && `${books(tidy.calibre)} managed by Calibre: never renamed.`,
  ].filter((line): line is string => Boolean(line));

  return (
    <Modal title="Tidy your library folder" className="tidy-dialog" onClose={busy ? undefined : onClose}>
      <div className="tidy-body">
        <p className="tidy-intro">
          Kotoba names each file after the book&apos;s title. Books stay in the folder they are in, and your reading
          positions are kept. Books you add later are done by themselves. You can put the old names back in Settings
          &gt; Storage.
        </p>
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
      <div className="tidy-actions">
        <Button className="tidy-keep" disabled={busy} onClick={() => void keep()}>
          Keep my file names
        </Button>
        <Button variant="primary" className="tidy-agree" disabled={busy || tidy.moves.length === 0} onClick={() => void agree()}>
          {busy ? "Renaming…" : `Rename ${books(tidy.moves.length)}`}
        </Button>
      </div>
    </Modal>
  );
}

/** On the library page, only with tidying turned on: this folder has books that
 * wait for a yes (the dialog was closed, or another folder was chosen). */
export function TidyNotice() {
  const enabled = useReaderStore((s) => s.settings?.organize_library ?? false);
  const { tidy, reload } = useLibraryTidy(enabled);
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
          Kotoba can give {books(tidy.moves.length)} in your library folder clear names.
        </Notice>
      )}
      {open && <TidyDialog tidy={tidy} onClose={() => setOpen(false)} onDone={reload} />}
    </>
  );
}

/** Settings > Storage > Library folder: on or off (the default), the changes
 * waiting for a yes, and the way back. Turning it on shows the changes. */
export function TidySetting() {
  const { tidy, reload } = useLibraryTidy(true);
  const folder = useReaderStore((s) => s.settings?.library_folder_path ?? null);
  const enabled = useReaderStore((s) => s.settings?.organize_library ?? false);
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
      await saveSettings({ organize_library: on });
      if (on) setOpen(true);
    });
  const undo = () =>
    run(async () => {
      const { failed } = await api.undoLibraryTidy();
      await loadSettings();
      setNote(
        failed
          ? `The old names are back, except for ${failed} ${failed === 1 ? "file" : "files"} that moved or whose old name is taken.`
          : "The old names are back.",
      );
    });

  const close = () => {
    setOpen(false);
    setAgreed(false);
  };
  const waiting = enabled && tidy && !tidy.confirmed ? tidy.moves.length : 0;
  return (
    <>
      <SettingItem
        label="Keep the folder tidy"
        description="Names each file after the book’s title, like Steve Jobs.epub. Books stay in the folder they are in. Leaves alone books you rename yourself afterwards, books managed by Calibre, and Word, text and Markdown files."
        htmlFor="settings-organize-library"
        status={
          note || !folder
            ? { id: "settings-organize-note", text: note ?? "Choose a library folder first, under Library." }
            : undefined
        }
        error={error}
      >
        <Switch
          id="settings-organize-library"
          checked={enabled}
          disabled={busy || !folder}
          onChange={(v) => void toggle(v)}
        />
      </SettingItem>
      {waiting > 0 && (
        <SettingItem label={`${books(waiting)} can get a clear name`} description="Nothing is renamed until you agree.">
          <Button className="settings-tidy-review" onClick={() => setOpen(true)}>
            See the changes
          </Button>
        </SettingItem>
      )}
      {tidy && tidy.undoable > 0 && (
        <SettingItem
          label="Put the old names back"
          description="Gives every file Kotoba renamed here its old name, and turns tidying off."
        >
          <Button className="settings-tidy-undo" disabled={busy} onClick={() => void undo()}>
            {busy ? "Working…" : "Put back"}
          </Button>
        </SettingItem>
      )}
      {open && tidy && (waiting > 0 || agreed) && (
        <TidyDialog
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
