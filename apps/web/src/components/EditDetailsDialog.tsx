import { useEffect, useState } from "react";
import { getLanguageImpact } from "../api/client";
import { languageChoices, languageName } from "../lib/language";
import { useReaderStore } from "../store/reader";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import type { Document } from "../api/types";
import { IconClose } from "./modalIcons";

/** "Edit details" modal (library card menu): title, author, series and
 * the book's number in the series, and its language. Saved as overrides, so re-extracting the
 * book never undoes them. Only fields that changed are sent. */
export function EditDetailsDialog({ doc, onClose }: { doc: Document; onClose: () => void }) {
  useEscapeToClose(onClose);
  const save = useReaderStore((s) => s.updateDocumentDetails);
  const [title, setTitle] = useState(doc.title);
  const [author, setAuthor] = useState(doc.author ?? "");
  const [series, setSeries] = useState(doc.series ?? "");
  const [index, setIndex] = useState(doc.series_index != null ? String(doc.series_index) : "");
  const engines = useReaderStore((s) => s.engines);
  const savedLanguage = doc.language_override ?? "";
  const [language, setLanguage] = useState(savedLanguage); // "" = automatic
  const [remake, setRemake] = useState(0); // prepared parts the choice would change
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setRemake(0);
    if (language === savedLanguage) return;
    let stale = false;
    getLanguageImpact(doc.id, language || null).then(
      (impact) => {
        if (!stale) setRemake(impact.prepared_chunks);
      },
      () => {}, // only a note; saving reports real problems
    );
    return () => {
      stale = true;
    };
  }, [doc.id, language, savedLanguage]);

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
    if (language !== savedLanguage) update.language = language || null;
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
          <label className="edit-details-field">
            <span>Language</span>
            <select value={language} onChange={(e) => setLanguage(e.target.value)}>
              <option value="">
                Automatic ({doc.detected_language ? `detected: ${languageName(doc.detected_language)}` : "not detected"})
              </option>
              {languageChoices(engines, [doc.language_override]).map(({ code, name }) => (
                <option key={code} value={code}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          {remake > 0 && (
            <p className="edit-details-note" role="status">
              {remake === 1 ? "1 prepared part is" : `${remake} prepared parts are`} read differently in this language.
              Saving removes that audio, and Kotoba makes it again.
            </p>
          )}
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
