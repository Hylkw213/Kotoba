import { useEffect, useState } from "react";
import * as api from "../api/client";
import { getDesktopBridge } from "../lib/desktop";
import { firstFolder, setFirstFolder } from "../lib/firstFolder";
import { saveLibraryFolder } from "../lib/libraryFolder";
import { useReaderStore } from "../store/reader";
import { Button, ButtonRow, ErrorText, Modal } from "../ui";
import { IconFolder } from "../ui/icons";
import "../setup.css";

/** A new install asks one thing: where the books are. `SetupDialog` asks it
 * during the download; this saves that answer as soon as the api is up, and
 * asks here when there was none or the folder was refused. It can't be
 * skipped, and goes away once a folder is saved. Only in the desktop app (a
 * browser has no folder picker), and not for a library that already has a
 * folder or books. While setup is still running the api doesn't answer, so
 * this waits for the reload after that.
 *
 * It also has the voice model fetched (a few hundred MB) while the books are
 * being read in, instead of at the first press of play. */
export function WelcomeDialog() {
  const [open, setOpen] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const folder = useReaderStore((s) => s.settings?.library_folder_path ?? null);

  useEffect(() => {
    if (!getDesktopBridge()) return;
    let live = true;
    void (async () => {
      let isNew: boolean;
      try {
        const [settings, documents] = await Promise.all([api.getSettings(), api.listDocuments()]);
        isNew = !settings.library_folder_path && documents.length === 0;
      } catch {
        return; // no api yet: try again on the next load
      }
      if (!live) return;
      const picked = firstFolder();
      if (!isNew) {
        setFirstFolder(null);
        return;
      }
      api.preloadEngine("kokoro").catch(() => {}); // else the first play fetches it
      if (picked) {
        const { saveSettings, loadLibrary } = useReaderStore.getState();
        try {
          await saveLibraryFolder(picked, { saveSettings, loadLibrary });
          setFirstFolder(null);
          return;
        } catch (err) {
          setFirstFolder(null);
          if (live) setRefused(errorText(err));
        }
      }
      if (live) setOpen(true);
    })();
    return () => {
      live = false;
    };
  }, []);

  // Closed for good, so clearing the folder in Settings doesn't reopen it.
  useEffect(() => {
    if (folder) setOpen(false);
  }, [folder]);

  return open ? <ChooseFolder refused={refused} /> : null;
}

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

function ChooseFolder({ refused }: { refused: string | null }) {
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(refused);

  async function pick(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const chosen = await getDesktopBridge()?.pickFolder();
      // Saving closes this dialog; the books are imported behind it.
      if (chosen) await saveLibraryFolder(chosen, { saveSettings, loadLibrary });
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Where are your books?" titleId="welcome-title" className="setup-dialog welcome-dialog">
      <div className="setup-body">
        <p className="setup-intro">
          Pick the folder with your books and they show up in Kotoba. No books yet? An empty folder is fine.
        </p>
        {error && <ErrorText>{error}</ErrorText>}
        <ButtonRow align="end">
          <Button variant="primary" size="lg" disabled={busy} onClick={() => void pick()}>
            <IconFolder />
            Choose folder
          </Button>
        </ButtonRow>
      </div>
    </Modal>
  );
}
