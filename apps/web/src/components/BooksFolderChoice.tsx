import { useState, type ReactNode } from "react";
import { getDesktopBridge } from "../lib/desktop";
import { Button, ButtonRow, ErrorText } from "../ui";
import { IconFolder } from "../ui/icons";

/** What picking one does. */
export function BooksFolderHint() {
  return (
    <>
      Pick the folder they are in, and they all show up in Kotoba. Your files stay where they are.
      {getDesktopBridge()?.makeBooksFolder ? " Don’t have one? Kotoba can make “Kotoba Books” in your home folder." : " No books yet? An empty folder is fine."}
    </>
  );
}

/** A new user's two ways to a books folder: the one they have, or a new one
 * Kotoba makes for them. `onFolder` saves it; what it throws is shown.
 * `more`: another way to a book. */
export function BooksFolderChoice({
  onFolder,
  refused = null,
  more,
}: {
  onFolder: (folder: string) => void | Promise<void>;
  refused?: string | null;
  more?: ReactNode;
}) {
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
      {error && <ErrorText>{error}</ErrorText>}
      <ButtonRow>
        <Button variant="primary" disabled={busy} onClick={() => void choose(() => desktop?.pickFolder())}>
          <IconFolder />
          Choose folder
        </Button>
        {desktop?.makeBooksFolder && (
          <Button disabled={busy} onClick={() => void choose(() => desktop.makeBooksFolder?.(), "Kotoba couldn’t make a folder there. Choose one yourself.")}>
            Make a new folder
          </Button>
        )}
        {more}
      </ButtonRow>
    </>
  );
}
