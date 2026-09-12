import { useRef, useState } from "react";
import { useReaderStore } from "../store/reader";

/** Drag-drop + file-picker PDF upload. Extraction progress itself is shown
 * by the Reader once the doc is open (via SSE) — this component only
 * handles the upload request and navigates to the new doc.
 */
export function Upload({ onUploaded }: { onUploaded: (docId: string) => void }) {
  const uploadAndTrack = useReaderStore((s) => s.uploadAndTrack);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  async function handleFile(file: File | undefined) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".pdf")) {
      setError("Only PDF files are supported.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const doc = await uploadAndTrack(file);
      onUploaded(doc.id);
    } catch (err) {
      setError(String(err));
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
          Drop a PDF here or{" "}
          <label htmlFor="upload-input">choose a file</label>
          <input
            id="upload-input"
            ref={inputRef}
            type="file"
            accept="application/pdf,.pdf"
            onChange={(e) => void handleFile(e.target.files?.[0])}
          />
        </>
      )}
      {error && <div style={{ color: "var(--danger)", marginTop: "0.5rem" }}>{error}</div>}
    </div>
  );
}
