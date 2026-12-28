import { useRef } from "react";
import { useReaderStore } from "../store/reader";
import { addAndOpen, EXTENSIONS, MIME_TYPES, runSummary, useUploadsStore } from "../store/uploads";
import { DropArea, ErrorText, FilePicker } from "../ui";

export { uploadErrorMessage } from "../store/uploads";

/** Drag-drop + file-picker upload, of one file or many: they are read in one
 * after another (`store/uploads.ts`), and a drop anywhere in the window
 * lands in the same queue (`App.tsx`). Extraction progress itself is
 * shown by the Reader once the doc is open (via SSE) — this component only
 * handles the upload requests, opens a single new doc, and sums up several.
 */
export function Upload({ onUploaded }: { onUploaded: (docId: string) => void }) {
  // Settings are loaded app-wide by `StatusBanner`, always mounted beside this.
  const listenOnly = useReaderStore((s) => s.settings?.default_ephemeral ?? false);
  const running = useUploadsStore((s) => s.running);
  const done = useUploadsStore((s) => s.done);
  const total = useUploadsStore((s) => s.total);
  const run = useUploadsStore((s) => s.run);
  const inputRef = useRef<HTMLInputElement>(null);

  async function handleFiles(files: Iterable<File> | null | undefined) {
    const list = files ? [...files] : [];
    if (inputRef.current) inputRef.current.value = "";
    await addAndOpen(list, onUploaded);
  }

  // A single book read in opens at once; only a failure, or several, are
  // worth a line here.
  const summary = !running && (run.failed.length > 0 || run.added.length > 1) ? runSummary(run) : null;

  return (
    <DropArea className="upload-drop" onFiles={(files) => void handleFiles(files)}>
      {running ? (
        total > 1 ? `Uploading ${Math.min(done + 1, total)} of ${total}…` : "Uploading…"
      ) : (
        <>
          Drop books or documents here or{" "}
          <span className="upload-choose">
            <FilePicker
              variant="link"
              id="upload-input"
              ref={inputRef}
              multiple
              accept={[...MIME_TYPES, ...EXTENSIONS].join(",")}
              onChange={(e) => void handleFiles(e.target.files)}
            >
              choose files
            </FilePicker>
          </span>
        </>
      )}
      {listenOnly && !running && (
        <div className="upload-listen-only">Listen only: the book is deleted when you open another</div>
      )}
      {summary && (
        <div className="upload-summary" role="status">
          {run.failed.length > 0 ? (
            <ErrorText as="span" role="note" className="upload-error">
              {summary}
            </ErrorText>
          ) : (
            summary
          )}
        </div>
      )}
    </DropArea>
  );
}
