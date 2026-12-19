import { useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import { getDesktopBridge } from "../lib/desktop";
import { saveLibraryFolder } from "../lib/libraryFolder";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useReaderStore } from "../store/reader";
import { IconFolder } from "./icons";
import "../settings.css";
import "../setup.css";

/** A new install asks one thing, after `SetupDialog`'s download: where the
 * books are. It can't be skipped, and goes away once a folder is saved. Only
 * in the desktop app (a browser has no folder picker), and not for a library
 * that already has a folder or books. While setup is still running the api
 * doesn't answer, so this waits for the reload after that. */
export function WelcomeDialog() {
  const [open, setOpen] = useState(false);
  const folder = useReaderStore((s) => s.settings?.library_folder_path ?? null);

  useEffect(() => {
    if (!getDesktopBridge()) return;
    let live = true;
    void (async () => {
      try {
        const [settings, documents] = await Promise.all([api.getSettings(), api.listDocuments()]);
        if (live && !settings.library_folder_path && documents.length === 0) setOpen(true);
      } catch {
        // no api yet: try again on the next load
      }
    })();
    return () => {
      live = false;
    };
  }, []);

  // Closed for good, so clearing the folder in Settings doesn't reopen it.
  useEffect(() => {
    if (folder) setOpen(false);
  }, [folder]);

  return open ? <ChooseFolder /> : null;
}

function ChooseFolder() {
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  useEffect(() => dialogRef.current?.focus(), []);
  // Counts as an open modal (no playback shortcuts), but Escape stays put.
  useEscapeToClose(() => {});

  async function pick(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const chosen = await getDesktopBridge()?.pickFolder();
      // Saving closes this dialog; the books are imported behind it.
      if (chosen) await saveLibraryFolder(chosen, { saveSettings, loadLibrary });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-overlay">
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="modal setup-dialog welcome-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="welcome-title"
      >
        <div className="modal-header">
          <h2 id="welcome-title">Where are your books?</h2>
        </div>
        <div className="setup-body">
          <p className="setup-intro">
            Pick the folder with your books and they show up in Kotoba. No books yet? An empty folder is fine.
          </p>
          <button type="button" className="settings-save welcome-choose" disabled={busy} onClick={() => void pick()}>
            <IconFolder />
            Choose folder
          </button>
          {error && (
            <div className="settings-error" role="alert">
              {error}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
