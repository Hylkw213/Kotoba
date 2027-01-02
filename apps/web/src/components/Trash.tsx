import { useEffect, useState } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { CoverThumb } from "./CoverThumb";
import { TRASH_RETENTION_DAYS } from "../lib/trash";
import { Button, ButtonRow, EmptyState, ErrorText, InlineConfirm } from "../ui";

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
 * good, or right away with "Delete forever". Deliberately simpler than `Library.tsx`'s grid -- no open-on-click,
 * no generate/re-extract, just enough to see what's there, undo, or be done with it. */
export function Trash() {
  const trash = useReaderStore((s) => s.trash);
  const trashLoading = useReaderStore((s) => s.trashLoading);
  const loadTrash = useReaderStore((s) => s.loadTrash);
  const restoreDocument = useReaderStore((s) => s.restoreDocument);
  const deleteForever = useReaderStore((s) => s.deleteForever);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  // "Delete" comes up where "Delete forever" was: the second click of a double
  // click must not answer it.
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    setArmed(false);
    if (confirmId == null) return;
    const timer = setTimeout(() => setArmed(true), 500);
    return () => clearTimeout(timer);
  }, [confirmId]);
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [failed, setFailed] = useState<{ id: string; message: string } | null>(null);

  /** One at a time per book: a second click does nothing. */
  async function run(id: string, action: (id: string) => Promise<void>, message: string): Promise<void> {
    if (busy.has(id)) return;
    setConfirmId(null);
    setFailed(null);
    setBusy((b) => new Set(b).add(id));
    try {
      await action(id);
    } catch {
      setFailed({ id, message });
    } finally {
      setBusy((b) => new Set([...b].filter((x) => x !== id)));
    }
  }

  useEffect(() => {
    void loadTrash();
  }, [loadTrash]);

  if (trashLoading && trash.length === 0) {
    return <EmptyState role="status">Loading…</EmptyState>;
  }

  if (trash.length === 0) {
    return <EmptyState>Trash is empty.</EmptyState>;
  }

  return (
    <div className="library library-trash">
      {trash.map((doc: Document) => (
        <div key={doc.id} className="library-item trash-item" data-doc-id={doc.id}>
          <CoverThumb src={api.docCoverUrl(doc.id, doc.cover_version)} hasCover={doc.has_cover} title={doc.title} />
          <div className="library-item-info">
            <span className="library-item-title" dir="auto" title={doc.title}>
              {doc.title}
            </span>
            <span className="library-item-meta">
              {doc.deleted_at ? `${daysLeft(doc.deleted_at)} day${daysLeft(doc.deleted_at) === 1 ? "" : "s"} left` : ""}
            </span>
            {confirmId === doc.id ? (
              <InlineConfirm
                className="trash-item-actions"
                focusCancel
                label={`Delete ${doc.title} forever`}
                confirmLabel="Delete"
                disabled={!armed}
                onConfirm={() => void run(doc.id, deleteForever, "Couldn't delete it. Try again.")}
                onCancel={() => setConfirmId(null)}
              >
                {doc.library_book_id
                  ? "Delete forever? Its file in your library folder is deleted too."
                  : "Delete forever? This can't be undone."}
              </InlineConfirm>
            ) : (
              <ButtonRow className="trash-item-actions">
                <Button
                  size="sm"
                  disabled={busy.has(doc.id)}
                  aria-label={`Restore ${doc.title}`}
                  onClick={() => void run(doc.id, restoreDocument, "Couldn't restore it. Try again.")}
                >
                  Restore
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  disabled={busy.has(doc.id)}
                  aria-label={`Delete ${doc.title} forever`}
                  onClick={() => setConfirmId(doc.id)}
                >
                  Delete forever
                </Button>
              </ButtonRow>
            )}
            {failed?.id === doc.id && <ErrorText as="span">{failed.message}</ErrorText>}
          </div>
        </div>
      ))}
    </div>
  );
}
