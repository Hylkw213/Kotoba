import { useState } from "react";
import { getDesktopBridge } from "../lib/desktop";
import { Button, ButtonRow, ErrorText } from "../ui";
import { IconFolder } from "../ui/icons";

/** A new user's two ways to a books folder: the one they have, or a new one
 * Kotoba makes for them. `onFolder` saves it; what it throws is shown. */
export function BooksFolderChoice({ onFolder, refused = null }: { onFolder: (folder: string) => void | Promise<void>; refused?: string | null }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(refused);
  const desktop = getDesktopBridge();

  async function choose(from: () => Promise<string | null> | undefined, failed?: string): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const folder = await (failed ? from()?.catch(() => Promise.reject(new Error(failed))) : from());
      if (folder) await onFolder(folder);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <p className="setup-intro">
        Pick the folder with your books and they show up in Kotoba.
        {desktop?.makeBooksFolder
          ? " Don’t have one? Kotoba makes “Kotoba Books” in your home folder, and what you add goes there."
          : " No books yet? An empty folder is fine."}
      </p>
      {error && <ErrorText>{error}</ErrorText>}
      <ButtonRow align="end">
        {desktop?.makeBooksFolder && (
          <Button size="lg" disabled={busy} onClick={() => void choose(() => desktop.makeBooksFolder?.(), "Kotoba couldn’t make a folder there. Choose one yourself.")}>
            Make a new folder
          </Button>
        )}
        <Button variant="primary" size="lg" disabled={busy} onClick={() => void choose(() => desktop?.pickFolder())}>
          <IconFolder />
          Choose folder
        </Button>
      </ButtonRow>
    </>
  );
}
