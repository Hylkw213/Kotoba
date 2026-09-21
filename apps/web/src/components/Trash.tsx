import { useEffect } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { CoverThumb } from "./CoverThumb";
import { TRASH_RETENTION_DAYS } from "../lib/trash";

/** "N days left" (never negative -- a document the purge hasn't gotten to
 * yet the moment it crosses the deadline still reads "0 days left" rather
 * than going negative) computed from `deleted_at`, client-side, purely for
 * display -- the actual purge deadline is enforced server-side by
 * `app/services/trash.py`. */
function daysLeft(deletedAt: string): number {
  const deadline = Date.parse(deletedAt) + TRASH_RETENTION_DAYS * 24 * 60 * 60 * 1000;
  return Math.max(0, Math.ceil((deadline - Date.now()) / (24 * 60 * 60 * 1000)));
}

/** "Trash" sidebar tab: documents soft-deleted from either the "Documents"
 * or "Library" tab (see `Library.tsx`'s delete button/menu item) --
 * `documents.deleted_at` set, not yet purged by `app/services/trash.py`.
 * Restorable here for `TRASH_RETENTION_DAYS`; after that the source file
 * (for a library import) and every trace of the document are gone for
 * good. Deliberately simpler than `Library.tsx`'s grid -- no open-on-click,
 * no generate/re-extract, just enough to see what's there and undo. */
export function Trash() {
  const trash = useReaderStore((s) => s.trash);
  const trashLoading = useReaderStore((s) => s.trashLoading);
  const loadTrash = useReaderStore((s) => s.loadTrash);
  const restoreDocument = useReaderStore((s) => s.restoreDocument);

  useEffect(() => {
    void loadTrash();
  }, [loadTrash]);

  if (trashLoading && trash.length === 0) {
    return <p className="library-tab-message">Loading…</p>;
  }

  if (trash.length === 0) {
    return <div className="library-empty">Trash is empty.</div>;
  }

  return (
    <div className="library">
      {trash.map((doc: Document) => (
        <div key={doc.id} className="library-item trash-item" data-doc-id={doc.id}>
          <div className="library-item-cover-wrap">
            <CoverThumb src={api.docCoverUrl(doc.id)} hasCover={doc.has_cover} />
          </div>
          <div className="library-item-info">
            <div className="library-item-row">
              <span className="library-item-title">{doc.title}</span>
              <span className="library-item-format-badge">{doc.format === "epub" ? "EPUB" : "PDF"}</span>
            </div>
            <span className="library-item-meta">
              {doc.deleted_at ? `${daysLeft(doc.deleted_at)} day${daysLeft(doc.deleted_at) === 1 ? "" : "s"} left` : ""}
            </span>
            <button
              type="button"
              className="trash-item-restore"
              onClick={() => void restoreDocument(doc.id)}
            >
              Restore
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
