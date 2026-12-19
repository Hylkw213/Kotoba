import { useRef, useState } from "react";
import { useReaderStore } from "../store/reader";

/** The message shown in the upload error banner. `uploadAndTrack` throws
 * `ApiError` (see `api/client.ts`) for a server-rejected upload -- its
 * `.message` is the API's `detail` string (e.g. "not a valid EPUB"), not
 * `Error`'s default `String(err)` rendering ("ApiError: not a valid
 * EPUB"). Falls back to `String(err)` for anything that isn't an `Error`
 * (there shouldn't be any, but this must never itself throw). */
export function uploadErrorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

const EXTENSIONS = [".pdf", ".epub", ".mobi", ".docx", ".txt", ".md", ".markdown"];
/** For a file without a known extension. The other formats go by name only:
 * browsers don't agree on their type, or use text/plain for any text. */
const MIME_TYPES = ["application/pdf", "application/epub+zip"];

/** Drag-drop + file-picker upload. Extraction progress itself is
 * shown by the Reader once the doc is open (via SSE) — this component only
 * handles the upload request and navigates to the new doc.
 */
export function Upload({ onUploaded }: { onUploaded: (docId: string) => void }) {
  const uploadAndTrack = useReaderStore((s) => s.uploadAndTrack);
  // Settings are loaded app-wide by `StatusBanner`, always mounted beside this.
  const listenOnly = useReaderStore((s) => s.settings?.default_ephemeral ?? false);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  async function handleFile(file: File | undefined) {
    if (!file) return;
    const name = file.name.toLowerCase();
    if (name.endsWith(".doc")) {
      setError("Old Word documents (.doc) can't be read. Save it as .docx first.");
      return;
    }
    if (!EXTENSIONS.some((e) => name.endsWith(e)) && !MIME_TYPES.includes(file.type)) {
      setError("Only PDF, EPUB, MOBI, Word (.docx), text and Markdown files are supported.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const doc = await uploadAndTrack(file);
      onUploaded(doc.id);
    } catch (err) {
      setError(uploadErrorMessage(err));
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  return (
    <div
      className={`upload-drop${dragging ? " dragging" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        void handleFile(e.dataTransfer.files[0]);
      }}
    >
      {busy ? (
        "Uploading…"
      ) : (
        <>
          Drop a book or document here or{" "}
          <label htmlFor="upload-input">choose a file</label>
          <input
            id="upload-input"
            ref={inputRef}
            type="file"
            accept={[...MIME_TYPES, ...EXTENSIONS].join(",")}
            onChange={(e) => void handleFile(e.target.files?.[0])}
          />
        </>
      )}
      {listenOnly && !busy && (
        <div className="upload-listen-only">Listen only: the book is deleted when you close it</div>
      )}
      {error && (
        <div className="upload-error">
          {error}
        </div>
      )}
    </div>
  );
}
