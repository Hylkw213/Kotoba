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

/** Drag-drop + file-picker PDF/EPUB/MOBI upload. Extraction progress itself is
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
    const isPdf = name.endsWith(".pdf") || file.type === "application/pdf";
    const isEpub = name.endsWith(".epub") || file.type === "application/epub+zip";
    // By name only: browsers don't know a type for .mobi.
    const isMobi = name.endsWith(".mobi");
    if (!isPdf && !isEpub && !isMobi) {
      setError("Only PDF, EPUB and MOBI files are supported.");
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
          Drop a PDF, EPUB or MOBI here or{" "}
          <label htmlFor="upload-input">choose a file</label>
          <input
            id="upload-input"
            ref={inputRef}
            type="file"
            accept="application/pdf,.pdf,application/epub+zip,.epub,application/x-mobipocket-ebook,.mobi"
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
