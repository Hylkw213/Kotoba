import { useState } from "react";
import { useReaderStore } from "../store/reader";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import type { Document } from "../api/types";
import { IconClose } from "./modalIcons";

/** "Edit details" modal (library card menu): title, author, series and
 * the book's number in the series. Saved as overrides, so re-extracting the
 * book never undoes them. Only fields that changed are sent. */
export function EditDetailsDialog({ doc, onClose }: { doc: Document; onClose: () => void }) {
  useEscapeToClose(onClose);
  const save = useReaderStore((s) => s.updateDocumentDetails);
  const [title, setTitle] = useState(doc.title);
  const [author, setAuthor] = useState(doc.author ?? "");
  const [series, setSeries] = useState(doc.series ?? "");
  const [index, setIndex] = useState(doc.series_index != null ? String(doc.series_index) : "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const indexNum = index.trim() === "" ? null : Number(index.replace(",", "."));
  const indexInvalid = indexNum !== null && (!Number.isFinite(indexNum) || indexNum < 0);
  const canSave = !busy && title.trim() !== "" && !indexInvalid;

  async function submit(): Promise<void> {
    if (!canSave) return;
    const update: Parameters<typeof save>[1] = {};
    if (title.trim() !== doc.title) update.title = title.trim();
    if (author.trim() !== (doc.author ?? "")) update.author = author.trim() || null;
    if (series.trim() !== (doc.series ?? "")) update.series = series.trim() || null;
    if (indexNum !== (doc.series_index ?? null)) update.series_index = indexNum;
    if (Object.keys(update).length === 0) {
      onClose();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await save(doc.id, update);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <form
        className="modal edit-details-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Edit details"
        onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="modal-header">
          <h2>Edit details</h2>
          <button type="button" className="modal-close" aria-label="Close" onClick={onClose}>
            <IconClose />
          </button>
        </div>
        <div className="edit-details-body">
          <label className="edit-details-field">
            <span>Title</span>
            <input value={title} onChange={(e) => setTitle(e.target.value)} autoFocus />
          </label>
          <label className="edit-details-field">
            <span>Author</span>
            <input value={author} onChange={(e) => setAuthor(e.target.value)} placeholder="Unknown author" />
          </label>
          <div className="edit-details-row">
            <label className="edit-details-field edit-details-series">
              <span>Series</span>
              <input value={series} onChange={(e) => setSeries(e.target.value)} placeholder="None" />
            </label>
            <label className="edit-details-field edit-details-index">
              <span>Book number</span>
              <input
                value={index}
                onChange={(e) => setIndex(e.target.value)}
                inputMode="decimal"
                placeholder="1"
                aria-invalid={indexInvalid}
              />
            </label>
          </div>
          {error && <p className="edit-details-error">{error}</p>}
        </div>
        <div className="edit-details-actions">
          <button type="button" className="edit-details-cancel" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="edit-details-save" disabled={!canSave}>
            Save
          </button>
        </div>
      </form>
    </div>
  );
}
